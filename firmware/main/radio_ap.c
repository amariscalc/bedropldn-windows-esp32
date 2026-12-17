// Copied from kazuma's NX2 firmware (nx2-windows-esp32/firmware/main/)
// for the bedROP LDN host prototype, 2026-12-14. Modifications, if
// any, are noted inline.
#include "radio_ap.h"

#include <stdio.h>
#include <string.h>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_netif_types.h"
#include "esp_memory_utils.h"
#include "esp_netif_net_stack.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "promisc.h"
#include "proto.h"
#include "static_key.h"
#include "usb_link.h"

static const char *TAG = "radio_ap";

// Internal Wi-Fi TX entry point (declared in esp_wifi_internal.h in
// some ESP-IDF versions, not exported in the public headers of v6.1).
// Used to inject Ethernet frames toward the associated station with
// the static CCMP key applied by the driver.
extern esp_err_t esp_wifi_internal_tx(wifi_interface_t ifx, void *buffer, uint16_t len);

// Internal RX path (declared in esp_private/wifi.h in ESP-IDF;
// signature cross-checked 2026-12-06, see
// docs/gate2-internal-apis.md). esp_netif registers its own
// callback on AP start; installing ours replaces it, so every
// frame we do not intercept MUST be forwarded to
// esp_netif_receive() with the original buffer/eb ownership,
// and intercepted frames must release eb via
// esp_wifi_internal_free_rx_buffer().
typedef esp_err_t (*wifi_rxcb_t)(void *buffer, uint16_t len, void *eb);
extern esp_err_t esp_wifi_internal_reg_rxcb(wifi_interface_t ifx,
                                            wifi_rxcb_t fn);
extern void esp_wifi_internal_free_rx_buffer(void *buffer);

// Internal per-interface TX callback registration
// (esp_wifi_driver.h in ESP-IDF wpa_supplicant component):
//   esp_err_t esp_wifi_register_tx_cb_internal(wifi_tx_cb_t, u8);
// wifi_tx_cb_t mirrors esp_wifi_internal_tx's shape
// (ifidx, buffer, len) -> esp_err_t. fw 0.3.3 uses it to drop
// hostap's EAPOL frames (Ethertype 0x888e) before they reach
// the Switch: with WPA2_PSK (Gate2-proven assoc/LDN/delivery),
// esp_hostap starts the 4-way handshake on assoc, LDN has no
// EAPOL, and the Switch deauths reason=15 ~4 s after assoc,
// dissolving the group before update approval. OPEN+appie
// (0.3.1/0.3.2) failed: Switch sent probe-req only, never
// auth/assoc (2211-0257), so WPA2_PSK is restored and only
// the EAPOL frames are suppressed, matching the Linux raw AP
// which never sends EAPOL. All other frames are forwarded to
// esp_wifi_internal_tx unchanged. Risks: callback semantics
// are internal/undocumented in v6.1; if it is notification-
// only, forwarding may duplicate frames (TCP/ARP tolerate
// duplicates; counts in the log will show it), and hostap's
// own handshake timer may still try to disconnect the station
// after retries -- the deauth log (src/reason/t_ms) decides.
typedef esp_err_t (*wifi_tx_cb_t)(uint8_t ifidx, void *buffer,
                                  uint16_t len);
extern esp_err_t esp_wifi_register_tx_cb_internal(wifi_tx_cb_t cb,
                                                  uint8_t ifidx);

#define ETH_P_OUI_LDN 0x88B7

static esp_netif_t *s_ap_netif;
static int s_running;
// AP mode: LDN hacks apply only in RADIO_MODE_LDN. The offline
// persistence AP is a plain WPA2 AP (visible SSID, DHCP, normal
// EAPOL handshake) with no NAT/upstream.
enum { RADIO_MODE_NONE = 0, RADIO_MODE_LDN = 1, RADIO_MODE_OFFLINE = 2 };
static int s_mode = RADIO_MODE_NONE;
static uint8_t s_ap_mac[6];
static uint8_t s_host_ip[4];

// Associated station table (mac -> aid), tracked from
// WIFI_EVENT_AP_STACONNECTED so deauth uses the real AID.
#define MAX_STATIONS 8
static struct {
    uint8_t mac[6];
    uint8_t aid;
    int used;
    int manual; // seen via manual assoc-req path
    int notified; // EVT_STA_CONNECTED already sent to host
} s_stations[MAX_STATIONS];

static void station_table_add(const uint8_t mac[6], uint8_t aid)
{
    for (int i = 0; i < MAX_STATIONS; i++) {
        if (s_stations[i].used &&
            memcmp(s_stations[i].mac, mac, 6) == 0) {
            s_stations[i].aid = aid;
            return;
        }
    }
    for (int i = 0; i < MAX_STATIONS; i++) {
        if (!s_stations[i].used) {
            memcpy(s_stations[i].mac, mac, 6);
            s_stations[i].aid = aid;
            s_stations[i].used = 1;
            s_stations[i].manual = 0;
            s_stations[i].notified = 0;
            return;
        }
    }
}

// Manual-assoc variant: returns AID (existing if already present,
// so Switch retries reuse it like the Linux implementation), or
// -1 if the table is full. *is_new set when a fresh entry (and
// therefore a host EVT_STA_CONNECTED) is needed.
static int station_table_add_manual(const uint8_t mac[6], int *is_new)
{
    *is_new = 0;
    for (int i = 0; i < MAX_STATIONS; i++) {
        if (s_stations[i].used &&
            memcmp(s_stations[i].mac, mac, 6) == 0) {
            s_stations[i].manual = 1;
            return s_stations[i].aid;
        }
    }
    for (int aid = 1; aid <= 7; aid++) {
        int taken = 0;
        for (int i = 0; i < MAX_STATIONS; i++) {
            if (s_stations[i].used && s_stations[i].aid == aid) {
                taken = 1;
                break;
            }
        }
        if (taken) continue;
        for (int i = 0; i < MAX_STATIONS; i++) {
            if (!s_stations[i].used) {
                memcpy(s_stations[i].mac, mac, 6);
                s_stations[i].aid = (uint8_t)aid;
                s_stations[i].used = 1;
                s_stations[i].manual = 1;
                *is_new = 1;
                return aid;
            }
        }
        return -1;
    }
    return -1;
}

// Remove only if manually associated; returns AID or -1.
static int station_table_remove_manual(const uint8_t mac[6])
{
    for (int i = 0; i < MAX_STATIONS; i++) {
        if (s_stations[i].used && s_stations[i].manual &&
            memcmp(s_stations[i].mac, mac, 6) == 0) {
            int aid = s_stations[i].aid;
            s_stations[i].used = 0;
            s_stations[i].manual = 0;
            return aid;
        }
    }
    return -1;
}

static void station_table_remove(const uint8_t mac[6])
{
    for (int i = 0; i < MAX_STATIONS; i++) {
        if (s_stations[i].used &&
            memcmp(s_stations[i].mac, mac, 6) == 0) {
            s_stations[i].used = 0;
        }
    }
}

static int station_table_aid(const uint8_t mac[6])
{
    for (int i = 0; i < MAX_STATIONS; i++) {
        if (s_stations[i].used &&
            memcmp(s_stations[i].mac, mac, 6) == 0) {
            return s_stations[i].aid;
        }
    }
    return -1;
}

// RX intercept: forward LDN auth frames (Ethertype 0x88B7) to
// the host as EVT_ETH_RX; everything else goes to esp_netif
// exactly as the default callback would have delivered it.
// Runs in the Wi-Fi driver task: keep it short. usb_link_send
// can block up to ~1s if the host stops reading; acceptable at
// gate 2 (auth frames are rare), revisit before bulk transfer.
static uint32_t s_rx_ethertype_counts[4]; // 88b7, 888e, 0806, 0800
// fw 0.3.7 delayed conf.wpa patch (defined below).
static void hostap_schedule_eapol_disable(const uint8_t mac[6],
                                          int delay_ms, const char *why);
static void hostap_restore_conf_wpa(const char *why);
static esp_err_t ap_rx_cb(void *buffer, uint16_t len, void *eb)
{
    if (s_mode != RADIO_MODE_LDN) {
        // Offline AP: plain data path, no LDN interception.
        return esp_netif_receive(s_ap_netif, buffer, len, eb);
    }
    const uint8_t *frame = (const uint8_t *)buffer;
    if (len >= 14) {
        uint16_t ethertype = ((uint16_t)frame[12] << 8) | frame[13];
        if (ethertype == ETH_P_OUI_LDN) {
            s_rx_ethertype_counts[0]++;
            // LDN AuthRequest proves assoc + pairwise data path
            // work with conf.wpa=2; patch 300 ms later (host
            // AuthResponse eth_tx first), well before the ~3 s
            // EAPOL timeout deauth.
            hostap_schedule_eapol_disable(frame + 6, 300, "ldn-auth-rx");
            ESP_LOGI(TAG, "rx intercept 0x88B7 len=%d", len);
            usb_link_send(EVT_ETH_RX, 0, frame, len);
            esp_wifi_internal_free_rx_buffer(eb);
            return ESP_OK;
        }
        if (ethertype == 0x888E) {
            s_rx_ethertype_counts[1]++;
        } else if (ethertype == 0x0806) {
            s_rx_ethertype_counts[2]++;
        } else if (ethertype == 0x0800) {
            s_rx_ethertype_counts[3]++;
        }
    }
    return esp_netif_receive(s_ap_netif, buffer, len, eb);
}

// TX intercept: drop EAPOL (0x888e) from hostap, forward
// everything else. Reentrancy guard: if esp_wifi_internal_tx
// itself invokes this callback (notification semantics), the
// inner call must not forward again.
static uint32_t s_tx_eapol_dropped;
static uint32_t s_tx_forwarded;
static volatile int s_tx_in_cb;
static esp_err_t ap_tx_cb(uint8_t ifidx, void *buffer, uint16_t len)
{
    const uint8_t *frame = (const uint8_t *)buffer;
    if (len >= 14) {
        uint16_t ethertype = ((uint16_t)frame[12] << 8) | frame[13];
        if (ethertype == 0x888E && s_mode == RADIO_MODE_LDN) {
            // Offline AP needs the normal WPA2 handshake; only
            // LDN mode suppresses hostap EAPOL.
            s_tx_eapol_dropped++;
            usb_link_log("tx EAPOL dropped #%lu dst=%02x:%02x:%02x:%02x:%02x:%02x len=%d t_ms=%lld",
                         (unsigned long)s_tx_eapol_dropped,
                         frame[0], frame[1], frame[2], frame[3],
                         frame[4], frame[5], len,
                         (long long)(esp_timer_get_time() / 1000));
            return ESP_OK;
        }
    }
    if (s_tx_in_cb) {
        return ESP_OK;
    }
    s_tx_in_cb = 1;
    s_tx_forwarded++;
    esp_err_t err = esp_wifi_internal_tx(
        (wifi_interface_t)ifidx, buffer, len);
    s_tx_in_cb = 0;
    return err;
}

// --- fw 0.3.4: stop hostap EAPOL at the source -----------------
// fw 0.3.3 hardware result (2026-12-06 22:57 JST): tx cb
// registered rc=0 but never invoked (eapol_dropped=0,
// forwarded=0) -- hostap EAPOL does not traverse
// esp_wifi_register_tx_cb_internal. Assoc/LDN/JOIN/trigger
// worked, then Switch deauthed itself reason=3 ~3.2 s after
// assoc (reason=15 in 0.3.0 runs), before nim connected.
// esp_hostap.c (v6.1 mirror) shows hostap_new_assoc_sta():
//   if (hapd->wpa_auth->conf.wpa) { init wpa_sm, validate IE,
//       *pmf_enable=..., *pairwise_cipher=... }
//   wpa_auth_sta_associated(hapd->wpa_auth, sta->wpa_sm);
// and hostap_init() already published the RSN IE via
// esp_wifi_set_appie_internal(WIFI_APPIE_WPA, wpa_ie) before
// any station arrives. So clearing conf.wpa after AP start
// (beacon RSN IE + privacy bit already live, WPA2_PSK
// authmode unchanged) should make assoc skip wpa_sm creation
// entirely: no EAPOL msg1, matching the Linux raw AP.
// wpa_authenticator layout (ESP wpa_auth_i.h mirror):
//   struct wpa_group *group; u8 dot11RSNAPMKIDUsed[16];
//   struct wpa_auth_config conf; /* conf.wpa = first int */
//   u8 *wpa_ie; size_t wpa_ie_len; ... u8 addr[6];
// => conf.wpa at authenticator+20. hostapd_data layout is not
// verified, so locate the authenticator by signature scan of
// hapd words instead of a fixed offset: candidate P (heap,
// aligned) with *(int*)(P+20)==2 (WPA_PROTO_RSN), PMKID zero,
// and a wpa_ie pointer within P+24..P+256 to the exact RSN IE
// (30 14 01 00 00 0f ac 04 01 00 00 0f ac 04 01 00 00 0f ac 02)
// followed by length 22 and, 12 bytes after the pointer slot,
// our AP MAC (pmksa ptr + addr). Patch only on a unique match;
// log every candidate so a failed scan is diagnosable.
// Risks: wpa_auth_sta_associated(auth, NULL) must tolerate
// NULL sm (upstream returns -1); *pmf_enable/*pairwise_cipher
// outputs stay at caller defaults (blob may use them for key
// setup -- static key install is ours, watch assoc behavior).
extern void *hostapd_get_hapd_data(void);
extern void *esp_wifi_get_hostap_private_internal(void);

static int ptr_plausible(uint32_t v)
{
    return v >= 0x3C000000u && v < 0x40000000u && (v & 3u) == 0;
}

// fw 0.4.1: hostap structs live in internal DRAM. The old
// ptr_plausible range also covers PSRAM/flash-cache/unmapped
// windows; dereferencing a plausible-but-unmapped word found in
// scanned heap memory faults (LoadProhibited -> reboot). fw
// 0.4.0 rebooted ~assoc+800ms with no wpa_sm candidate log,
// i.e. inside this scan, after heap layout shifted (watchdog
// task + 1 MiB PSRAM TX queue). Require the whole span we are
// about to read to be internal DRAM before touching it.
static int ptr_dram_span(uint32_t v, uint32_t span)
{
    if ((v & 3u) != 0 || span == 0) {
        return 0;
    }
    return esp_ptr_in_dram((const void *)(uintptr_t)v) &&
           esp_ptr_in_dram((const void *)(uintptr_t)(v + span - 4));
}

// fw 0.3.5 diag (2026-12-06 23:06 JST) identified the target:
// hapd+100 -> 0x3fcb3ee4, word[20]==2, word[24]==2,
// next words 0,8,8, PMKID bytes 4..19 all zero, AP MAC at
// target+140. That is wpa_authenticator {group ptr, PMKID[16],
// conf.wpa=2 at +20, conf.wpa_key_mgmt=2 at +24, ...}.
// No RSN-IE pointer exists in the struct (ie_off=-1 everywhere),
// so the 0.3.4 signature could never match. fw 0.3.6 signature:
// word[20]==2 && word[24]==2 && PMKID zero && AP MAC present
// in target[0..512]. Patch conf.wpa 2->0 only when the patched
// address is unique across all hapd pointer slots (duplicates
// pointing at the same authenticator count once).
static int authenticator_signature(const uint8_t *p, int *mac_off)
{
    if (!ptr_dram_span((uint32_t)(uintptr_t)p, 512)) {
        return 0;
    }
    uint32_t w20, w24;
    memcpy(&w20, p + 20, 4);
    memcpy(&w24, p + 24, 4);
    if (w20 != 2 || w24 != 2) {
        return 0;
    }
    for (int i = 4; i < 20; i++) { // dot11RSNAPMKIDUsed zero
        if (p[i] != 0) {
            return 0;
        }
    }
    for (int off = 0; off + 6 <= 512; off++) {
        if (memcmp(p + off, s_ap_mac, 6) == 0) {
            *mac_off = off;
            return 1;
        }
    }
    return 0;
}

// fw 0.3.6 hardware result (2026-12-06 23:09 JST): patching
// conf.wpa 2->0 at AP start worked as a patch (log confirmed)
// but broke the data path: assoc/AP_STACONNECTED repeated every
// ~0.5-1 s, no LDN AuthRequest/data frames, Switch retried and
// showed 2211-0257. With conf.wpa==0 at assoc time,
// hostap_new_assoc_sta leaves *pairwise_cipher unset, so the
// blob station entry apparently gets no usable CCMP pairwise
// cipher. fw 0.3.7 therefore keeps conf.wpa=2 through assoc
// (Gate2-proven path) and patches to 0 only AFTER assoc + LDN
// auth are established, before the ~3 s EAPOL-timeout deauth:
// first 0x88B7 RX schedules +300 ms, AP_STACONNECTED schedules
// +800 ms as fallback, whichever fires first. The existing
// station entry (cipher/key already installed) should be
// unaffected; only hostap's EAPOL state machine loses its
// config. Alternative considered: patching a timeout/retry
// field in wpa_auth_config -- upstream struct (wpa, key_mgmt,
// pairwise/group ciphers, rsn_pairwise, eapol_version, rekey
// intervals, ...) has no EAPOL timeout/retry field (retries are
// RSNA_MAX_EAPOL_RETRIES=4 compile-time, timeout in the per-STA
// wpa_state_machine), so no such field is identifiable in the
// diag words (2,2,0,8,8 at auth+20..). conf.wpa is restored to
// 2 on station disconnect / AP stop so the next assoc works.
static uint8_t *s_wpa_auth;
static int s_conf_patched;
static int s_patch_pending;
static esp_timer_handle_t s_patch_timer;
static int64_t s_assoc_t_ms;
static uint8_t s_patch_mac[6];
static int s_patch_mac_valid;

// fw 0.3.7 hardware result (2026-12-06 23:14 JST): delayed
// conf.wpa 2->0 at assoc+800 ms, LDN/JOIN/nim connected, metas
// Sent[1..4], but Switch still deauthed reason=15 at assoc+4.0 s.
// The per-STA wpa_state_machine created at assoc keeps its eloop
// EAPOL timeout (wpa_send_eapol_timeout -> TimeoutEvt=TRUE ->
// wpa_sm_step PTKSTART retry, TimeoutCtr vs
// conf->wpa_pairwise_update_count, then DISCONNECT reason 15);
// conf.wpa no longer gates it. fw 0.3.8 therefore also
// neutralizes the per-STA sm at patch time: force
// wpa_ptk_state=WPA_PTK_PTKINITDONE (11) and clear the
// disconnect/timeout flags+counters, so the pending eloop
// timeout steps a completed state instead of PTKSTART.
// wpa_state_machine layout (ESP wpa_auth_i.h, Boolean=enum=4B):
//   +0 wpa_auth ptr, +4 group ptr, +8 addr[6] (+2 pad),
//   +16 wpa_ptk_state, +20 wpa_ptk_group_state, +24 Init,
//   +28 DeauthenticationRequest, +32 AuthenticationRequest,
//   +36 ReAuthenticationRequest, +40 Disconnect,
//   +44 disconnect_reason u16 (+2 pad), +48 TimeoutCtr,
//   +52 GTimeoutCtr, +56 TimeoutEvt, +60 EAPOLKeyReceived,
//   +64 EAPOLKeyPairwise, +68 EAPOLKeyRequest, +72 MICVerified,
//   +76 GUpdateStationKeys, +80 ANonce[32]...
// Locate sm by strong signature only: word0 == located
// wpa_authenticator, addr at +8 == station MAC, ptk_state in
// 0..11, group ptr plausible (or equal to authenticator group).
// Search hapd pointer slots and one level of pointer targets
// (sta_info list entries hold sta->wpa_sm). Patch only on a
// unique sm address; log candidates and sm words 0..19
// before/after so a layout drift is diagnosable. Alternatives
// rejected: eloop_cancel_timeout needs the exact
// wpa_send_eapol_timeout function pointer (not identifiable),
// wpa_auth_sta_deinit would free sm while sta_info still
// points at it, esp_wifi_wpa_ptk_init_done_internal (already
// called at assoc) does not touch hostap's sm.
static int sm_signature(const uint8_t *p, const uint8_t mac[6],
                        uint32_t *state_out)
{
    if (!ptr_dram_span((uint32_t)(uintptr_t)p, 80)) {
        return 0;
    }
    uint32_t auth, group, state, gstate;
    memcpy(&auth, p, 4);
    memcpy(&group, p + 4, 4);
    memcpy(&state, p + 16, 4);
    memcpy(&gstate, p + 20, 4);
    if (auth != (uint32_t)(uintptr_t)s_wpa_auth) {
        return 0;
    }
    if (memcmp(p + 8, mac, 6) != 0) {
        return 0;
    }
    if (state > 11 || gstate > 3) {
        return 0;
    }
    uint32_t auth_group;
    memcpy(&auth_group, s_wpa_auth, 4);
    if (group != auth_group && !ptr_plausible(group)) {
        return 0;
    }
    *state_out = state;
    return 1;
}

static void hostap_neutralize_wpa_sm(void)
{
    if (s_wpa_auth == NULL || !s_patch_mac_valid) {
        usb_link_log("hostap wpa_sm neutralize skipped (auth=%p mac_valid=%d)",
                     s_wpa_auth, s_patch_mac_valid);
        return;
    }
    void *hapd = hostapd_get_hapd_data();
    if (hapd == NULL) {
        hapd = esp_wifi_get_hostap_private_internal();
    }
    if (hapd == NULL) {
        usb_link_log("hostap wpa_sm neutralize: no hapd");
        return;
    }
    const uint8_t *base = (const uint8_t *)hapd;
    uint8_t *match = NULL;
    int candidates = 0;
    usb_link_log("hostap wpa_sm scan start hapd=%p auth=%p t_ms=%lld",
                 hapd, s_wpa_auth,
                 (long long)(esp_timer_get_time() / 1000));
    // Level 0: hapd slots directly; level 1: slots in targets
    // (sta_info). Bound target scan to 1024 B.
    for (int level = 0; level < 2; level++) {
        for (int off = 0; off < 4096; off += 4) {
            uint32_t v;
            memcpy(&v, base + off, 4);
            if (!ptr_plausible(v)) {
                continue;
            }
            const uint8_t *targets[1];
            int ntargets = 0;
            if (level == 0) {
                targets[ntargets++] = (const uint8_t *)(uintptr_t)v;
            }
            for (int t = 0; t < ntargets; t++) {
                uint32_t state = 0;
                if (!sm_signature(targets[t], s_patch_mac, &state)) {
                    continue;
                }
                if (match == (uint8_t *)targets[t]) {
                    continue;
                }
                candidates++;
                usb_link_log("hostap wpa_sm candidate level=%d hapd_off=%d sm=%p state=%lu",
                             level, off, targets[t],
                             (unsigned long)state);
                match = (uint8_t *)targets[t];
            }
            if (level == 1) {
                if (!ptr_dram_span(v, 1024)) {
                    continue;
                }
                const uint8_t *sta = (const uint8_t *)(uintptr_t)v;
                for (int soff = 0; soff < 1024; soff += 4) {
                    uint32_t sv;
                    memcpy(&sv, sta + soff, 4);
                    if (!ptr_plausible(sv)) {
                        continue;
                    }
                    const uint8_t *cand =
                        (const uint8_t *)(uintptr_t)sv;
                    uint32_t state = 0;
                    if (!sm_signature(cand, s_patch_mac, &state)) {
                        continue;
                    }
                    if (match == (uint8_t *)cand) {
                        continue;
                    }
                    candidates++;
                    usb_link_log("hostap wpa_sm candidate level=1 hapd_off=%d sta_off=%d sm=%p state=%lu",
                                 off, soff, cand,
                                 (unsigned long)state);
                    match = (uint8_t *)cand;
                }
            }
        }
    }
    if (candidates != 1 || match == NULL) {
        usb_link_log("hostap wpa_sm neutralize: candidates=%d, NOT patched",
                     candidates);
        return;
    }
    uint32_t before[20];
    memcpy(before, match, sizeof(before));
    usb_link_log("hostap wpa_sm before sm=%p state=%lu gstate=%lu TimeoutCtr=%ld GTimeoutCtr=%ld TimeoutEvt=%ld Disconnect=%ld reason=%u",
                 match, (unsigned long)before[4],
                 (unsigned long)before[5], (long)before[12],
                 (long)before[13], (long)before[14],
                 (long)before[10],
                 (unsigned)(before[11] & 0xffffu));
    // PTKINITDONE + clear disconnect/timeout machinery. Keep
    // Init/AuthenticationRequest/ANonce/PTK untouched.
    uint32_t done = 11, zero = 0;
    memcpy(match + 16, &done, 4);  // wpa_ptk_state
    memcpy(match + 20, &zero, 4);  // wpa_ptk_group_state=IDLE
    memcpy(match + 28, &zero, 4);  // DeauthenticationRequest
    memcpy(match + 40, &zero, 4);  // Disconnect
    memcpy(match + 44, &zero, 4);  // disconnect_reason + pad
    memcpy(match + 48, &zero, 4);  // TimeoutCtr
    memcpy(match + 52, &zero, 4);  // GTimeoutCtr
    memcpy(match + 56, &zero, 4);  // TimeoutEvt
    memcpy(match + 76, &zero, 4);  // GUpdateStationKeys
    uint32_t after_state, after_ctr;
    memcpy(&after_state, match + 16, 4);
    memcpy(&after_ctr, match + 48, 4);
    usb_link_log("hostap wpa_sm neutralized sm=%p state %lu->%lu TimeoutCtr->%ld t_ms=%lld assoc_elapsed_ms=%lld",
                 match, (unsigned long)before[4],
                 (unsigned long)after_state, (long)after_ctr,
                 (long long)(esp_timer_get_time() / 1000),
                 (long long)(s_assoc_t_ms
                                 ? esp_timer_get_time() / 1000 -
                                       s_assoc_t_ms
                                 : -1));
}

static void hostap_patch_conf_wpa(int32_t value, const char *why)
{
    if (s_wpa_auth == NULL) {
        return;
    }
    int32_t before;
    memcpy(&before, s_wpa_auth + 20, 4);
    memcpy(s_wpa_auth + 20, &value, 4);
    int32_t after;
    memcpy(&after, s_wpa_auth + 20, 4);
    s_conf_patched = (after == 0);
    int64_t now_ms = esp_timer_get_time() / 1000;
    usb_link_log("hostap conf.wpa %ld->%ld why=%s t_ms=%lld assoc_elapsed_ms=%lld",
                 (long)before, (long)after, why, (long long)now_ms,
                 (long long)(s_assoc_t_ms ? now_ms - s_assoc_t_ms : -1));
}

static void patch_task(void *arg)
{
    (void)arg;
    hostap_neutralize_wpa_sm();
    hostap_patch_conf_wpa(0, "delayed-after-assoc");
    vTaskDelete(NULL);
}

static void patch_timer_cb(void *arg)
{
    (void)arg;
    s_patch_pending = 0;
    // Run the heap scan + logging on a real task stack, not the
    // esp_timer task (default 3584 B; vsnprintf alone is heavy).
    if (xTaskCreatePinnedToCore(patch_task, "wpa_patch", 8192, NULL,
                                9, NULL, tskNO_AFFINITY) != pdPASS) {
        usb_link_log("hostap patch task create failed, running inline");
        hostap_neutralize_wpa_sm();
        hostap_patch_conf_wpa(0, "delayed-after-assoc");
    }
}

static void hostap_schedule_eapol_disable(const uint8_t mac[6],
                                          int delay_ms, const char *why)
{
    if (mac != NULL) {
        memcpy(s_patch_mac, mac, 6);
        s_patch_mac_valid = 1;
    }
    if (s_wpa_auth == NULL || s_conf_patched || s_patch_pending) {
        return;
    }
    if (s_patch_timer == NULL) {
        esp_timer_create_args_t args = {
            .callback = patch_timer_cb,
            .name = "wpa_patch",
        };
        if (esp_timer_create(&args, &s_patch_timer) != ESP_OK) {
            usb_link_log("hostap patch timer create failed");
            return;
        }
    }
    if (esp_timer_start_once(s_patch_timer,
                             (uint64_t)delay_ms * 1000) == ESP_OK) {
        s_patch_pending = 1;
        usb_link_log("hostap conf.wpa patch scheduled +%dms why=%s t_ms=%lld",
                     delay_ms, why,
                     (long long)(esp_timer_get_time() / 1000));
    }
}

static void hostap_restore_conf_wpa(const char *why)
{
    if (s_patch_timer != NULL) {
        esp_timer_stop(s_patch_timer);
    }
    s_patch_pending = 0;
    if (s_conf_patched) {
        hostap_patch_conf_wpa(2, why);
    }
    s_assoc_t_ms = 0;
}

static void hostap_locate_authenticator(void)
{
    s_wpa_auth = NULL;
    s_conf_patched = 0;
    s_patch_pending = 0;
    void *hapd = hostapd_get_hapd_data();
    void *priv = esp_wifi_get_hostap_private_internal();
    if (hapd == NULL) {
        hapd = priv;
    }
    if (hapd == NULL) {
        usb_link_log("hostap locate: no hapd, deferred patch unavailable");
        return;
    }
    const uint8_t *base = (const uint8_t *)hapd;
    uint8_t *match = NULL;
    int match_off = -1, match_mac_off = -1, candidates = 0;
    for (int off = 0; off < 4096; off += 4) {
        uint32_t v;
        memcpy(&v, base + off, 4);
        if (!ptr_plausible(v)) {
            continue;
        }
        int mac_off = -1;
        if (!authenticator_signature((const uint8_t *)(uintptr_t)v,
                                     &mac_off)) {
            continue;
        }
        if (match == (uint8_t *)(uintptr_t)v) {
            continue; // same authenticator via another slot
        }
        candidates++;
        usb_link_log("hostap wpa_auth candidate hapd_off=%d auth=%p mac_off=%d",
                     off, (void *)(uintptr_t)v, mac_off);
        match = (uint8_t *)(uintptr_t)v;
        match_off = off;
        match_mac_off = mac_off;
    }
    if (candidates != 1) {
        usb_link_log("hostap locate: candidates=%d hapd=%p, deferred patch unavailable",
                     candidates, hapd);
        return;
    }
    s_wpa_auth = match;
    int32_t cur;
    memcpy(&cur, match + 20, 4);
    usb_link_log("hostap wpa_auth located hapd_off=%d auth=%p mac_off=%d conf.wpa=%ld (patch deferred until after assoc)",
                 match_off, match, match_mac_off, (long)cur);
}

void radio_ap_rx_counts(uint32_t out[4])
{
    memcpy(out, s_rx_ethertype_counts, sizeof(s_rx_ethertype_counts));
}

esp_err_t radio_ap_install_rx_intercept(void)
{
    esp_err_t err = esp_wifi_internal_reg_rxcb(WIFI_IF_AP, ap_rx_cb);
    ESP_LOGI(TAG, "rx intercept install: %s", esp_err_to_name(err));
    return err;
}

// Advertisement retransmission state. The frame is built by the host;
// we only repeat it. Linux PC_SERVER resends the identical frame
// every 100 ms and only rebuilds on state changes.
static uint8_t s_adv_frame[1500];
static size_t s_adv_len;
static uint16_t s_adv_interval_ms;
static volatile uint32_t s_adv_count;
static SemaphoreHandle_t s_adv_mutex;
static TaskHandle_t s_adv_task;


// --- Manual association bypass (gate 2, 2026-12-06) -------------
// Hardware result: Switch 2 sends probe-req -> open auth ->
// assoc-req (cap=0x0431, correct 32-char hex SSID, RSN IE
// CCMP/CCMP/PSK caps 0x0000, no PMF) but ESP-IDF hostap returns
// no assoc-resp and raises no AP_STACONNECTED; the Switch deauths
// reason=3 after ~1.1 s and retries. pmf_cfg.capable=true did
// not change this (Switch RSN caps are 0, PMF is not involved).
// The Linux PC_SERVER never relies on hostap: ldn_nl80211.py
// hand-builds mgmt responses (build_assoc_response) and installs
// the station + static CCMP key via nl80211. We mirror that:
// promiscuous RX enqueues assoc/reassoc-req (and deauth/disassoc
// for cleanup), this task validates the SSID, installs the
// pairwise static key, raw-TXs an assoc-resp byte-identical in
// shape to the Linux one, and notifies the host with the same
// EVT_STA_CONNECTED hostap would have produced, so host logic
// (pairwise install, ARP, LDN auth) runs unchanged.
//
// Linux build_assoc_response shape (followed exactly):
//   cap=0x0411, status=0, AID field = aid|0xC000,
//   IEs = Supported Rates only [82 84 8b 96 24 30 48 6c]
//   (no RSN IE, no HT IE in the Linux assoc-resp).
// Auth is NOT answered manually: hostap's open-auth response
// evidently works (Switch proceeds to assoc-req), and a second
// auth-resp could only confuse the peer. If assoc succeeds but
// hostap later deauths the unknown station, the deauth/disassoc
// cleanup below plus the mgmt log will show it.
// AP authmode is WPA2_PSK with EAPOL TX dropped (fw 0.3.3,
// see radio_ap_start/ap_tx_cb): hostap EAPOL made the Switch
// deauth reason=15 ~4 s after assoc; OPEN+appie failed assoc.
static char s_ap_ssid[33];
static uint8_t s_ap_ssid_len;

typedef struct {
    uint8_t subtype; // 0 assoc-req, 2 reassoc-req, 10 disassoc, 12 deauth
    uint8_t mac[6];
    uint8_t ssid[32];
    uint8_t ssid_len;
    uint8_t has_rates;
    uint16_t reason;
} mgmt_event_t;

static QueueHandle_t s_mgmt_queue;

esp_err_t radio_ap_queue_mgmt_event(uint8_t subtype, const uint8_t mac[6],
                                    const uint8_t *ssid, uint8_t ssid_len,
                                    int has_rates, uint16_t reason)
{
    if (s_mgmt_queue == NULL || !s_running ||
        s_mode != RADIO_MODE_LDN) {
        return ESP_ERR_INVALID_STATE;
    }
    mgmt_event_t ev = {0};
    ev.subtype = subtype;
    memcpy(ev.mac, mac, 6);
    if (ssid != NULL && ssid_len > 0) {
        if (ssid_len > sizeof(ev.ssid)) ssid_len = sizeof(ev.ssid);
        memcpy(ev.ssid, ssid, ssid_len);
        ev.ssid_len = ssid_len;
    }
    ev.has_rates = has_rates ? 1 : 0;
    ev.reason = reason;
    // Non-blocking: called from promiscuous RX callback.
    return xQueueSend(s_mgmt_queue, &ev, 0) == pdTRUE ? ESP_OK
                                                       : ESP_ERR_NO_MEM;
}

static void handle_mgmt_event(const mgmt_event_t *ev)
{
    if (ev->subtype == 10 || ev->subtype == 12) {
        hostap_restore_conf_wpa("manual-deauth");
        int aid = station_table_remove_manual(ev->mac);
        if (aid >= 0) {
            uint8_t payload[8];
            memcpy(payload, ev->mac, 6);
            memcpy(payload + 6, &ev->reason, 2);
            usb_link_send(EVT_STA_DISCONNECTED, 0, payload,
                          sizeof(payload));
            usb_link_log("manual station removed mac=%02x:%02x:%02x:%02x:%02x:%02x aid=%d reason=%d",
                         ev->mac[0], ev->mac[1], ev->mac[2], ev->mac[3],
                         ev->mac[4], ev->mac[5], aid, ev->reason);
        }
        return;
    }
    // assoc-req / reassoc-req: SSID must match ours (Linux checks
    // the same); anything else is not for this LDN group.
    // Exception (fw 0.4.3): ev->ssid_len==0 is accepted, because
    // queue_mgmt_for_manual_assoc() in promisc.c only queues
    // frames whose addr1 AND addr3 already equal our AP MAC, so
    // the frame is unambiguously addressed to this AP; a zero
    // length there means SSID extraction failed, not a foreign
    // group (2026-12-07 19:46 JST exFAT attempt). A non-empty
    // SSID that differs is still rejected.
    if (ev->ssid_len == 0) {
        usb_link_log("manual assoc ssid_len=0 accepted (addr1/addr3 "
                     "already matched AP MAC, ap_ssid_len=%d)",
                     s_ap_ssid_len);
    } else if (ev->ssid_len != s_ap_ssid_len ||
               memcmp(ev->ssid, s_ap_ssid, s_ap_ssid_len) != 0) {
        usb_link_log("manual assoc ignored: ssid mismatch "
                     "ev_ssid_len=%d ap_ssid_len=%d",
                     ev->ssid_len, s_ap_ssid_len);
        return;
    }
    if (!ev->has_rates) {
        usb_link_log("manual assoc ignored: no rates IE");
        return;
    }
    int is_new = 0;
    int aid = station_table_add_manual(ev->mac, &is_new);
    if (aid < 0) {
        usb_link_log("manual assoc ignored: station table full");
        return;
    }
    // esp_wifi_80211_tx cannot send assoc-resp (whitelist:
    // beacon/probe/action/non-QoS data; ESP_ERR_INVALID_ARG on
    // hardware 2026-12-06 20:23 JST), so hostap answers assoc.
    // Queue pairwise key+authorize HERE, at assoc-req seen:
    // empirically required for hostap assoc completion. The
    // 20:23/20:27 runs (key queued at assoc-req) reached
    // AP_STACONNECTED + LDN AuthRequest, while deferring the
    // key to AP_STACONNECTED (20:31 run) broke association
    // entirely: assoc-req x3, deauth reason=3 after ~1.1 s
    // each, no AP_STACONNECTED. AP_STACONNECTED also queues
    // (coalesced in static_key.c if already pending).
    esp_err_t key_rc = ESP_ERR_INVALID_STATE;
    if (static_key_have_key()) {
        key_rc = static_key_install_pairwise_async(ev->mac);
    }
    usb_link_log("manual assoc seen mac=%02x:%02x:%02x:%02x:%02x:%02x "
                 "aid=%d key_queue_rc=%d t_ms=%lld (assoc-resp via hostap)",
                 ev->mac[0], ev->mac[1], ev->mac[2], ev->mac[3],
                 ev->mac[4], ev->mac[5], aid, (int)key_rc,
                 (long long)(esp_timer_get_time() / 1000));
    (void)is_new;
}

static void mgmt_task(void *arg)
{
    (void)arg;
    mgmt_event_t ev;
    for (;;) {
        if (xQueueReceive(s_mgmt_queue, &ev, portMAX_DELAY) == pdTRUE) {
            handle_mgmt_event(&ev);
        }
    }
}

static void wifi_event_handler(void *arg, esp_event_base_t base,
                               int32_t id, void *data)
{
    (void)arg;
    if (base != WIFI_EVENT) {
        return;
    }
    if (id == WIFI_EVENT_AP_START && s_mode == RADIO_MODE_LDN) {
        // esp_netif's default handler registers its RX callback
        // on this event too; (re)install ours. Registration is
        // idempotent and also repeated on SET_DATA_KEY, which
        // happens after AP start in the gate-2 flow, so the
        // final registration is ours regardless of handler order.
        radio_ap_install_rx_intercept();
    } else if (id == WIFI_EVENT_AP_STACONNECTED) {
        wifi_event_ap_staconnected_t *e = data;
        station_table_add(e->mac, e->aid);
        if (s_mode == RADIO_MODE_LDN && static_key_have_key()) {
            static_key_install_pairwise_async(e->mac);
        }
        int already = 0;
        for (int i = 0; i < MAX_STATIONS; i++) {
            if (s_stations[i].used &&
                memcmp(s_stations[i].mac, e->mac, 6) == 0) {
                already = s_stations[i].notified;
                s_stations[i].notified = 1;
            }
        }
        if (!already) {
            uint8_t payload[7];
            memcpy(payload, e->mac, 6);
            payload[6] = e->aid;
            usb_link_send(EVT_STA_CONNECTED, 0, payload, sizeof(payload));
            s_assoc_t_ms = esp_timer_get_time() / 1000;
            if (s_mode == RADIO_MODE_LDN) {
                hostap_schedule_eapol_disable(e->mac, 800,
                                              "sta-connected");
            }
        }
        usb_link_log("event AP_STACONNECTED mac=%02x:%02x:%02x:%02x:%02x:%02x aid=%d t_ms=%lld%s",
                     e->mac[0], e->mac[1], e->mac[2], e->mac[3],
                     e->mac[4], e->mac[5], e->aid,
                     (long long)(esp_timer_get_time() / 1000),
                     already ? " (dup, host event suppressed)" : "");
    } else if (id == WIFI_EVENT_AP_STADISCONNECTED) {
        wifi_event_ap_stadisconnected_t *e = data;
        if (s_mode == RADIO_MODE_LDN) {
            hostap_restore_conf_wpa("sta-disconnected");
        }
        station_table_remove(e->mac);
        uint8_t payload[8];
        memcpy(payload, e->mac, 6);
        memcpy(payload + 6, &e->reason, 2);
        usb_link_send(EVT_STA_DISCONNECTED, 0, payload, sizeof(payload));
        ESP_LOGI(TAG, "station disconnected reason=%d", e->reason);
        usb_link_log("event AP_STADISCONNECTED mac=%02x:%02x:%02x:%02x:%02x:%02x reason=%d t_ms=%lld eapol_dropped=%lu tx_forwarded=%lu",
                     e->mac[0], e->mac[1], e->mac[2], e->mac[3],
                     e->mac[4], e->mac[5], e->reason,
                     (long long)(esp_timer_get_time() / 1000),
                     (unsigned long)s_tx_eapol_dropped,
                     (unsigned long)s_tx_forwarded);
    }
}

// DHCP lease notification for the offline AP: lets the host GUI
// auto-fill the console IP. Harmless in LDN mode (DHCP is stopped
// there, so this never fires).
static void ip_event_handler(void *arg, esp_event_base_t base,
                             int32_t id, void *data)
{
    (void)arg;
    if (base != IP_EVENT || id != IP_EVENT_AP_STAIPASSIGNED) {
        return;
    }
    ip_event_ap_staipassigned_t *e = data;
    uint8_t payload[10];
    memcpy(payload, e->mac, 6);
    memcpy(payload + 6, &e->ip.addr, 4);
    usb_link_send(EVT_STA_IP, 0, payload, sizeof(payload));
    usb_link_log("dhcp lease mac=%02x:%02x:%02x:%02x:%02x:%02x "
                 "ip=%d.%d.%d.%d",
                 e->mac[0], e->mac[1], e->mac[2], e->mac[3],
                 e->mac[4], e->mac[5], payload[6], payload[7],
                 payload[8], payload[9]);
}

esp_err_t radio_ap_init(void)
{
    s_adv_mutex = xSemaphoreCreateMutex();
    if (s_adv_mutex == NULL) {
        return ESP_ERR_NO_MEM;
    }
    s_mgmt_queue = xQueueCreate(8, sizeof(mgmt_event_t));
    if (s_mgmt_queue == NULL) {
        return ESP_ERR_NO_MEM;
    }
    if (xTaskCreatePinnedToCore(mgmt_task, "mgmt_assoc", 4096, NULL, 9,
                                NULL, tskNO_AFFINITY) != pdPASS) {
        return ESP_ERR_NO_MEM;
    }
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    s_ap_netif = esp_netif_create_default_wifi_ap();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_event_handler, NULL, NULL));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        IP_EVENT, IP_EVENT_AP_STAIPASSIGNED, ip_event_handler,
        NULL, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_AP));
    esp_read_mac(s_ap_mac, ESP_MAC_WIFI_SOFTAP);
    promisc_set_ap_mac(s_ap_mac);
    return ESP_OK;
}

esp_err_t radio_ap_start(const radio_ap_config_t *cfg)
{
    if (s_running) {
        return ESP_ERR_INVALID_STATE;
    }
    if (cfg->channel != 1 && cfg->channel != 6 && cfg->channel != 11) {
        return ESP_ERR_INVALID_ARG;
    }

    // Static IP for the AP netif; no DHCP server (LDN assigns the
    // peer address in host logic).
    memcpy(s_host_ip, cfg->host_ip, 4);
    esp_netif_ip_info_t ip_info = {0};
    memcpy(&ip_info.ip.addr, cfg->host_ip, 4);
    ip_info.netmask.addr = 0x00FFFFFF; // 255.255.255.0 in network order bytes
    esp_err_t err = esp_netif_dhcps_stop(s_ap_netif);
    ESP_LOGI(TAG, "dhcps_stop: %s", esp_err_to_name(err));
    err = esp_netif_set_ip_info(s_ap_netif, &ip_info);
    ESP_LOGI(TAG, "set_ip_info: %s", esp_err_to_name(err));
    if (err != ESP_OK) {
        return err;
    }

    wifi_config_t wifi_cfg = {0};
    size_t ssid_len = cfg->ssid_len;
    if (ssid_len > sizeof(wifi_cfg.ap.ssid)) {
        ssid_len = sizeof(wifi_cfg.ap.ssid);
    }
    memcpy(wifi_cfg.ap.ssid, cfg->ssid, ssid_len);
    wifi_cfg.ap.ssid_len = (uint8_t)ssid_len;
    memcpy(s_ap_ssid, cfg->ssid, ssid_len);
    s_ap_ssid[ssid_len] = '\0';
    s_ap_ssid_len = (uint8_t)ssid_len;
    // WPA2_PSK restored (fw 0.3.3): OPEN+appie (0.3.1/0.3.2)
    // made the Switch send probe-req only, never auth/assoc
    // (2211-0257). Diagnosis 2026-12-06 22:28 JST: with WPA2_PSK,
    // esp_hostap starts the EAPOL 4-way handshake on association
    // (wpa_auth_sta_associated). LDN has no EAPOL (static CCMP
    // key, 0x88B7 auth), so the Switch deauthenticates itself
    // with reason 15 (4-way handshake timeout) ~4 s after assoc
    // -- observed in every Gate2/Gate3 run (assoc->deauth
    // 3.0-4.1 s, reason=15, src=Switch). That killed real
    // delivery: the update confirmation screen appeared and the
    // group dissolved before the user could press start.
    // esp_wifi_wpa_ptk_init_done_internal only authorizes the
    // station in the blob; it does not stop hostap's EAPOL.
    // fw 0.3.3 instead drops hostap's EAPOL frames in the TX
    // callback (ap_tx_cb above), so the Switch sees the Linux
    // raw-AP shape (RSN beacon, no EAPOL) while assoc/LDN/
    // delivery keep the Gate2-proven WPA2_PSK path. Dummy
    // password: LDN peer never uses it (static data key).
    wifi_cfg.ap.channel = cfg->channel;
    wifi_cfg.ap.authmode = WIFI_AUTH_WPA2_PSK;
    memcpy(wifi_cfg.ap.password, "nx2-ldn-dummy",
           sizeof("nx2-ldn-dummy"));
    wifi_cfg.ap.pairwise_cipher = WIFI_CIPHER_TYPE_CCMP;
    wifi_cfg.ap.ssid_hidden = 1;
    wifi_cfg.ap.max_connection = 2;
    wifi_cfg.ap.dtim_period = 1;
    wifi_cfg.ap.beacon_interval = 100;
    // No GTK rekey: hostap must not rotate the group key away
    // from the static LDN data key installed at idx 1. 0 is the
    // documented "disabled" value in hostap terms; whether the
    // ESP-IDF blob honors 0 as disable (vs. its own default) is
    // unverified. Group key installed once at join enable only
    // (0.2.4: per-pairwise re-install removed as GTK/PN suspect).
    // See docs/gate2-internal-apis.md.
    wifi_cfg.ap.gtk_rekey_interval = 0;
    // PMF off: gate-2 run 2026-12-06 20:19 JST showed the Switch
    // assoc-req RSN caps are 0x0000 (no PMF) and pmf capable=true
    // did not fix hostap's missing assoc-resp, so revert to false
    // to keep the beacon RSN shape closest to the Linux reference
    // (caps 0x000c, no MFPC/MFPR). Association is now answered
    // manually (see manual assoc bypass above).
    wifi_cfg.ap.pmf_cfg.capable = false;
    wifi_cfg.ap.pmf_cfg.required = false;

    // Match the Linux reference AP shape as closely as the blob
    // allows: 2.4 GHz 802.11b/g/n only (no 11ax HE IEs the LDN
    // peer may not expect) and HT20 (no HT40 secondary channel).
    // ESP-IDF defaults already are b/g/n + HT20 on ESP32-S3, but
    // set them explicitly so sdkconfig drift cannot change the
    // beacon/probe-response shape. Errors are logged, not fatal.
    err = esp_wifi_set_protocol(
        WIFI_IF_AP, WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G |
                        WIFI_PROTOCOL_11N);
    ESP_LOGI(TAG, "set_protocol b/g/n: %s", esp_err_to_name(err));
    err = esp_wifi_set_bandwidth(WIFI_IF_AP, WIFI_BW20);
    ESP_LOGI(TAG, "set_bandwidth HT20: %s", esp_err_to_name(err));

    err = esp_wifi_set_config(WIFI_IF_AP, &wifi_cfg);
    ESP_LOGI(TAG, "set_config: %s", esp_err_to_name(err));
    if (err != ESP_OK) {
        return err;
    }
    s_mode = RADIO_MODE_LDN;
    // Register EAPOL-dropping TX callback before start so no
    // hostap EAPOL frame can slip out on first assoc; log rc.
    usb_link_log("tx cb register rc=%d",
        (int)esp_wifi_register_tx_cb_internal(ap_tx_cb, WIFI_IF_AP));
    err = esp_wifi_start();
    if (err == ESP_OK) {
        // No modem power-save buffering surprises in AP mode.
        esp_err_t ps_err = esp_wifi_set_ps(WIFI_PS_NONE);
        usb_link_log("wifi ps none rc=%d dtim=1 ampdu=off", (int)ps_err);
    }
    ESP_LOGI(TAG, "wifi_start: %s", esp_err_to_name(err));
    if (err != ESP_OK) {
        s_mode = RADIO_MODE_NONE;
        return err;
    }
    usb_link_log("tx cb register post-start rc=%d eapol_dropped=%lu forwarded=%lu",
        (int)esp_wifi_register_tx_cb_internal(ap_tx_cb, WIFI_IF_AP),
        (unsigned long)s_tx_eapol_dropped,
        (unsigned long)s_tx_forwarded);
    // fw 0.3.7: locate wpa_authenticator now, but keep
    // conf.wpa=2 through assoc; patch deferred (see above).
    hostap_locate_authenticator();
    // TODO(gate1): verify TX rate behavior. Real hardware sends the
    // advertisement at HT MCS3; esp_wifi_config_80211_tx() may be
    // needed if the default rate is not accepted.
    s_running = 1;
    radio_ap_install_rx_intercept();
    ESP_LOGI(TAG, "AP started ch=%d", cfg->channel);
    return ESP_OK;
}

static esp_err_t radio_ap_stop_common(void)
{
    if (!s_running) {
        s_mode = RADIO_MODE_NONE;
        return ESP_OK;
    }
    radio_ap_set_advertisement(NULL, 0, 0);
    if (s_mode == RADIO_MODE_LDN) {
        hostap_restore_conf_wpa("ap-stop");
    }
    if (s_mode == RADIO_MODE_OFFLINE) {
        esp_netif_dhcps_stop(s_ap_netif);
    }
    s_wpa_auth = NULL;
    memset(s_stations, 0, sizeof(s_stations));
    s_ap_ssid_len = 0;
    esp_err_t err = esp_wifi_stop();
    s_running = 0;
    s_mode = RADIO_MODE_NONE;
    return err;
}

esp_err_t radio_ap_stop(void)
{
    return radio_ap_stop_common();
}

esp_err_t radio_offline_ap_start(const radio_offline_ap_config_t *cfg)
{
    if (s_running) {
        return ESP_ERR_INVALID_STATE;
    }
    if (cfg->channel != 1 && cfg->channel != 6 && cfg->channel != 11) {
        return ESP_ERR_INVALID_ARG;
    }
    if (cfg->ssid_len == 0 || cfg->ssid_len > 32 ||
        cfg->password_len < 8 || cfg->password_len > 63) {
        return ESP_ERR_INVALID_ARG;
    }

    // Static AP address + DHCP server. No NAT is enabled anywhere
    // in this firmware and there is no STA uplink, so associated
    // stations can only reach the ESP32 itself (and each other):
    // the console never touches the internet through this AP.
    memcpy(s_host_ip, cfg->ap_ip, 4);
    esp_netif_ip_info_t ip_info = {0};
    memcpy(&ip_info.ip.addr, cfg->ap_ip, 4);
    memcpy(&ip_info.gw.addr, cfg->ap_ip, 4);
    ip_info.netmask.addr = 0x00FFFFFF; // 255.255.255.0
    esp_err_t err = esp_netif_dhcps_stop(s_ap_netif);
    ESP_LOGI(TAG, "offline dhcps_stop: %s", esp_err_to_name(err));
    err = esp_netif_set_ip_info(s_ap_netif, &ip_info);
    ESP_LOGI(TAG, "offline set_ip_info: %s", esp_err_to_name(err));
    if (err != ESP_OK) {
        return err;
    }

    wifi_config_t wifi_cfg = {0};
    memcpy(wifi_cfg.ap.ssid, cfg->ssid, cfg->ssid_len);
    wifi_cfg.ap.ssid_len = cfg->ssid_len;
    memcpy(s_ap_ssid, cfg->ssid, cfg->ssid_len);
    s_ap_ssid[cfg->ssid_len] = '\0';
    s_ap_ssid_len = cfg->ssid_len;
    memcpy(wifi_cfg.ap.password, cfg->password, cfg->password_len);
    wifi_cfg.ap.channel = cfg->channel;
    wifi_cfg.ap.authmode = WIFI_AUTH_WPA2_PSK;
    wifi_cfg.ap.pairwise_cipher = WIFI_CIPHER_TYPE_CCMP;
    wifi_cfg.ap.ssid_hidden = 0; // visible: user picks it on-console
    wifi_cfg.ap.max_connection = 2;
    wifi_cfg.ap.dtim_period = 1;
    wifi_cfg.ap.beacon_interval = 100;
    wifi_cfg.ap.gtk_rekey_interval = 3600; // normal AP behaviour
    wifi_cfg.ap.pmf_cfg.capable = false;
    wifi_cfg.ap.pmf_cfg.required = false;

    err = esp_wifi_set_protocol(
        WIFI_IF_AP, WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G |
                        WIFI_PROTOCOL_11N);
    ESP_LOGI(TAG, "offline set_protocol: %s", esp_err_to_name(err));
    err = esp_wifi_set_bandwidth(WIFI_IF_AP, WIFI_BW20);
    ESP_LOGI(TAG, "offline set_bandwidth: %s", esp_err_to_name(err));
    err = esp_wifi_set_config(WIFI_IF_AP, &wifi_cfg);
    ESP_LOGI(TAG, "offline set_config: %s", esp_err_to_name(err));
    if (err != ESP_OK) {
        return err;
    }
    s_mode = RADIO_MODE_OFFLINE;
    err = esp_wifi_start();
    if (err != ESP_OK) {
        s_mode = RADIO_MODE_NONE;
        ESP_LOGI(TAG, "offline wifi_start: %s", esp_err_to_name(err));
        return err;
    }
    esp_wifi_set_ps(WIFI_PS_NONE);
    err = esp_netif_dhcps_start(s_ap_netif);
    ESP_LOGI(TAG, "offline dhcps_start: %s", esp_err_to_name(err));
    // ESP-IDF's default AP handler may already have started the
    // DHCP server on AP_START; that is success for our purposes.
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        esp_wifi_stop();
        s_mode = RADIO_MODE_NONE;
        return err;
    }
    s_running = 1;
    usb_link_log("offline AP started ssid=%s ch=%d ap_ip=%d.%d.%d.%d "
                 "(no NAT, no internet)",
                 s_ap_ssid, cfg->channel, cfg->ap_ip[0],
                 cfg->ap_ip[1], cfg->ap_ip[2], cfg->ap_ip[3]);
    return ESP_OK;
}

esp_err_t radio_offline_ap_stop(void)
{
    if (s_mode != RADIO_MODE_OFFLINE) {
        return ESP_OK;
    }
    return radio_ap_stop_common();
}

int radio_offline_ap_running(void)
{
    return s_running && s_mode == RADIO_MODE_OFFLINE;
}

int radio_ap_running(void)
{
    return s_running;
}

void radio_ap_get_mac(uint8_t mac[6])
{
    memcpy(mac, s_ap_mac, 6);
}

void radio_ap_get_host_ip(uint8_t ip[4])
{
    memcpy(ip, s_host_ip, 4);
}

void *radio_ap_get_lwip_netif(void)
{
    return esp_netif_get_netif_impl(s_ap_netif);
}

static void adv_task(void *arg)
{
    (void)arg;
    for (;;) {
        uint16_t interval;
        xSemaphoreTake(s_adv_mutex, portMAX_DELAY);
        interval = s_adv_interval_ms;
        if (interval > 0 && s_adv_len > 0 && s_running) {
            esp_err_t err = esp_wifi_80211_tx(WIFI_IF_AP, s_adv_frame,
                                              (int)s_adv_len, true);
            if (err == ESP_OK) {
                s_adv_count++;
            } else {
                ESP_LOGW(TAG, "advertisement TX failed: %s",
                         esp_err_to_name(err));
            }
        }
        xSemaphoreGive(s_adv_mutex);
        vTaskDelay(pdMS_TO_TICKS(interval > 0 ? interval : 100));
    }
}

esp_err_t radio_ap_set_advertisement(const uint8_t *frame, size_t len,
                                     uint16_t interval_ms)
{
    if (len > sizeof(s_adv_frame)) {
        return ESP_ERR_INVALID_SIZE;
    }
    xSemaphoreTake(s_adv_mutex, portMAX_DELAY);
    if (len > 0 && frame != NULL) {
        memcpy(s_adv_frame, frame, len);
    }
    s_adv_len = len;
    s_adv_interval_ms = interval_ms;
    xSemaphoreGive(s_adv_mutex);
    if (s_adv_task == NULL) {
        BaseType_t ok = xTaskCreatePinnedToCore(adv_task, "adv_tx", 4096,
                                                NULL, 8, &s_adv_task, tskNO_AFFINITY);
        if (ok != pdPASS) {
            return ESP_ERR_NO_MEM;
        }
    }
    return ESP_OK;
}

uint32_t radio_ap_advertisement_count(void)
{
    return s_adv_count;
}

esp_err_t radio_ap_raw_tx(const uint8_t *frame, size_t len)
{
    if (!s_running || len < 24 || len > 1500) {
        return ESP_ERR_INVALID_ARG;
    }
    return esp_wifi_80211_tx(WIFI_IF_AP, frame, (int)len, true);
}

esp_err_t radio_ap_eth_tx(const uint8_t *frame, size_t len)
{
    if (!s_running || len < 14) {
        return ESP_ERR_INVALID_ARG;
    }
    // esp_wifi_internal_tx takes a mutable buffer.
    return esp_wifi_internal_tx(WIFI_IF_AP, (void *)frame, (uint16_t)len);
}

esp_err_t radio_ap_deauth(const uint8_t mac[6])
{
    int aid = station_table_aid(mac);
    if (aid < 0) {
        return ESP_ERR_NOT_FOUND;
    }
    return esp_wifi_deauth_sta((uint16_t)aid);
}

// Copied from kazuma's NX2 firmware (nx2-windows-esp32/firmware/main/)
// for the bedROP LDN host prototype, 2026-12-14. Modifications, if
// any, are noted inline.
#include "promisc.h"

#include <stdio.h>
#include <string.h>

#include "esp_timer.h"
#include "esp_wifi.h"
#include "proto.h"
#include "radio_ap.h"
#include "usb_link.h"

// Length caps per class. ARP requests are ~60 bytes on the air
// including CCMP overhead. LDN auth frames can carry a challenge
// payload (0x300 bytes) plus headers, so allow up to ~1.2 KB for
// the ToDS=1 fallback; still far below bulk-transfer frame sizes
// repeated at line rate, and auth frames are rare.
#define PROMISC_MAX_TODS0_LEN 256
#define PROMISC_MAX_TODS1_LEN 1280
#define PROMISC_MAX_MGMT_LEN 256

static uint8_t s_filter_flags;
static uint8_t s_ap_mac[6];
static int s_have_ap_mac;
static volatile uint32_t s_forwarded;


// --- Management-frame diagnostics (gate 2 join debugging) -------
// The Switch 2 join attempt on 2026-12-06 produced no association
// event and no data RX, so we need to see where the 802.11 dance
// stops: directed probe? open auth? assoc req? Summaries go to
// the host as EVT_LOG (printed as [esp32] ...), rate-limited per
// (subtype, src) to one line per second so beacon/probe spam from
// neighbours cannot flood the USB link.
static const char *mgmt_subtype_name(int subtype)
{
    switch (subtype) {
    case 0: return "assoc-req";
    case 1: return "assoc-resp";
    case 2: return "reassoc-req";
    case 3: return "reassoc-resp";
    case 4: return "probe-req";
    case 5: return "probe-resp";
    case 8: return "beacon";
    case 10: return "disassoc";
    case 11: return "auth";
    case 12: return "deauth";
    case 13: return "action";
    default: return "mgmt";
    }
}

// Extract SSID IE (id 0) from an IE list; returns length or -1.
// ssid_out receives a NUL-terminated printable rendering ('.' for
// non-printable bytes, so a zeroed hidden SSID shows as dots).
static int extract_ssid(const uint8_t *ies, int ies_len, char *ssid_out,
                        int ssid_out_len)
{
    int off = 0;
    while (off + 2 <= ies_len) {
        int eid = ies[off];
        int ln = ies[off + 1];
        if (off + 2 + ln > ies_len) {
            break;
        }
        if (eid == 0) {
            int n = ln < ssid_out_len - 1 ? ln : ssid_out_len - 1;
            for (int i = 0; i < n; i++) {
                uint8_t c = ies[off + 2 + i];
                ssid_out[i] = (c >= 0x20 && c < 0x7F) ? (char)c : '.';
            }
            ssid_out[n] = '\0';
            return ln;
        }
        off += 2 + ln;
    }
    ssid_out[0] = '\0';
    return -1;
}

#define MGMT_LOG_SLOTS 16
static struct {
    uint8_t src[6];
    uint8_t subtype;
    int64_t last_us;
    uint32_t suppressed;
    int used;
} s_mgmt_log[MGMT_LOG_SLOTS];


// Dump assoc/reassoc-req IEs as a second log line: id:len:hex for
// each IE, hex truncated (RSN 48 / HT caps 45 / VHT caps 191 /
// ext caps 127 / HE caps 255+35 get the most bytes; others 8).
// Gate-2 2026-12-06: Switch assoc-req arrived but hostap sent no
// assoc-resp; the RSN IE (AKM/caps/PMF bits) is the prime suspect,
// so it must be visible verbatim.
static void mgmt_log_ies(const uint8_t *ies, int ies_len)
{
    char buf[240];
    int pos = snprintf(buf, sizeof(buf), "mgmt ies:");
    int off = 0;
    while (off + 2 <= ies_len && pos < (int)sizeof(buf) - 24) {
        int eid = ies[off];
        int ln = ies[off + 1];
        if (off + 2 + ln > ies_len) {
            pos += snprintf(buf + pos, sizeof(buf) - pos,
                            " %d:trunc", eid);
            break;
        }
        int show = ln;
        int cap = (eid == 48 || eid == 45 || eid == 191 ||
                   eid == 127 || eid == 255) ? 32 : 8;
        if (show > cap) show = cap;
        pos += snprintf(buf + pos, sizeof(buf) - pos, " %d:%d:", eid, ln);
        for (int i = 0; i < show && pos < (int)sizeof(buf) - 3; i++) {
            pos += snprintf(buf + pos, sizeof(buf) - pos, "%02x",
                            ies[off + 2 + i]);
        }
        if (show < ln && pos < (int)sizeof(buf) - 3) {
            pos += snprintf(buf + pos, sizeof(buf) - pos, "..");
        }
        off += 2 + ln;
    }
    usb_link_log("%s", buf);
}

static void mgmt_log(const uint8_t *frame, uint16_t len, int subtype,
                     int8_t rssi, uint8_t channel)
{
    const uint8_t *addr1 = frame + 4;
    const uint8_t *addr2 = frame + 10;
    const uint8_t *addr3 = frame + 16;
    int64_t now = esp_timer_get_time();

    // Rate limit per (subtype, src).
    int slot = -1;
    for (int i = 0; i < MGMT_LOG_SLOTS; i++) {
        if (s_mgmt_log[i].used && s_mgmt_log[i].subtype == subtype &&
            memcmp(s_mgmt_log[i].src, addr2, 6) == 0) {
            slot = i;
            break;
        }
        if (!s_mgmt_log[i].used && slot < 0) {
            slot = i;
        }
    }
    uint32_t suppressed = 0;
    if (slot >= 0) {
        if (s_mgmt_log[slot].used &&
            now - s_mgmt_log[slot].last_us < 1000000) {
            s_mgmt_log[slot].suppressed++;
            return;
        }
        suppressed = s_mgmt_log[slot].used ? s_mgmt_log[slot].suppressed : 0;
        memcpy(s_mgmt_log[slot].src, addr2, 6);
        s_mgmt_log[slot].subtype = (uint8_t)subtype;
        s_mgmt_log[slot].last_us = now;
        s_mgmt_log[slot].suppressed = 0;
        s_mgmt_log[slot].used = 1;
    }

    const uint8_t *body = frame + 24;
    int body_len = (int)len - 24;
    char detail[96] = "";
    if ((subtype == 4 || subtype == 0 || subtype == 2) && body_len > 0) {
        // probe-req: IEs at body; assoc/reassoc-req: cap+listen
        // (4B, +6B current AP for reassoc) then IEs.
        int ie_off = subtype == 4 ? 0 : (subtype == 0 ? 4 : 10);
        char ssid[40];
        int ssid_len = body_len > ie_off
                           ? extract_ssid(body + ie_off, body_len - ie_off,
                                          ssid, sizeof(ssid))
                           : -1;
        if (subtype != 4 && body_len >= 2) {
            uint16_t cap = (uint16_t)body[0] | ((uint16_t)body[1] << 8);
            snprintf(detail, sizeof(detail),
                     " cap=0x%04x ssid_len=%d ssid='%s'", cap, ssid_len,
                     ssid);
        } else {
            snprintf(detail, sizeof(detail), " ssid_len=%d ssid='%s'",
                     ssid_len, ssid);
        }
    } else if ((subtype == 8 || subtype == 5) && body_len >= 12) {
        uint16_t cap = (uint16_t)body[10] | ((uint16_t)body[11] << 8);
        snprintf(detail, sizeof(detail), " cap=0x%04x privacy=%d",
                 cap, (cap >> 4) & 1);
    } else if (subtype == 11 && body_len >= 6) {
        uint16_t alg = (uint16_t)body[0] | ((uint16_t)body[1] << 8);
        uint16_t seq = (uint16_t)body[2] | ((uint16_t)body[3] << 8);
        uint16_t status = (uint16_t)body[4] | ((uint16_t)body[5] << 8);
        snprintf(detail, sizeof(detail), " alg=%d seq=%d status=%d", alg,
                 seq, status);
    } else if ((subtype == 1 || subtype == 3) && body_len >= 6) {
        uint16_t cap = (uint16_t)body[0] | ((uint16_t)body[1] << 8);
        uint16_t status = (uint16_t)body[2] | ((uint16_t)body[3] << 8);
        uint16_t aid = (uint16_t)body[4] | ((uint16_t)body[5] << 8);
        snprintf(detail, sizeof(detail), " cap=0x%04x status=%d aid=%d",
                 cap, status, aid & 0x3FFF);
    } else if ((subtype == 10 || subtype == 12) && body_len >= 2) {
        uint16_t reason = (uint16_t)body[0] | ((uint16_t)body[1] << 8);
        snprintf(detail, sizeof(detail), " reason=%d t_ms=%lld", reason,
                 (long long)(esp_timer_get_time() / 1000));
    }

    usb_link_log(
        "mgmt %s src=%02x:%02x:%02x:%02x:%02x:%02x "
        "dst=%02x:%02x:%02x:%02x:%02x:%02x "
        "bssid=%02x:%02x:%02x:%02x:%02x:%02x len=%d rssi=%d ch=%d%s%s",
        mgmt_subtype_name(subtype), addr2[0], addr2[1], addr2[2], addr2[3],
        addr2[4], addr2[5], addr1[0], addr1[1], addr1[2], addr1[3],
        addr1[4], addr1[5], addr3[0], addr3[1], addr3[2], addr3[3],
        addr3[4], addr3[5], len, rssi, channel, detail,
        suppressed ? " (+suppressed)" : "");
    if ((subtype == 0 || subtype == 2) && body_len > (subtype == 0 ? 4 : 10)) {
        int ie_off = subtype == 0 ? 4 : 10;
        mgmt_log_ies(body + ie_off, body_len - ie_off);
    }
    if ((subtype == 8 || subtype == 5) && body_len > 12) {
        mgmt_log_ies(body + 12, body_len - 12);
    }
}


// Queue assoc/reassoc-req and deauth/disassoc addressed to our AP
// for the manual association bypass in radio_ap.c. Extracts the
// raw SSID IE and Supported Rates presence; validation (SSID
// match, AID allocation, key install, resp TX) happens in the
// radio_ap mgmt task, never in this RX callback.
static void queue_mgmt_for_manual_assoc(const uint8_t *frame, uint16_t len,
                                        int subtype)
{
    const uint8_t *addr1 = frame + 4;
    const uint8_t *addr2 = frame + 10;
    const uint8_t *addr3 = frame + 16;
    if (!s_have_ap_mac || memcmp(addr1, s_ap_mac, 6) != 0 ||
        memcmp(addr3, s_ap_mac, 6) != 0 ||
        memcmp(addr2, s_ap_mac, 6) == 0) {
        return;
    }
    const uint8_t *body = frame + 24;
    int body_len = (int)len - 24;
    if (subtype == 10 || subtype == 12) {
        uint16_t reason = body_len >= 2
                              ? (uint16_t)body[0] | ((uint16_t)body[1] << 8)
                              : 0;
        radio_ap_queue_mgmt_event((uint8_t)subtype, addr2, NULL, 0, 0,
                                  reason);
        return;
    }
    int ie_off = subtype == 0 ? 4 : 10; // cap+listen (+current AP)
    if (body_len <= ie_off) {
        return;
    }
    const uint8_t *ies = body + ie_off;
    int ies_len = body_len - ie_off;
    const uint8_t *ssid = NULL;
    uint8_t ssid_len = 0;
    int has_rates = 0;
    int off = 0;
    while (off + 2 <= ies_len) {
        int eid = ies[off];
        int ln = ies[off + 1];
        if (off + 2 + ln > ies_len) {
            break;
        }
        if (eid == 0 && ln <= 32 && ssid == NULL) {
            // First SSID IE wins (fw 0.4.3): do not let trailing
            // bytes after the real IEs (FCS/padding parsed as a
            // bogus zero-length SSID IE) overwrite it. That bug
            // queued ssid_len=0 on 2026-12-07 19:46 JST while the
            // mgmt log (extract_ssid, returns on first SSID) showed
            // the correct 32-byte SSID, so assoc was ignored and
            // the Switch deauthed reason=3 / 2211-0256.
            ssid = ies + off + 2;
            ssid_len = (uint8_t)ln;
        } else if (eid == 1) {
            has_rates = 1;
        }
        off += 2 + ln;
    }
    radio_ap_queue_mgmt_event((uint8_t)subtype, addr2, ssid, ssid_len,
                              has_rates, 0);
}

// Data-frame diagnostics (gate 2, 2026-12-06 20:39 JST): assoc
// completed in 8 ms but no LDN AuthRequest arrived and the Switch
// deauthed after ~1.1 s. Need to see whether hostap emits EAPOL
// (0x888e, unprotected, FromDS) right after assoc and whether the
// Switch sends any data frame at all (protected or not). Log data
// frames involving our AP MAC with direction/protected/subtype and
// the LLC ethertype when unprotected. Rate-limited per category
// (eapol / other) to one line per 200 ms with suppressed count.
// Note promiscuous RX may not capture our own TX; absence of an
// EAPOL line is not proof none was sent.
static void data_log(const uint8_t *frame, uint16_t len, uint16_t fc,
                     int8_t rssi)
{
    if (!s_have_ap_mac) {
        return;
    }
    const uint8_t *addr1 = frame + 4;
    const uint8_t *addr2 = frame + 10;
    const uint8_t *addr3 = frame + 16;
    if (memcmp(addr1, s_ap_mac, 6) != 0 &&
        memcmp(addr2, s_ap_mac, 6) != 0 &&
        memcmp(addr3, s_ap_mac, 6) != 0) {
        return;
    }
    int subtype = (fc >> 4) & 0xF;
    int tods = (fc >> 8) & 1;
    int fromds = (fc >> 9) & 1;
    int protected_frame = (fc >> 14) & 1;
    int order = (fc >> 15) & 1;
    int hdr_len = 24 + ((tods && fromds) ? 6 : 0) +
                  ((subtype & 8) ? 2 : 0) + (order ? 4 : 0);
    int ethertype = -1;
    if (!protected_frame && (int)len >= hdr_len + 8) {
        const uint8_t *llc = frame + hdr_len;
        if (llc[0] == 0xAA && llc[1] == 0xAA && llc[2] == 0x03) {
            ethertype = ((int)llc[6] << 8) | llc[7];
        }
    }
    int cat = ethertype == 0x888E ? 0 : 1;
    static int64_t s_data_last_us[2];
    static uint32_t s_data_suppressed[2];
    int64_t now = esp_timer_get_time();
    if (now - s_data_last_us[cat] < 5000000) {
        s_data_suppressed[cat]++;
        return;
    }
    uint32_t suppressed = s_data_suppressed[cat];
    s_data_suppressed[cat] = 0;
    s_data_last_us[cat] = now;
    usb_link_log(
        "data %s src=%02x:%02x:%02x:%02x:%02x:%02x "
        "dst=%02x:%02x:%02x:%02x:%02x:%02x subtype=%d tods=%d fromds=%d "
        "protected=%d len=%d rssi=%d ethertype=0x%04x t_ms=%lld%s",
        ethertype == 0x888E ? "EAPOL" : "frame",
        addr2[0], addr2[1], addr2[2], addr2[3], addr2[4], addr2[5],
        addr1[0], addr1[1], addr1[2], addr1[3], addr1[4], addr1[5],
        subtype, tods, fromds, protected_frame, len, rssi,
        ethertype < 0 ? 0 : ethertype,
        (long long)(now / 1000), suppressed ? " (+suppressed)" : "");
}

static void promisc_cb(void *buf, wifi_promiscuous_pkt_type_t type)
{
    const wifi_promiscuous_pkt_t *pkt = buf;
    uint16_t len = pkt->rx_ctrl.sig_len;
    if (len < 24) {
        return;
    }
    const uint8_t *frame = pkt->payload;
    uint16_t fc = (uint16_t)frame[0] | ((uint16_t)frame[1] << 8);
    int ftype = (fc >> 2) & 3;
    int tods = (fc >> 8) & 1;
    int fromds = (fc >> 9) & 1;
    int protected_frame = (fc >> 14) & 1;

    int forward = 0;
    if (type == WIFI_PKT_DATA && ftype == 2) {
        if (s_filter_flags & PROMISC_F_MGMT) {
            data_log(frame, len, fc, (int8_t)pkt->rx_ctrl.rssi);
        }
        if ((s_filter_flags & PROMISC_F_TODS0_DATA) && !tods && !fromds &&
            len <= PROMISC_MAX_TODS0_LEN) {
            // Switch 2 ARP broadcast: ToDS=0, FromDS=0, broadcast addr1.
            static const uint8_t bcast[6] = {0xFF, 0xFF, 0xFF,
                                             0xFF, 0xFF, 0xFF};
            if (memcmp(frame + 4, bcast, 6) == 0) {
                forward = 1;
            }
        } else if ((s_filter_flags & PROMISC_F_TODS1_DATA) && tods &&
                   !fromds && protected_frame && s_have_ap_mac &&
                   len >= 180 && len <= PROMISC_MAX_TODS1_LEN &&
                   memcmp(frame + 4, s_ap_mac, 6) == 0) {
            // Candidate LDN auth frame addressed to us. The host
            // decrypts with the session data key and keeps only
            // Ethertype 0x88B7 / ARP; everything else is dropped
            // there. This path exists in case the driver drops
            // data frames from a not-yet-authorized station before
            // the internal RX callback (EVT_ETH_RX) ever sees them.
            // Note: sig_len may include the 4-byte FCS; the host
            // tries decryption with and without it.
            forward = 1;
        }
    } else if (type == WIFI_PKT_MGMT && ftype == 0 &&
               (s_filter_flags & PROMISC_F_MGMT)) {
        int subtype = (fc >> 4) & 0xF;
        // Noise control (2026-12-06 run was drowned in neighbour
        // beacons): log only frames to/from our AP MAC (addr1/2/3),
        // plus broadcast probe-reqs from very strong RSSI (the
        // joining Switch sits next to the board, rssi ~-21; its
        // probe-req is broadcast with empty SSID). Other-AP beacons
        // and probe responses are suppressed entirely. Our own
        // beacons/advertisement action frames stay suppressed.
        // Note: promiscuous RX may not capture our own TX at all,
        // so absence of auth/assoc-resp lines is not proof they
        // were not sent; WIFI_EVENT_AP_STACONNECTED via EVT_LOG is
        // the authoritative association signal.
        int involves_us = s_have_ap_mac &&
            (memcmp(frame + 4, s_ap_mac, 6) == 0 ||
             memcmp(frame + 10, s_ap_mac, 6) == 0 ||
             memcmp(frame + 16, s_ap_mac, 6) == 0);
        int from_us = s_have_ap_mac && memcmp(frame + 10, s_ap_mac, 6) == 0;
        int strong_probe = subtype == 4 && pkt->rx_ctrl.rssi > -50;
        if ((involves_us || strong_probe) &&
            !(from_us && subtype == 13)) {
            mgmt_log(frame, len, subtype, (int8_t)pkt->rx_ctrl.rssi,
                     pkt->rx_ctrl.channel);
        }
        // Manual assoc bypass: only in join mode (host enables
        // PROMISC_F_MGMT together with --enable-join; gate-1
        // advertise-only never queues, so no station can associate
        // there). Queueing is non-blocking; see radio_ap.c.
        if (subtype == 0 || subtype == 2 || subtype == 10 ||
            subtype == 12) {
            queue_mgmt_for_manual_assoc(frame, len, subtype);
        }
        return;
    }
    if (!forward) {
        return;
    }

    // EVENT_RAW_RX payload: rssi:i8, channel:u8, frame[]
    uint8_t payload[2 + PROMISC_MAX_TODS1_LEN];
    payload[0] = (uint8_t)(int8_t)pkt->rx_ctrl.rssi;
    payload[1] = pkt->rx_ctrl.channel;
    memcpy(payload + 2, frame, len);
    if (usb_link_send(EVT_RAW_RX, 0, payload, 2 + len) == 0) {
        s_forwarded++;
    }
}

esp_err_t promisc_init(void)
{
    wifi_promiscuous_filter_t filter = {
        .filter_mask = WIFI_PROMIS_FILTER_MASK_DATA |
                       WIFI_PROMIS_FILTER_MASK_MGMT,
    };
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_filter(&filter));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_rx_cb(promisc_cb));
    return ESP_OK;
}

esp_err_t promisc_set(int enable, uint8_t filter_flags)
{
    s_filter_flags = filter_flags;
    return esp_wifi_set_promiscuous(enable != 0);
}

void promisc_set_ap_mac(const uint8_t mac[6])
{
    memcpy(s_ap_mac, mac, 6);
    s_have_ap_mac = 1;
}

uint32_t promisc_forwarded_count(void)
{
    return s_forwarded;
}

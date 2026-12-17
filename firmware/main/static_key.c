// Copied from kazuma's NX2 firmware (nx2-windows-esp32/firmware/main/)
// for the bedROP LDN host prototype, 2026-12-14. Modifications, if
// any, are noted inline.
#include "static_key.h"

#include <stdbool.h>
#include <string.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "usb_link.h"

// Internal ESP-IDF driver entry points, declared in ESP-IDF's own
// components/wpa_supplicant/esp_supplicant/src/esp_wifi_driver.h
// (Apache-2.0). Declared here directly to avoid depending on
// private include paths. Signatures verified 2026-12-06 against
// the ESP-IDF source as mirrored/indexed online (see
// docs/gate2-internal-apis.md for sources); the build is pinned
// to ESP-IDF v6.1.x because these are internal ABI.
//
//   int esp_wifi_set_ap_key_internal(int alg, const u8 *addr,
//                                    int idx, u8 *key,
//                                    size_t key_len);
//   bool esp_wifi_wpa_ptk_init_done_internal(uint8_t *mac);
//
// alg values come from enum wpa_alg in the same header
// (WIFI_WPA_ALG_CCMP = 3). addr == NULL is expected to address
// the group key; a station MAC addresses the pairwise key. This
// mirrors hostap's driver_ops set_key semantics (addr NULL =
// group key). If the group install with NULL fails we retry with
// the broadcast address, and both results are logged so the
// gate-2 hardware run tells us which form the v6.1 blob accepts.
extern int esp_wifi_set_ap_key_internal(int alg, const uint8_t *addr,
                                        int idx, uint8_t *key,
                                        size_t key_len);
extern bool esp_wifi_wpa_ptk_init_done_internal(uint8_t *mac);

#define WPA_ALG_CCMP 3
#define KEY_IDX_PAIRWISE 0
#define KEY_IDX_GROUP 1

static const char *TAG = "static_key";
static uint8_t s_data_key[STATIC_KEY_LEN];
static int s_have_key;

static esp_err_t install_group_key(void)
{
    static const uint8_t bcast[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
    // addr=NULL wedged the system on v6.1 hardware (2026-12-06);
    // try the broadcast address form only.
    usb_link_log("group key install (addr=bcast) start");
    int rc = esp_wifi_set_ap_key_internal(WPA_ALG_CCMP, bcast,
                                          KEY_IDX_GROUP, s_data_key,
                                          STATIC_KEY_LEN);
    ESP_LOGI(TAG, "group key install (addr=bcast) rc=%d", rc);
    usb_link_log("group key install (addr=bcast) rc=%d", rc);
    return rc == 0 ? ESP_OK : ESP_FAIL;
}

static void group_key_task(void *arg)
{
    (void)arg;
    // Let the SET_DATA_KEY ACK go out first; the internal call
    // appears to wedge the system on v6.1 hardware.
    vTaskDelay(pdMS_TO_TICKS(1000));
    esp_err_t err = install_group_key();
    usb_link_log("group key task done err=%d", (int)err);
    vTaskDelete(NULL);
}

esp_err_t static_key_set_data_key(const uint8_t key[STATIC_KEY_LEN])
{
    memcpy(s_data_key, key, STATIC_KEY_LEN);
    s_have_key = 1;
    // Install asynchronously: the internal call hung the USB RX
    // task on hardware (2026-12-06), blocking the ACK. ACK first,
    // report the result via EVT_LOG.
    usb_link_log("set_data_key: spawning group key task");
    BaseType_t ok = xTaskCreatePinnedToCore(group_key_task, "grp_key",
                                            4096, NULL, 5, NULL, tskNO_AFFINITY);
    return ok == pdPASS ? ESP_OK : ESP_ERR_NO_MEM;
}

int static_key_have_key(void)
{
    return s_have_key;
}

esp_err_t static_key_install_pairwise(const uint8_t mac[6])
{
    if (!s_have_key) {
        return ESP_ERR_INVALID_STATE;
    }
    // Group key is installed once at join enable only
    // (static_key_set_data_key). Re-installing it here on every
    // pairwise install is a GTK/PN-reset suspect for the Switch
    // deauthing ~1 s after assoc-req (fw 0.2.3 run), so it is
    // deliberately skipped in 0.2.4 to isolate that variable.
    usb_link_log("group key re-install skipped (pairwise only)");
    int rc = esp_wifi_set_ap_key_internal(WPA_ALG_CCMP, mac,
                                          KEY_IDX_PAIRWISE, s_data_key,
                                          STATIC_KEY_LEN);
    ESP_LOGI(TAG, "pairwise key install rc=%d", rc);
    // Authorization is a separate step with its own result: the
    // caller logs it but a failure there must not be conflated
    // with key installation (the promiscuous fallback can still
    // deliver the auth frame even if authorization fails).
    return rc == 0 ? ESP_OK : ESP_FAIL;
}

esp_err_t static_key_authorize_station(const uint8_t mac[6])
{
    // LDN has no 4-way handshake: the peer authenticates via
    // Ethertype 0x88B7 with the static data key. ESP-IDF's
    // SoftAP authenticator (hostap, esp_hostap.c) still starts
    // EAPOL on association (wpa_auth_sta_associated) and the
    // driver blob may drop non-EAPOL data frames from a station
    // it does not consider authorized, and may deauthenticate
    // after EAPOL retries time out.
    //
    // esp_wifi_wpa_ptk_init_done_internal(mac) is the blob entry
    // point the supplicant/authenticator side uses to report
    // "PTK installation complete" for a station. Calling it
    // after installing the static pairwise key is our best
    // candidate for marking the station authorized without
    // EAPOL. Its exact semantics in v6.1 are NOT documented;
    // the return value is logged and the gate-2 run must
    // confirm (a) 0x88B7 / IP frames flow and (b) no
    // 4-way-timeout deauth follows. See
    // docs/gate2-internal-apis.md for the fallback ladder
    // (promiscuous capture + host decryption already covers
    // the auth frame itself even if the driver drops it).
    //
    // Deliberately NOT done: replacing the wpa_funcs callback
    // table via esp_wifi_register_wpa_cb_internal. That table
    // is registered by the wpa_supplicant component itself and
    // there is no getter for the original, so replacing it
    // would break hostap/supplicant operation and its layout
    // could not be verified for v6.1 from available sources.
    uint8_t mac_copy[6];
    memcpy(mac_copy, mac, 6);
    bool ok = esp_wifi_wpa_ptk_init_done_internal(mac_copy);
    ESP_LOGI(TAG, "ptk_init_done(mac) -> %d", (int)ok);
    return ok ? ESP_OK : ESP_FAIL;
}

void static_key_clear(void)
{
    memset(s_data_key, 0, sizeof(s_data_key));
    s_have_key = 0;
}

// --- Async pairwise install worker -------------------------------------
// Single worker + small pending table. Duplicate requests for a MAC
// already pending/running are coalesced (manual assoc path, hostap
// AP_STACONNECTED auto-install, and the host CMD_INSTALL_PAIRWISE_KEY
// can all fire for the same station within a second).

#define KEY_QUEUE_LEN 4
static QueueHandle_t s_key_queue;
static SemaphoreHandle_t s_key_mutex;
static uint8_t s_key_pending[KEY_QUEUE_LEN][6];
static int s_key_pending_used[KEY_QUEUE_LEN];

static void key_worker_task(void *arg)
{
    (void)arg;
    uint8_t mac[6];
    for (;;) {
        if (xQueueReceive(s_key_queue, mac, portMAX_DELAY) != pdTRUE) {
            continue;
        }
        int64_t t0 = esp_timer_get_time();
        usb_link_log("pairwise async start mac=%02x:%02x:%02x:%02x:%02x:%02x t_ms=%lld",
                     mac[0], mac[1], mac[2], mac[3], mac[4], mac[5],
                     (long long)(t0 / 1000));
        esp_err_t kerr = static_key_install_pairwise(mac);
        // Authorize immediately after pairwise key install.
        // Delay experiments (250 ms fw0.2.2, 3000 ms fw0.2.3)
        // did not produce an LDN AuthRequest; AP_STACONNECTED
        // simply shifted to authorize time and the Switch still
        // deauthed ~1 s after assoc-req. Timing replication is
        // rejected; 0.2.4 isolates the group-key re-install
        // variable instead, with authorize back to immediate.
        esp_err_t aerr = ESP_FAIL;
        if (kerr == ESP_OK) {
            usb_link_log("authorize immediate mac=%02x:%02x:%02x:%02x:%02x:%02x",
                         mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
            aerr = static_key_authorize_station(mac);
        }
        usb_link_log("pairwise async done mac=%02x:%02x:%02x:%02x:%02x:%02x "
                     "key_rc=%d authorize_rc=%d dur_ms=%lld",
                     mac[0], mac[1], mac[2], mac[3], mac[4], mac[5],
                     (int)kerr, (int)aerr,
                     (long long)((esp_timer_get_time() - t0) / 1000));
        xSemaphoreTake(s_key_mutex, portMAX_DELAY);
        for (int i = 0; i < KEY_QUEUE_LEN; i++) {
            if (s_key_pending_used[i] &&
                memcmp(s_key_pending[i], mac, 6) == 0) {
                s_key_pending_used[i] = 0;
            }
        }
        xSemaphoreGive(s_key_mutex);
    }
}

esp_err_t static_key_install_pairwise_async(const uint8_t mac[6])
{
    if (!s_have_key) {
        return ESP_ERR_INVALID_STATE;
    }
    if (s_key_queue == NULL) {
        s_key_mutex = xSemaphoreCreateMutex();
        s_key_queue = xQueueCreate(KEY_QUEUE_LEN, 6);
        if (s_key_mutex == NULL || s_key_queue == NULL ||
            xTaskCreatePinnedToCore(key_worker_task, "key_inst", 4096,
                                    NULL, 6, NULL, tskNO_AFFINITY) != pdPASS) {
            return ESP_ERR_NO_MEM;
        }
    }
    xSemaphoreTake(s_key_mutex, portMAX_DELAY);
    for (int i = 0; i < KEY_QUEUE_LEN; i++) {
        if (s_key_pending_used[i] &&
            memcmp(s_key_pending[i], mac, 6) == 0) {
            xSemaphoreGive(s_key_mutex);
            usb_link_log("pairwise async coalesced (already pending)");
            return ESP_OK;
        }
    }
    int slot = -1;
    for (int i = 0; i < KEY_QUEUE_LEN; i++) {
        if (!s_key_pending_used[i]) { slot = i; break; }
    }
    if (slot < 0) {
        xSemaphoreGive(s_key_mutex);
        return ESP_ERR_NO_MEM;
    }
    memcpy(s_key_pending[slot], mac, 6);
    s_key_pending_used[slot] = 1;
    xSemaphoreGive(s_key_mutex);
    if (xQueueSend(s_key_queue, mac, 0) != pdTRUE) {
        xSemaphoreTake(s_key_mutex, portMAX_DELAY);
        s_key_pending_used[slot] = 0;
        xSemaphoreGive(s_key_mutex);
        return ESP_ERR_NO_MEM;
    }
    return ESP_OK;
}

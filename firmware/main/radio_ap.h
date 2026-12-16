// Copied from kazuma's NX2 firmware (nx2-windows-esp32/firmware/main/)
// for the bedROP LDN host prototype, 2026-12-14. Modifications, if
// any, are noted inline.
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

// SoftAP + LDN advertisement transmission.
//
// The AP mirrors the Linux PC_SERVER setup: SSID is the hex string of
// a random 16-byte value, hidden in beacons, WPA2/CCMP RSN so the
// Switch 2 sees the expected security profile. The advertisement
// action frame is built entirely by the host (encryption included);
// this module only repeats it at the requested interval.

typedef struct {
    uint8_t channel;      // 1, 6 or 11
    char ssid[33];        // hex string, NUL-terminated
    uint8_t ssid_len;     // normally 32
    uint8_t host_ip[4];   // 169.254.<net_id>.1
} radio_ap_config_t;

esp_err_t radio_ap_init(void);
esp_err_t radio_ap_start(const radio_ap_config_t *cfg);
esp_err_t radio_ap_stop(void);
int radio_ap_running(void);

// Offline persistence AP (2026-12-17): a plain visible WPA2 AP with
// DHCP and no NAT / no upstream, so the console can reach the
// payload runner port without touching the internet. All LDN
// hacks (hidden SSID, static key, EAPOL suppression, manual
// assoc, advertisement) are disabled in this mode. Mutually
// exclusive with radio_ap_start(); starting one while the other
// runs returns ESP_ERR_INVALID_STATE.
typedef struct {
    uint8_t channel;      // 1, 6 or 11
    char ssid[33];        // visible SSID, NUL-terminated
    uint8_t ssid_len;
    char password[65];    // WPA2 passphrase, NUL-terminated
    uint8_t password_len; // 8..63
    uint8_t ap_ip[4];     // e.g. 192.168.4.1 (/24, DHCP pool .2+)
} radio_offline_ap_config_t;

esp_err_t radio_offline_ap_start(const radio_offline_ap_config_t *cfg);
esp_err_t radio_offline_ap_stop(void);
int radio_offline_ap_running(void);
void radio_ap_get_mac(uint8_t mac[6]);
void radio_ap_get_host_ip(uint8_t ip[4]);

// lwIP netif behind the AP esp_netif (struct netif*), for ARP
// injection in tcp_relay. NULL before radio_ap_init.
void *radio_ap_get_lwip_netif(void);

// (Re)install the RX intercept that forwards Ethertype 0x88B7
// frames to the host as EVT_ETH_RX and passes everything else
// to esp_netif. Idempotent; called on AP start and SET_DATA_KEY.
esp_err_t radio_ap_install_rx_intercept(void);

// RX intercept counters: [0]=0x88B7 [1]=0x888E(EAPOL) [2]=ARP [3]=IPv4.
void radio_ap_rx_counts(uint32_t out[4]);

// Store a complete 802.11 advertisement frame and (re)start the
// periodic transmission task. interval_ms == 0 or len == 0 stops it.
// The frame is copied; the caller may reuse its buffer.
esp_err_t radio_ap_set_advertisement(const uint8_t *frame, size_t len,
                                     uint16_t interval_ms);
uint32_t radio_ap_advertisement_count(void);

// Single raw 802.11 frame transmission (action/management/non-QoS
// data only; encrypted frames must go through the Ethernet path).
esp_err_t radio_ap_raw_tx(const uint8_t *frame, size_t len);

// Transmit an Ethernet frame via the AP data path (driver encrypts
// with the installed static key). Used for 0x88B7 responses and
// ARP replies.
esp_err_t radio_ap_eth_tx(const uint8_t *frame, size_t len);

// Deauthenticate a station.
esp_err_t radio_ap_deauth(const uint8_t mac[6]);

// Manual association bypass (gate 2, 2026-12-06): hostap in the
// ESP-IDF blob sends no assoc-resp to the Switch 2 LDN assoc-req
// (RSN CCMP/CCMP/PSK caps 0x0000, no PMF; PMF capable=true did not
// help), so like the Linux ldn_nl80211.py hand-rolled mgmt path we
// answer assoc/reassoc-req ourselves. Called from the promiscuous
// RX callback: only enqueues (non-blocking); a dedicated task does
// key install + raw TX + host notification. subtype 0=assoc-req,
// 2=reassoc-req, 10=disassoc, 12=deauth. ssid/ssid_len are the raw
// SSID IE contents (assoc only); has_rates = Supported Rates IE
// present. Returns ESP_ERR_INVALID_STATE if queue not ready/full.
esp_err_t radio_ap_queue_mgmt_event(uint8_t subtype, const uint8_t mac[6],
                                    const uint8_t *ssid, uint8_t ssid_len,
                                    int has_rates, uint16_t reason);

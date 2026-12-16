// Copied from kazuma's NX2 firmware (nx2-windows-esp32/firmware/main/)
// for the bedROP LDN host prototype, 2026-12-14. Modifications, if
// any, are noted inline.
#pragma once

#include <stdint.h>

#include "esp_err.h"

// Static CCMP key installation for the LDN data plane.
//
// LDN has no 4-way handshake: both ends derive the same data key
// from the advertisement server_random and the LCS passphrase (host
// side). The ESP32 only receives the derived 16-byte session key.
//
// There is no public ESP-IDF API for this. The implementation uses
// ESP-IDF's own internal driver entry point declared in
// components/wpa_supplicant/esp_supplicant/src/esp_wifi_driver.h
// (esp_wifi_set_ap_key_internal) plus, if needed, the internal WPA
// callback registration to suppress the authenticator and mark the
// station authorized. This is implemented from ESP-IDF sources
// (Apache-2.0); no third-party LDN firmware code is used.
// ESP-IDF version must be pinned (see firmware/CMakeLists.txt).
//
// Gate 1 (advertisement display only) does not need this module.

#define STATIC_KEY_LEN 16

// Store the session data key (RAM only) and install it as the AP
// group key (key idx 1, matching the Linux implementation).
esp_err_t static_key_set_data_key(const uint8_t key[STATIC_KEY_LEN]);

// Install the pairwise key (key idx 0) for an associated station,
// re-install the group key, and attempt station authorization.
esp_err_t static_key_install_pairwise(const uint8_t mac[6]);

// Queue pairwise install + group re-install + authorize on a
// dedicated worker, coalescing duplicates for the same MAC.
// Returns immediately; result via EVT_LOG. Use this from the USB
// RX task and Wi-Fi event handler: the internal key call blocks
// for seconds on v6.1 hardware (2026-12-06 20:23 JST run: host
// pairwise command timed out twice and hostap assoc completion
// was delayed ~10 s), so it must never run inline there.
esp_err_t static_key_install_pairwise_async(const uint8_t mac[6]);

// Whether a session data key has been set (gate 2 enabled).
int static_key_have_key(void);

// Mark a station authorized for data traffic without EAPOL, via
// the internal esp_wifi_wpa_ptk_init_done_internal entry point.
// Semantics unverified on hardware; see docs/gate2-internal-apis.md.
esp_err_t static_key_authorize_station(const uint8_t mac[6]);

// Wipe key material. Called on AP_STOP and on host disconnect.
void static_key_clear(void);

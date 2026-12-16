// Copied from kazuma's NX2 firmware (nx2-windows-esp32/firmware/main/)
// for the bedROP LDN host prototype, 2026-12-14. Modifications, if
// any, are noted inline.
#pragma once

#include <stdint.h>

#include "esp_err.h"

// Narrow promiscuous capture for frames the AP data path may drop:
//  - Switch 2 ARP broadcasts sent with ToDS=0/FromDS=0.
//  - LDN auth frames (Ethertype 0x88B7, ToDS=1, encrypted with the
//    static data key) if the driver blob drops data frames from a
//    station it does not yet consider authorized (no EAPOL in LDN).
// Captured frames are forwarded to the host (EVENT_RAW_RX) which
// decrypts, deduplicates against the EVT_ETH_RX path, and decides.
// Bulk unicast data is never forwarded: only frames addressed to
// the AP MAC and below the length cap pass.
//
// Filter flags for CMD_SET_PROMISCUOUS:
#define PROMISC_F_TODS0_DATA 0x01  // small ToDS=0/FromDS=0 broadcast data
#define PROMISC_F_MGMT 0x02        // management frames (diagnostics)
#define PROMISC_F_TODS1_DATA 0x04  // ToDS=1 data to AP MAC (0x88B7 fallback)

esp_err_t promisc_init(void);
esp_err_t promisc_set(int enable, uint8_t filter_flags);

// AP MAC used by the ToDS=1 filter; set from radio_ap_init.
void promisc_set_ap_mac(const uint8_t mac[6]);

// Number of frames forwarded to the host so far (diagnostics).
uint32_t promisc_forwarded_count(void);

#pragma once

#include <stdint.h>

// Minecraft (Switch 1 edition) LDN constants for the bedROP host.
// Interoperability values documented by bedROPldn (Belopode,
// GPL-3.0): https://github.com/Belopode/bedROPldn
//
// The firmware itself stays a radio frontend like NX2: the host
// builds the advertisement action frame (including the 240-byte
// advertiseData) and derives session keys; these constants are
// recorded here so firmware and host agree on the session shape.

#define MC_LOCAL_COMMUNICATION_ID 0x0100D71004694000ULL
#define MC_SCENE_ID 1
#define MC_APP_VERSION 0
#define MC_MAX_PARTICIPANTS 8
// Switch 2 ("Ounce") host network parameters.
#define MC_LDN_PROTOCOL_SWITCH2 3
#define MC_LDN_VERSION_SWITCH2 4
// Fixed LDN passphrase Minecraft uses for local wireless worlds.
static const uint8_t MC_LDN_PASSPHRASE[16] = {
    0x2d, 0x20, 0x88, 0xa5, 0x24, 0x9c, 0xd6, 0xe4,
    0xd8, 0x50, 0x92, 0xed, 0x52, 0x5a, 0x99, 0x4c,
};
#define MC_ADVERTISE_DATA_SIZE 0xF0
#define MC_UDP_PORT 19132

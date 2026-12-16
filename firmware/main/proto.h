// Copied from kazuma's NX2 firmware (nx2-windows-esp32/firmware/main/)
// for the bedROP LDN host prototype, 2026-12-14. Modifications, if
// any, are noted inline.
#pragma once

#include <stddef.h>
#include <stdint.h>

// USB CDC control protocol framing (see docs/architecture.md).
// Wire format: COBS( [type:u8][seq:u8][payload...][crc32:u32 LE] ) + 0x00
// CRC32 (IEEE) covers type..payload.

#define PROTO_MAX_PAYLOAD 16384
#define PROTO_HEADER_LEN 2
#define PROTO_CRC_LEN 4
#define PROTO_MAX_FRAME (PROTO_HEADER_LEN + PROTO_MAX_PAYLOAD + PROTO_CRC_LEN)
// COBS overhead is at most 1 byte per 254 bytes, plus the delimiter.
#define PROTO_MAX_WIRE (PROTO_MAX_FRAME + PROTO_MAX_FRAME / 254 + 2)

// Host -> ESP32 commands
enum {
    CMD_HELLO = 0x01,
    CMD_AP_START = 0x02,
    CMD_AP_STOP = 0x03,
    CMD_SET_ADVERTISEMENT = 0x04,
    CMD_RAW_TX = 0x05,
    CMD_SET_DATA_KEY = 0x06,
    CMD_INSTALL_PAIRWISE_KEY = 0x07,
    CMD_ETH_TX = 0x08,
    CMD_SET_PEER = 0x09,
    CMD_LISTEN = 0x0A,
    CMD_STREAM_DATA = 0x0B,
    CMD_STREAM_CLOSE = 0x0C,
    CMD_STREAM_CREDIT = 0x0D,
    CMD_SET_PROMISCUOUS = 0x0E,
    CMD_DEAUTH = 0x0F,
    CMD_GET_STATS = 0x10,
    // bedROP LDN host additions (2026-12-14): UDP relay.
    CMD_UDP_BIND = 0x11,  // payload: port:u16 LE
    CMD_UDP_DATA = 0x12,  // payload: dst_ip[4], dst_port:u16 LE, data[]
    CMD_UDP_STOP = 0x13,  // payload: none
    // Offline persistence send (2026-12-17): isolated AP + TCP relay.
    // Mutually exclusive with the LDN AP above.
    CMD_OFFLINE_AP_START = 0x14,  // payload: channel:u8, ssid_len:u8,
                                  // ssid[], pass_len:u8, password[],
                                  // ap_ip[4]
    CMD_OFFLINE_AP_STOP = 0x15,   // payload: none
    CMD_TCP_CONNECT = 0x16,       // payload: dst_ip[4], dst_port:u16 LE
    CMD_TCP_DATA = 0x17,          // payload: data[] (no ACK)
    CMD_TCP_SHUTDOWN_WR = 0x18,   // payload: none
    CMD_TCP_CLOSE = 0x19,         // payload: none
};

// ESP32 -> host responses / events
enum {
    EVT_ACK = 0x81,
    EVT_STA_CONNECTED = 0x82,
    EVT_STA_DISCONNECTED = 0x83,
    EVT_ETH_RX = 0x84,
    EVT_RAW_RX = 0x85,
    EVT_TCP_ACCEPT = 0x86,
    EVT_STREAM_DATA = 0x87,
    EVT_TCP_CLOSED = 0x88,
    EVT_STREAM_CREDIT = 0x89,
    EVT_LOG = 0x8A,
    // bedROP LDN host additions (2026-12-14): UDP relay.
    EVT_UDP_DATA = 0x8B,  // payload: src_ip[4], src_port:u16 LE, data[]
    // Offline persistence send additions (2026-12-17).
    EVT_TCP_DATA = 0x8C,    // payload: data[]
    EVT_TCP_RELAY_CLOSED = 0x8D,  // payload: status:i32 LE (0 = clean EOF)
    EVT_STA_IP = 0x8E,      // payload: mac[6], ip[4] (DHCP lease)
};

uint32_t proto_crc32(const uint8_t *data, size_t len);

// Encode one message into out (must hold PROTO_MAX_WIRE bytes).
// Returns wire length including the 0x00 delimiter, or 0 on error.
size_t proto_encode(uint8_t type, uint8_t seq, const uint8_t *payload,
                    size_t payload_len, uint8_t *out, size_t out_cap);

// Decode one COBS block (without the trailing 0x00) in place.
// On success returns payload length and sets *type/*seq/*payload.
// Returns -1 on framing/CRC error.
int proto_decode(uint8_t *wire, size_t wire_len, uint8_t *type, uint8_t *seq,
                 const uint8_t **payload);

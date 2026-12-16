// Copied from kazuma's NX2 firmware (nx2-windows-esp32/firmware/main/)
// for the bedROP LDN host prototype, 2026-12-14. Modifications, if
// any, are noted inline.
#include "proto.h"

#include <string.h>

uint32_t proto_crc32(const uint8_t *data, size_t len)
{
    // Table-driven: the bitwise version ran 8 iterations/byte on
    // every 16 KiB stream frame in the USB RX task.
    static uint32_t table[256];
    static int table_ready;
    if (!table_ready) {
        for (uint32_t i = 0; i < 256; i++) {
            uint32_t c = i;
            for (int bit = 0; bit < 8; bit++) {
                c = (c >> 1) ^ (0xEDB88320u &
                                (uint32_t)-(int32_t)(c & 1u));
            }
            table[i] = c;
        }
        table_ready = 1;
    }
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) {
        crc = table[(crc ^ data[i]) & 0xFF] ^ (crc >> 8);
    }
    return crc ^ 0xFFFFFFFFu;
}

static size_t cobs_encode(const uint8_t *in, size_t len, uint8_t *out)
{
    size_t read = 0, write = 1, code_at = 0;
    uint8_t code = 1;
    while (read < len) {
        if (in[read] == 0) {
            out[code_at] = code;
            code_at = write++;
            code = 1;
            read++;
        } else {
            out[write++] = in[read++];
            if (++code == 0xFF) {
                out[code_at] = code;
                code_at = write++;
                code = 1;
            }
        }
    }
    out[code_at] = code;
    return write;
}

static int cobs_decode(uint8_t *buf, size_t len)
{
    size_t read = 0, write = 0;
    while (read < len) {
        uint8_t code = buf[read++];
        if (code == 0 || read + code - 1 > len) {
            return -1;
        }
        for (uint8_t i = 1; i < code; i++) {
            buf[write++] = buf[read++];
        }
        if (code < 0xFF && read < len) {
            buf[write++] = 0;
        }
    }
    return (int)write;
}

size_t proto_encode(uint8_t type, uint8_t seq, const uint8_t *payload,
                    size_t payload_len, uint8_t *out, size_t out_cap)
{
    if (payload_len > PROTO_MAX_PAYLOAD || out_cap < PROTO_MAX_WIRE) {
        return 0;
    }
    // Build the plain frame in a static scratch buffer, then
    // COBS-encode it into out. Callers must serialize proto_encode
    // (the USB link task is the only sender).
    static uint8_t plain[PROTO_MAX_FRAME];
    size_t plain_len = PROTO_HEADER_LEN + payload_len + PROTO_CRC_LEN;
    plain[0] = type;
    plain[1] = seq;
    if (payload_len > 0) {
        memcpy(plain + PROTO_HEADER_LEN, payload, payload_len);
    }
    uint32_t crc = proto_crc32(plain, PROTO_HEADER_LEN + payload_len);
    memcpy(plain + PROTO_HEADER_LEN + payload_len, &crc, PROTO_CRC_LEN);

    size_t wire_len = cobs_encode(plain, plain_len, out);
    out[wire_len++] = 0x00;
    return wire_len;
}

int proto_decode(uint8_t *wire, size_t wire_len, uint8_t *type, uint8_t *seq,
                 const uint8_t **payload)
{
    int plain_len = cobs_decode(wire, wire_len);
    if (plain_len < (int)(PROTO_HEADER_LEN + PROTO_CRC_LEN)) {
        return -1;
    }
    size_t body_len = (size_t)plain_len - PROTO_CRC_LEN;
    uint32_t want_crc;
    memcpy(&want_crc, wire + body_len, PROTO_CRC_LEN);
    if (proto_crc32(wire, body_len) != want_crc) {
        return -1;
    }
    *type = wire[0];
    *seq = wire[1];
    *payload = wire + PROTO_HEADER_LEN;
    return (int)(body_len - PROTO_HEADER_LEN);
}

// Copied from kazuma's NX2 firmware (nx2-windows-esp32/firmware/main/)
// for the bedROP LDN host prototype, 2026-12-14. Modifications, if
// any, are noted inline.
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

// USB Serial/JTAG CDC link to the Windows host.
// Owns framing (proto.c), a RX task that dispatches commands, and a
// mutex-serialized TX path for ACKs/events/stream data.

typedef void (*usb_cmd_handler_t)(uint8_t type, uint8_t seq,
                                  const uint8_t *payload, size_t len);

esp_err_t usb_link_init(usb_cmd_handler_t handler);

// Send one framed message. Thread-safe; blocks only on the TX mutex
// and the USB driver write.
esp_err_t usb_link_send(uint8_t type, uint8_t seq, const uint8_t *payload,
                        size_t len);

// Convenience: ACK for a command. status is an esp_err_t-like code;
// extra may be NULL.
esp_err_t usb_link_ack(uint8_t cmd_type, uint8_t seq, int32_t status,
                       const uint8_t *extra, size_t extra_len);

// Send a LOG event (best effort, truncated). Never log key material.
void usb_link_log(const char *fmt, ...);

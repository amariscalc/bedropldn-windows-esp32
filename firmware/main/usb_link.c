// Copied from kazuma's NX2 firmware (nx2-windows-esp32/firmware/main/)
// for the bedROP LDN host prototype, 2026-12-14. Modifications, if
// any, are noted inline.
#include "usb_link.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "driver/usb_serial_jtag.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "proto.h"

// NOTE: console logging must not write raw text onto this link; the
// host expects framed messages only. Route ESP_LOG output through
// usb_link_log() (EVT_LOG) or keep it on the UART console during
// development. See firmware/README.md.

static usb_cmd_handler_t s_handler;
static SemaphoreHandle_t s_tx_mutex;

esp_err_t usb_link_send(uint8_t type, uint8_t seq, const uint8_t *payload,
                        size_t len)
{
    static uint8_t wire[PROTO_MAX_WIRE];
    xSemaphoreTake(s_tx_mutex, portMAX_DELAY);
    size_t wire_len = proto_encode(type, seq, payload, len, wire, sizeof(wire));
    esp_err_t err = ESP_OK;
    if (wire_len == 0) {
        err = ESP_ERR_INVALID_SIZE;
    } else {
        size_t sent = 0;
        while (sent < wire_len) {
            int n = usb_serial_jtag_write_bytes(wire + sent, wire_len - sent,
                                                pdMS_TO_TICKS(1000));
            if (n <= 0) {
                err = ESP_ERR_TIMEOUT;
                break;
            }
            sent += (size_t)n;
        }
    }
    xSemaphoreGive(s_tx_mutex);
    return err;
}

esp_err_t usb_link_ack(uint8_t cmd_type, uint8_t seq, int32_t status,
                       const uint8_t *extra, size_t extra_len)
{
    uint8_t buf[5 + 64];
    if (extra_len > sizeof(buf) - 5) {
        extra_len = sizeof(buf) - 5;
    }
    buf[0] = cmd_type;
    memcpy(buf + 1, &status, 4);
    if (extra_len > 0) {
        memcpy(buf + 5, extra, extra_len);
    }
    return usb_link_send(EVT_ACK, seq, buf, 5 + extra_len);
}

void usb_link_log(const char *fmt, ...)
{
    char buf[256];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (n > 0) {
        usb_link_send(EVT_LOG, 0, (const uint8_t *)buf,
                      (size_t)(n < (int)sizeof(buf) ? n : (int)sizeof(buf) - 1));
    }
}

static void usb_rx_task(void *arg)
{
    (void)arg;
    static uint8_t accum[PROTO_MAX_WIRE];
    size_t accum_len = 0;
    uint8_t chunk[4096];
    for (;;) {
        int n = usb_serial_jtag_read_bytes(chunk, sizeof(chunk),
                                           pdMS_TO_TICKS(100));
        if (n <= 0) {
            continue;
        }
        for (int i = 0; i < n; i++) {
            uint8_t b = chunk[i];
            if (b == 0x00) {
                if (accum_len > 0) {
                    uint8_t type, seq;
                    const uint8_t *payload;
                    int payload_len = proto_decode(accum, accum_len, &type,
                                                   &seq, &payload);
                    if (payload_len >= 0 && s_handler != NULL) {
                        s_handler(type, seq, payload, (size_t)payload_len);
                    }
                    accum_len = 0;
                }
            } else if (accum_len < sizeof(accum)) {
                accum[accum_len++] = b;
            } else {
                // Oversized frame: drop until next delimiter.
                accum_len = 0;
            }
        }
    }
}

esp_err_t usb_link_init(usb_cmd_handler_t handler)
{
    s_handler = handler;
    s_tx_mutex = xSemaphoreCreateMutex();
    if (s_tx_mutex == NULL) {
        return ESP_ERR_NO_MEM;
    }
    usb_serial_jtag_driver_config_t cfg = {
        .rx_buffer_size = 65536,
        .tx_buffer_size = 65536,
    };
    esp_err_t err = usb_serial_jtag_driver_install(&cfg);
    if (err != ESP_OK) {
        return err;
    }
    BaseType_t ok = xTaskCreatePinnedToCore(usb_rx_task, "usb_rx", 8192,
                                            NULL, 10, NULL, 0);
    return ok == pdPASS ? ESP_OK : ESP_ERR_NO_MEM;
}

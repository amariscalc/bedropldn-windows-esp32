// ESP32-S2 port: link to the Windows host via TinyUSB CDC-ACM.
// Originally used the ESP32-S3 USB Serial/JTAG driver; the S2 has
// USB OTG but no Serial/JTAG peripheral, so the transport changes
// to TinyUSB CDC (the host still sees a regular COM port).
// Framing (COBS + 0x00 delimiter, see proto.c) is unchanged.
#include "usb_link.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "esp_attr.h"
#include "tinyusb.h"
#include "tusb_cdc_acm.h"
#include "proto.h"

#define CDC_ITF TINYUSB_CDC_ACM_0

static usb_cmd_handler_t s_handler;
static SemaphoreHandle_t s_tx_mutex;

esp_err_t usb_link_send(uint8_t type, uint8_t seq, const uint8_t *payload,
                        size_t len)
{
    EXT_RAM_BSS_ATTR static uint8_t wire[PROTO_MAX_WIRE];
    xSemaphoreTake(s_tx_mutex, portMAX_DELAY);
    size_t wire_len = proto_encode(type, seq, payload, len, wire, sizeof(wire));
    esp_err_t err = ESP_OK;
    if (wire_len == 0) {
        err = ESP_ERR_INVALID_SIZE;
    } else {
        size_t sent = 0;
        int stuck = 0;
        while (sent < wire_len) {
            size_t q = tinyusb_cdcacm_write_queue(CDC_ITF, wire + sent,
                                                  wire_len - sent);
            if (q == 0) {
                tinyusb_cdcacm_write_flush(CDC_ITF, pdMS_TO_TICKS(100));
                if (++stuck > 100) {
                    err = ESP_ERR_TIMEOUT;
                    break;
                }
                continue;
            }
            sent += q;
            stuck = 0;
        }
        if (err == ESP_OK) {
            tinyusb_cdcacm_write_flush(CDC_ITF, pdMS_TO_TICKS(100));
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
    EXT_RAM_BSS_ATTR static uint8_t accum[PROTO_MAX_WIRE];
    size_t accum_len = 0;
    uint8_t chunk[4096];
    for (;;) {
        size_t rx_size = 0;
        esp_err_t r = tinyusb_cdcacm_read(CDC_ITF, chunk, sizeof(chunk),
                                          &rx_size);
        if (r != ESP_OK || rx_size == 0) {
            vTaskDelay(pdMS_TO_TICKS(10));
            continue;
        }
        for (size_t i = 0; i < rx_size; i++) {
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

    tinyusb_config_t tusb_cfg = {0};
    esp_err_t err = tinyusb_driver_install(&tusb_cfg);
    if (err != ESP_OK) {
        return err;
    }

    tinyusb_config_cdcacm_t acm_cfg = {0};
    acm_cfg.usb_dev = TINYUSB_USBDEV_0;
    acm_cfg.cdc_port = TINYUSB_CDC_ACM_0;
    err = tusb_cdc_acm_init(&acm_cfg);
    if (err != ESP_OK) {
        return err;
    }

    BaseType_t ok = xTaskCreatePinnedToCore(usb_rx_task, "usb_rx", 8192,
                                            NULL, 10, NULL, tskNO_AFFINITY);
    return ok == pdPASS ? ESP_OK : ESP_ERR_NO_MEM;
}

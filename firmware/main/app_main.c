// Copied from kazuma's NX2 firmware (nx2-windows-esp32/firmware/main/)
// for the bedROP LDN host prototype, 2026-12-14. Modifications, if
// any, are noted inline.
#include <string.h>

#include "esp_chip_info.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "nvs_flash.h"
#include "promisc.h"
#include "proto.h"
#include "radio_ap.h"
#include "static_key.h"
#include "mc_ldn.h"
#include "tcp_relay.h"
#include "udp_relay.h"
#include "usb_link.h"

#define FW_VERSION "0.2.0-bedrop"

static const char *TAG = "app_main";

static void handle_hello(uint8_t seq, const uint8_t *payload, size_t len)
{
    (void)payload;
    (void)len;
    // Reset reason + uptime on every HELLO: a mid-session reboot
    // (fw 0.4.0, 2026-12-07) is otherwise invisible to the host
    // except as t_ms going backwards. 1=poweron 3=sw 4=panic
    // 5=int_wdt 6=task_wdt 7=wdt 8=deepsleep 9=brownout.
    usb_link_log("boot fw=%s reset_reason=%d uptime_ms=%lld",
                 FW_VERSION, (int)esp_reset_reason(),
                 (long long)(esp_timer_get_time() / 1000));
    // ACK extra: fw_version string, AP MAC[6], chip model:u8
    uint8_t extra[64];
    size_t ver_len = strlen(FW_VERSION);
    memcpy(extra, FW_VERSION, ver_len);
    radio_ap_get_mac(extra + ver_len);
    esp_chip_info_t chip;
    esp_chip_info(&chip);
    extra[ver_len + 6] = (uint8_t)chip.model;
    usb_link_ack(CMD_HELLO, seq, ESP_OK, extra, ver_len + 7);
}

static void handle_ap_start(uint8_t seq, const uint8_t *payload, size_t len)
{
    // payload: channel:u8, ssid_len:u8, ssid[ssid_len], host_ip[4]
    if (len < 2) {
        usb_link_ack(CMD_AP_START, seq, ESP_ERR_INVALID_ARG, NULL, 0);
        return;
    }
    radio_ap_config_t cfg = {0};
    cfg.channel = payload[0];
    cfg.ssid_len = payload[1];
    if (cfg.ssid_len > 32 || len < (size_t)(2 + cfg.ssid_len + 4)) {
        usb_link_ack(CMD_AP_START, seq, ESP_ERR_INVALID_ARG, NULL, 0);
        return;
    }
    memcpy(cfg.ssid, payload + 2, cfg.ssid_len);
    cfg.ssid[cfg.ssid_len] = '\0';
    memcpy(cfg.host_ip, payload + 2 + cfg.ssid_len, 4);
    esp_err_t err = radio_ap_start(&cfg);
    usb_link_ack(CMD_AP_START, seq, err, NULL, 0);
}

static void cmd_handler(uint8_t type, uint8_t seq, const uint8_t *payload,
                        size_t len)
{
    esp_err_t err;
    switch (type) {
    case CMD_HELLO:
        handle_hello(seq, payload, len);
        break;
    case CMD_AP_START:
        handle_ap_start(seq, payload, len);
        break;
    case CMD_AP_STOP:
        tcp_relay_close();
        udp_relay_stop();
        err = radio_ap_stop();
        static_key_clear();
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    case CMD_SET_ADVERTISEMENT:
        // payload: interval_ms:u16 LE, frame[]
        if (len < 2) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_ARG, NULL, 0);
            break;
        }
        err = radio_ap_set_advertisement(
            payload + 2, len - 2,
            (uint16_t)(payload[0] | (payload[1] << 8)));
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    case CMD_RAW_TX:
        err = radio_ap_raw_tx(payload, len);
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    case CMD_SET_DATA_KEY:
        if (len != STATIC_KEY_LEN) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_ARG, NULL, 0);
            break;
        }
        err = static_key_set_data_key(payload);
        ESP_LOGI(TAG, "set_data_key: %s", esp_err_to_name(err));
        if (err == ESP_OK) {
            // esp_netif (re)registers its RX callback on AP start;
            // SET_DATA_KEY happens after AP start in the gate-2
            // flow, so re-registering here makes our intercept
            // the final one regardless of event-handler order.
            esp_err_t rerr = radio_ap_install_rx_intercept();
            ESP_LOGI(TAG, "rx intercept re-register: %s",
                     esp_err_to_name(rerr));
        }
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    case CMD_INSTALL_PAIRWISE_KEY:
        if (len != 6) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_ARG, NULL, 0);
            break;
        }
        // ACK first, then queue: nothing on this USB RX path may
        // wait on the key worker or Wi-Fi task. (Host no longer
        // sends this command in join mode -- firmware installs
        // pairwise on AP_STACONNECTED -- kept for compatibility.)
        {
            uint8_t extra[1] = {1};
            usb_link_ack(type, seq, ESP_OK, extra, sizeof(extra));
        }
        (void)static_key_install_pairwise_async(payload);
        break;
    case CMD_ETH_TX: {
        int64_t t0 = esp_timer_get_time();
        err = radio_ap_eth_tx(payload, len);
        if (len >= 14) {
            uint16_t ethertype =
                (uint16_t)((payload[12] << 8) | payload[13]);
            if (ethertype == 0x88B7) {
                usb_link_log("eth_tx dst=%02x:%02x:%02x:%02x:%02x:%02x "
                             "ethertype=0x%04x len=%d rc=%d (%s) "
                             "t_ms=%lld dur_ms=%lld",
                             payload[0], payload[1], payload[2],
                             payload[3], payload[4], payload[5],
                             ethertype, (int)len, (int)err,
                             esp_err_to_name(err),
                             (long long)(t0 / 1000),
                             (long long)((esp_timer_get_time() - t0) / 1000));
            }
        }
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    }
    case CMD_SET_PEER:
        if (len != 10) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_ARG, NULL, 0);
            break;
        }
        err = udp_relay_set_peer(payload, payload + 4);
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    case CMD_UDP_BIND:
        if (len != 2) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_ARG, NULL, 0);
            break;
        }
        err = udp_relay_bind((uint16_t)(payload[0] | (payload[1] << 8)));
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    case CMD_UDP_DATA:
        // payload: dst_ip[4], dst_port:u16 LE, data[]; no ACK
        // (datagram semantics: loss is visible to RakNet itself).
        if (len >= 6) {
            uint16_t dst_port =
                (uint16_t)(payload[4] | (payload[5] << 8));
            udp_relay_send(payload, dst_port, payload + 6, len - 6);
        }
        break;
    case CMD_UDP_STOP:
        udp_relay_stop();
        usb_link_ack(type, seq, ESP_OK, NULL, 0);
        break;
    case CMD_SET_PROMISCUOUS:
        if (len != 2) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_ARG, NULL, 0);
            break;
        }
        err = promisc_set(payload[0], payload[1]);
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    case CMD_DEAUTH:
        if (len != 6) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_ARG, NULL, 0);
            break;
        }
        err = radio_ap_deauth(payload);
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    case CMD_GET_STATS: {
        // extra: adv_count, free_heap, ap_running (gate 1 layout),
        // then rx counts [88b7, 888e, arp, ipv4] and promiscuous
        // forwarded count (gate 2 diagnostics). Hosts reading only
        // the first 12 bytes stay compatible.
        uint8_t extra[12 + 16 + 4];
        uint32_t adv_count = radio_ap_advertisement_count();
        uint32_t free_heap = esp_get_free_heap_size();
        uint32_t running = radio_ap_running() ? 1 : 0;
        memcpy(extra, &adv_count, 4);
        memcpy(extra + 4, &free_heap, 4);
        memcpy(extra + 8, &running, 4);
        uint32_t rx_counts[4];
        radio_ap_rx_counts(rx_counts);
        memcpy(extra + 12, rx_counts, sizeof(rx_counts));
        uint32_t promisc_count = promisc_forwarded_count();
        memcpy(extra + 28, &promisc_count, 4);
        usb_link_ack(type, seq, ESP_OK, extra, sizeof(extra));
        break;
    }
    case CMD_OFFLINE_AP_START: {
        // payload: channel:u8, ssid_len:u8, ssid[], pass_len:u8,
        // password[], ap_ip[4]. Exclusive with the LDN AP: stop
        // any running mode first so the radio state is clean.
        if (len < 2) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_ARG, NULL, 0);
            break;
        }
        radio_offline_ap_config_t cfg = {0};
        cfg.channel = payload[0];
        cfg.ssid_len = payload[1];
        size_t off = 2 + (size_t)cfg.ssid_len;
        if (cfg.ssid_len > 32 || len < off + 1) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_ARG, NULL, 0);
            break;
        }
        memcpy(cfg.ssid, payload + 2, cfg.ssid_len);
        cfg.ssid[cfg.ssid_len] = '\0';
        cfg.password_len = payload[off];
        off += 1;
        if (cfg.password_len > 63 ||
            len < off + (size_t)cfg.password_len + 4) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_ARG, NULL, 0);
            break;
        }
        memcpy(cfg.password, payload + off, cfg.password_len);
        cfg.password[cfg.password_len] = '\0';
        memcpy(cfg.ap_ip, payload + off + cfg.password_len, 4);
        tcp_relay_close();
        udp_relay_stop();
        radio_ap_stop();
        static_key_clear();
        promisc_set(0, 0);
        err = radio_offline_ap_start(&cfg);
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    }
    case CMD_OFFLINE_AP_STOP:
        tcp_relay_close();
        err = radio_offline_ap_stop();
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    case CMD_TCP_CONNECT:
        // payload: dst_ip[4], dst_port:u16 LE. ACK after the
        // connect attempt (bounded ~10 s in tcp_relay).
        if (len != 6) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_ARG, NULL, 0);
            break;
        }
        if (!radio_offline_ap_running()) {
            usb_link_ack(type, seq, ESP_ERR_INVALID_STATE, NULL, 0);
            break;
        }
        err = tcp_relay_connect(
            payload, (uint16_t)(payload[4] | (payload[5] << 8)));
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    case CMD_TCP_DATA:
        // payload: data[]; no ACK (stream semantics, like
        // CMD_UDP_DATA). Send errors surface as EVT_TCP_RELAY_CLOSED /
        // a failed shutdown on the host side.
        if (len > 0 && tcp_relay_send(payload, len) != ESP_OK) {
            usb_link_log("tcp relay send failed len=%d", (int)len);
        }
        break;
    case CMD_TCP_SHUTDOWN_WR:
        err = tcp_relay_shutdown_wr();
        usb_link_ack(type, seq, err, NULL, 0);
        break;
    case CMD_TCP_CLOSE:
        tcp_relay_close();
        usb_link_ack(type, seq, ESP_OK, NULL, 0);
        break;
    default:
        usb_link_ack(type, seq, ESP_ERR_NOT_SUPPORTED, NULL, 0);
        break;
    }
}

// Gate 2 RX intercept lives in radio_ap.c (ap_rx_cb): 0x88B7 is
// forwarded to the host as EVT_ETH_RX, everything else goes to
// esp_netif_receive. Registered on AP start, on WIFI_EVENT_AP_START,
// and re-registered on SET_DATA_KEY. Whether frames from a
// not-yet-authorized station reach it is a gate-2 hardware
// question; promisc.c provides the capture fallback.

void app_main(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES ||
        err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);

    ESP_ERROR_CHECK(radio_ap_init());
    ESP_ERROR_CHECK(promisc_init());
    ESP_ERROR_CHECK(udp_relay_init());
    ESP_ERROR_CHECK(tcp_relay_init());
    ESP_ERROR_CHECK(usb_link_init(cmd_handler));
    ESP_LOGI(TAG, "bedrop esp32 radio %s ready (mc udp %d)",
             FW_VERSION, MC_UDP_PORT);
}

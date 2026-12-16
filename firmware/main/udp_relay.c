// UDP relay for the bedROP LDN host prototype (2026-12-14).
// Structure modeled on NX2's tcp_relay.c (kazuma's code); the
// synthetic-ARP peer registration is adapted from
// tcp_relay_set_peer there.

#include "udp_relay.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "lwip/err.h"
#include "lwip/ip4_addr.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/sockets.h"
#include "netif/etharp.h"
#include "proto.h"
#include "radio_ap.h"
#include "usb_link.h"

static const char *TAG = "udp_relay";

typedef struct {
    uint8_t dst_ip[4];
    uint16_t dst_port;
    uint16_t len;
    uint8_t data[UDP_RELAY_MAX_DATAGRAM];
} udp_tx_slot_t;

static int s_sock = -1;
static volatile int s_running;
static SemaphoreHandle_t s_lock;
static SemaphoreHandle_t s_tx_sem;
static udp_tx_slot_t *s_tx_queue; // PSRAM ring
static uint32_t s_tx_head;        // dequeue index
static uint32_t s_tx_tail;        // enqueue index
static uint32_t s_tx_count;
static uint32_t s_rx_datagrams;
static uint32_t s_tx_datagrams;
static uint32_t s_tx_dropped;

static uint8_t s_peer_ip[4];
static uint8_t s_peer_mac[6];
static int s_peer_valid;
static int64_t s_last_arp_ms;

static int64_t now_ms(void) { return esp_timer_get_time() / 1000; }

static void udp_rx_task(void *arg)
{
    (void)arg;
    // payload: src_ip[4] + src_port:u16 LE + data[]
    uint8_t *buf = malloc(6 + UDP_RELAY_MAX_DATAGRAM);
    if (buf == NULL) {
        vTaskDelete(NULL);
        return;
    }
    while (s_running) {
        struct sockaddr_in peer;
        socklen_t peer_len = sizeof(peer);
        int n = recvfrom(s_sock, buf + 6, UDP_RELAY_MAX_DATAGRAM, 0,
                         (struct sockaddr *)&peer, &peer_len);
        if (n < 0) {
            if (!s_running) {
                break;
            }
            // SO_RCVTIMEO expiry or transient error; also use the
            // wakeup to refresh the peer ARP entry (~60 s aging).
            if (s_peer_valid && now_ms() - s_last_arp_ms >= 60000) {
                udp_relay_set_peer(s_peer_ip, s_peer_mac);
            }
            continue;
        }
        memcpy(buf, &peer.sin_addr.s_addr, 4);
        uint16_t src_port = ntohs(peer.sin_port);
        buf[4] = (uint8_t)(src_port & 0xFF);
        buf[5] = (uint8_t)(src_port >> 8);
        s_rx_datagrams++;
        usb_link_send(EVT_UDP_DATA, 0, buf, 6 + (size_t)n);
    }
    free(buf);
    vTaskDelete(NULL);
}

static void udp_tx_task(void *arg)
{
    (void)arg;
    udp_tx_slot_t *slot = malloc(sizeof(udp_tx_slot_t));
    if (slot == NULL) {
        vTaskDelete(NULL);
        return;
    }
    while (s_running) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        if (s_tx_count == 0) {
            xSemaphoreGive(s_lock);
            xSemaphoreTake(s_tx_sem, pdMS_TO_TICKS(200));
            continue;
        }
        *slot = s_tx_queue[s_tx_head];
        s_tx_head = (s_tx_head + 1) % UDP_RELAY_TX_QUEUE_SLOTS;
        s_tx_count--;
        xSemaphoreGive(s_lock);

        struct sockaddr_in dst = {
            .sin_family = AF_INET,
            .sin_port = htons(slot->dst_port),
        };
        memcpy(&dst.sin_addr.s_addr, slot->dst_ip, 4);
        int n = sendto(s_sock, slot->data, slot->len, 0,
                       (struct sockaddr *)&dst, sizeof(dst));
        if (n == (int)slot->len) {
            s_tx_datagrams++;
        } else {
            ESP_LOGW(TAG, "sendto len=%u rc=%d errno=%d", slot->len, n,
                     errno);
        }
    }
    free(slot);
    vTaskDelete(NULL);
}

esp_err_t udp_relay_init(void)
{
    if (s_lock == NULL) {
        s_lock = xSemaphoreCreateMutex();
    }
    if (s_tx_sem == NULL) {
        s_tx_sem = xSemaphoreCreateBinary();
    }
    if (s_tx_queue == NULL) {
        s_tx_queue = heap_caps_malloc(
            sizeof(udp_tx_slot_t) * UDP_RELAY_TX_QUEUE_SLOTS,
            MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    }
    if (s_lock == NULL || s_tx_sem == NULL || s_tx_queue == NULL) {
        return ESP_ERR_NO_MEM;
    }
    return ESP_OK;
}

esp_err_t udp_relay_bind(uint16_t port)
{
    if (s_running) {
        return ESP_ERR_INVALID_STATE;
    }
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock < 0) {
        return ESP_FAIL;
    }
    int one = 1;
    setsockopt(sock, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct timeval tv = {.tv_sec = 0, .tv_usec = 500000};
    setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    struct sockaddr_in addr = {
        .sin_family = AF_INET,
        .sin_port = htons(port),
        .sin_addr.s_addr = htonl(INADDR_ANY),
    };
    if (bind(sock, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        ESP_LOGE(TAG, "bind failed for UDP port %d errno=%d", port, errno);
        close(sock);
        return ESP_FAIL;
    }
    s_sock = sock;
    s_tx_head = s_tx_tail = s_tx_count = 0;
    s_running = 1;
    if (xTaskCreate(udp_rx_task, "udp_rx", 6144, NULL, 5, NULL) != pdPASS ||
        xTaskCreate(udp_tx_task, "udp_tx", 6144, NULL, 5, NULL) != pdPASS) {
        udp_relay_stop();
        return ESP_ERR_NO_MEM;
    }
    ESP_LOGI(TAG, "UDP relay bound on %d", port);
    return ESP_OK;
}

esp_err_t udp_relay_send(const uint8_t dst_ip[4], uint16_t dst_port,
                         const uint8_t *data, size_t len)
{
    if (!s_running) {
        return ESP_ERR_INVALID_STATE;
    }
    if (len > UDP_RELAY_MAX_DATAGRAM) {
        return ESP_ERR_INVALID_SIZE;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_tx_count >= UDP_RELAY_TX_QUEUE_SLOTS) {
        // Shallow queue: drop the oldest datagram so keepalives
        // behind a resource-pack burst still get through.
        s_tx_head = (s_tx_head + 1) % UDP_RELAY_TX_QUEUE_SLOTS;
        s_tx_count--;
        s_tx_dropped++;
    }
    udp_tx_slot_t *slot = &s_tx_queue[s_tx_tail];
    memcpy(slot->dst_ip, dst_ip, 4);
    slot->dst_port = dst_port;
    slot->len = (uint16_t)len;
    memcpy(slot->data, data, len);
    s_tx_tail = (s_tx_tail + 1) % UDP_RELAY_TX_QUEUE_SLOTS;
    s_tx_count++;
    xSemaphoreGive(s_lock);
    xSemaphoreGive(s_tx_sem);
    return ESP_OK;
}

esp_err_t udp_relay_set_peer(const uint8_t ip[4], const uint8_t mac[6])
{
    memcpy(s_peer_ip, ip, 4);
    memcpy(s_peer_mac, mac, 6);
    s_peer_valid = 1;
    s_last_arp_ms = now_ms();
    // Adapted from NX2 tcp_relay_set_peer: ESP-IDF v6.1 has no
    // static ARP entries, so inject a synthetic ARP reply into the
    // AP netif input path; lwIP creates the table entry from it.
    struct netif *netif = radio_ap_get_lwip_netif();
    if (netif == NULL || netif->input == NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    uint8_t ap_mac[6];
    uint8_t host_ip[4];
    radio_ap_get_mac(ap_mac);
    radio_ap_get_host_ip(host_ip);

    uint8_t frame[42];
    memcpy(frame + 0, ap_mac, 6);
    memcpy(frame + 6, mac, 6);
    frame[12] = 0x08;
    frame[13] = 0x06; // Ethertype ARP
    uint8_t *arp = frame + 14;
    arp[0] = 0x00; arp[1] = 0x01; // htype Ethernet
    arp[2] = 0x08; arp[3] = 0x00; // ptype IPv4
    arp[4] = 6;                   // hlen
    arp[5] = 4;                   // plen
    arp[6] = 0x00; arp[7] = 0x02; // oper reply
    memcpy(arp + 8, mac, 6);
    memcpy(arp + 14, ip, 4);
    memcpy(arp + 18, ap_mac, 6);
    memcpy(arp + 24, host_ip, 4);

    struct pbuf *p = pbuf_alloc(PBUF_RAW, sizeof(frame), PBUF_RAM);
    if (p == NULL) {
        return ESP_ERR_NO_MEM;
    }
    if (pbuf_take(p, frame, sizeof(frame)) != ERR_OK) {
        pbuf_free(p);
        return ESP_FAIL;
    }
    err_t err = netif->input(p, netif);
    ip4_addr_t ipaddr;
    memcpy(&ipaddr.addr, ip, 4);
    etharp_request(netif, &ipaddr);
    return err == ERR_OK ? ESP_OK : ESP_FAIL;
}

void udp_relay_stop(void)
{
    s_running = 0;
    if (s_tx_sem != NULL) {
        xSemaphoreGive(s_tx_sem);
    }
    if (s_sock >= 0) {
        shutdown(s_sock, SHUT_RDWR);
        close(s_sock);
        s_sock = -1;
    }
    // RX/TX tasks observe s_running and exit on their own; the
    // queue and locks are kept for the next bind.
}

void udp_relay_stats(uint32_t *rx_datagrams, uint32_t *tx_datagrams,
                     uint32_t *tx_dropped)
{
    if (rx_datagrams != NULL) {
        *rx_datagrams = s_rx_datagrams;
    }
    if (tx_datagrams != NULL) {
        *tx_datagrams = s_tx_datagrams;
    }
    if (tx_dropped != NULL) {
        *tx_dropped = s_tx_dropped;
    }
}

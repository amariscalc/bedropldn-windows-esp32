// TCP relay for the offline persistence send (2026-12-17).
// See tcp_relay.h. Structure modeled on udp_relay.c.

#include "tcp_relay.h"

#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>

#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "proto.h"
#include "usb_link.h"

static const char *TAG = "tcp_relay";

#define TCP_RELAY_RX_CHUNK 4096
#define TCP_RELAY_CONNECT_TIMEOUT_MS 10000

static int s_sock = -1;
static volatile int s_connected;
// Generation guards the RX task against fd reuse: after a host
// close + reconnect, a stale task must not recv on the new socket.
static volatile uint32_t s_generation;
static SemaphoreHandle_t s_lock;

static void send_closed_event(int32_t status)
{
    uint8_t payload[4];
    memcpy(payload, &status, 4);
    usb_link_send(EVT_TCP_RELAY_CLOSED, 0, payload, sizeof(payload));
}

static void tcp_rx_task(void *arg)
{
    uint32_t generation = (uint32_t)(uintptr_t)arg;
    uint8_t *buf = malloc(TCP_RELAY_RX_CHUNK);
    if (buf == NULL) {
        send_closed_event(ESP_ERR_NO_MEM);
        vTaskDelete(NULL);
        return;
    }
    int32_t status = 0;
    for (;;) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        int sock = s_sock;
        xSemaphoreGive(s_lock);
        if (sock < 0 || !s_connected ||
            generation != s_generation) {
            break;
        }
        int n = recv(sock, buf, TCP_RELAY_RX_CHUNK, 0);
        if (n > 0) {
            usb_link_send(EVT_TCP_DATA, 0, buf, (size_t)n);
            continue;
        }
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            continue; // SO_RCVTIMEO wakeup; re-check state
        }
        if (n < 0) {
            status = errno;
            ESP_LOGW(TAG, "recv failed errno=%d", errno);
        }
        break; // n == 0: clean EOF from the runner
    }
    free(buf);
    // Only report closure if this task still owns the connection;
    // tcp_relay_close() from the host suppresses the event by
    // clearing s_connected / bumping the generation first.
    if (s_connected && generation == s_generation) {
        s_connected = 0;
        xSemaphoreTake(s_lock, portMAX_DELAY);
        if (s_sock >= 0) {
            close(s_sock);
            s_sock = -1;
        }
        xSemaphoreGive(s_lock);
        send_closed_event(status);
    }
    vTaskDelete(NULL);
}

esp_err_t tcp_relay_init(void)
{
    if (s_lock == NULL) {
        s_lock = xSemaphoreCreateMutex();
    }
    return s_lock == NULL ? ESP_ERR_NO_MEM : ESP_OK;
}

esp_err_t tcp_relay_connect(const uint8_t dst_ip[4], uint16_t dst_port)
{
    if (s_connected) {
        return ESP_ERR_INVALID_STATE;
    }
    int sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (sock < 0) {
        return ESP_FAIL;
    }
    // Non-blocking connect with a bounded wait, so a wrong IP or a
    // console that never joined the offline AP fails in ~10 s
    // instead of lwIP's full SYN retransmit schedule.
    int flags = fcntl(sock, F_GETFL, 0);
    fcntl(sock, F_SETFL, flags | O_NONBLOCK);
    struct sockaddr_in dst = {
        .sin_family = AF_INET,
        .sin_port = htons(dst_port),
    };
    memcpy(&dst.sin_addr.s_addr, dst_ip, 4);
    int rc = connect(sock, (struct sockaddr *)&dst, sizeof(dst));
    if (rc != 0 && errno != EINPROGRESS) {
        ESP_LOGW(TAG, "connect rc=%d errno=%d", rc, errno);
        close(sock);
        return ESP_FAIL;
    }
    if (rc != 0) {
        fd_set wfds;
        FD_ZERO(&wfds);
        FD_SET(sock, &wfds);
        struct timeval tv = {
            .tv_sec = TCP_RELAY_CONNECT_TIMEOUT_MS / 1000,
            .tv_usec = (TCP_RELAY_CONNECT_TIMEOUT_MS % 1000) * 1000,
        };
        rc = select(sock + 1, NULL, &wfds, NULL, &tv);
        int so_err = 0;
        socklen_t err_len = sizeof(so_err);
        if (rc <= 0 ||
            getsockopt(sock, SOL_SOCKET, SO_ERROR, &so_err,
                       &err_len) != 0 ||
            so_err != 0) {
            ESP_LOGW(TAG, "connect select rc=%d so_err=%d", rc,
                     so_err);
            close(sock);
            return rc == 0 ? ESP_ERR_TIMEOUT : ESP_FAIL;
        }
    }
    fcntl(sock, F_SETFL, flags);
    struct timeval tv = {.tv_sec = 1, .tv_usec = 0};
    setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    int one = 1;
    setsockopt(sock, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));

    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_sock = sock;
    s_connected = 1;
    uint32_t generation = ++s_generation;
    xSemaphoreGive(s_lock);
    if (xTaskCreate(tcp_rx_task, "tcp_rx", 6144,
                    (void *)(uintptr_t)generation, 5, NULL) !=
        pdPASS) {
        tcp_relay_close();
        return ESP_ERR_NO_MEM;
    }
    usb_link_log("tcp relay connected to %d.%d.%d.%d:%d",
                 dst_ip[0], dst_ip[1], dst_ip[2], dst_ip[3],
                 dst_port);
    return ESP_OK;
}

esp_err_t tcp_relay_send(const uint8_t *data, size_t len)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    int sock = s_connected ? s_sock : -1;
    xSemaphoreGive(s_lock);
    if (sock < 0) {
        return ESP_ERR_INVALID_STATE;
    }
    size_t sent = 0;
    while (sent < len) {
        int n = send(sock, data + sent, len - sent, 0);
        if (n <= 0) {
            ESP_LOGW(TAG, "send failed n=%d errno=%d", n, errno);
            return ESP_FAIL;
        }
        sent += (size_t)n;
    }
    return ESP_OK;
}

esp_err_t tcp_relay_shutdown_wr(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    int sock = s_connected ? s_sock : -1;
    xSemaphoreGive(s_lock);
    if (sock < 0) {
        return ESP_ERR_INVALID_STATE;
    }
    return shutdown(sock, SHUT_WR) == 0 ? ESP_OK : ESP_FAIL;
}

void tcp_relay_close(void)
{
    s_connected = 0;
    s_generation++;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_sock >= 0) {
        shutdown(s_sock, SHUT_RDWR);
        close(s_sock);
        s_sock = -1;
    }
    xSemaphoreGive(s_lock);
}

int tcp_relay_connected(void)
{
    return s_connected;
}

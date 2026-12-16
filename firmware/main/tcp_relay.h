// TCP relay for the offline persistence send (2026-12-17).
//
// One TCP connection at a time: the host asks over USB to connect
// to the console's payload runner (port 9026) through the isolated
// offline AP, streams the payload as CMD_TCP_DATA frames, half-
// closes with CMD_TCP_SHUTDOWN_WR, and receives the runner output
// as EVT_TCP_DATA frames until EVT_TCP_RELAY_CLOSED. The console is only
// ever reachable through the ESP32 AP, never the internet.
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

esp_err_t tcp_relay_init(void);

// Connect to dst_ip:dst_port (blocking, ~10 s timeout). On success
// a RX task forwards received bytes as EVT_TCP_DATA and reports
// EVT_TCP_RELAY_CLOSED (status 0 = clean EOF) when the peer closes.
esp_err_t tcp_relay_connect(const uint8_t dst_ip[4], uint16_t dst_port);

// Send all bytes (blocking until lwIP accepts them; the payload is
// below the runner's 500,000-byte limit and the runner reads it
// all, so this is the natural backpressure point for USB RX).
esp_err_t tcp_relay_send(const uint8_t *data, size_t len);

// Half-close the write side (runner sees EOF, then replies).
esp_err_t tcp_relay_shutdown_wr(void);

// Close and forget the connection (idempotent).
void tcp_relay_close(void);

int tcp_relay_connected(void);

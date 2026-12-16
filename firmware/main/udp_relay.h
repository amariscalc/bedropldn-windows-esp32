#pragma once

#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

// UDP termination on the ESP32 (lwIP) with datagram relay over USB.
// New for the bedROP LDN host prototype (2026-12-14), modeled on
// NX2's tcp_relay: the USB RX task never blocks in lwIP; host ->
// peer datagrams go through a shallow queue drained by a TX task.
//
// Datagram boundaries are preserved end to end. The queue is kept
// shallow (UDP_RELAY_TX_QUEUE_SLOTS) and drops the oldest datagram
// on overflow so RakNet keepalives are not starved behind
// resource-pack bursts (same concern bedROPldn addresses by
// tuning its TAP queue).

#define UDP_RELAY_DEFAULT_PORT 19132
// RakNet datagrams stay well below this; 2048 covers jumbo-ish
// fragments without letting one datagram dominate the queue.
#define UDP_RELAY_MAX_DATAGRAM 2048
#define UDP_RELAY_TX_QUEUE_SLOTS 64

esp_err_t udp_relay_init(void);

// Bind the UDP socket (19132 for Minecraft) and start RX/TX tasks.
// Received datagrams are reported to the host as EVT_UDP_DATA with
// payload: src_ip[4], src_port:u16 LE, data[].
esp_err_t udp_relay_bind(uint16_t port);

// Host -> peer datagram. Queued; oldest drops on overflow.
// Returns ESP_ERR_INVALID_SIZE above UDP_RELAY_MAX_DATAGRAM.
esp_err_t udp_relay_send(const uint8_t dst_ip[4], uint16_t dst_port,
                         const uint8_t *data, size_t len);

// Register a static ARP entry for the LDN peer (synthetic ARP
// reply injection, adapted from NX2 tcp_relay_set_peer) so lwIP
// does not depend on the peer's ARP behavior.
esp_err_t udp_relay_set_peer(const uint8_t ip[4], const uint8_t mac[6]);

// Stop socket/tasks (AP_STOP). Safe to call when not bound.
void udp_relay_stop(void);

// Counters for CMD_GET_STATS / diagnostics.
void udp_relay_stats(uint32_t *rx_datagrams, uint32_t *tx_datagrams,
                     uint32_t *tx_dropped);

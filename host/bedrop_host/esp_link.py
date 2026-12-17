"""ESP32-S3 link: USB CDC framing + control + UDP datagram relay.

Wire protocol shared with firmware/main/proto.h (based on kazuma's
NX2 firmware protocol): COBS( [type:u8][seq:u8][payload][crc32 LE] )
+ 0x00. Commands 0x01-0x10 / events 0x81-0x8A are the NX2 set;
0x11-0x13 / 0x8B are the UDP relay additions for this tool;
0x14-0x19 / 0x8C-0x8E are the offline persistence AP + TCP relay
additions (firmware 0.2.0-bedrop).

This implements relay.DatagramLink so UdpRelay can forward between
the Switch client (via ESP32) and the local BDS. The destination
for send_datagram() is the last peer address seen on RX (the
Switch client), unless set explicitly.
"""

from __future__ import annotations

import binascii
import queue
import struct
import threading
from typing import Callable

try:
    from typing import Protocol
except ImportError:  # Python < 3.8
    try:
        from typing_extensions import Protocol  # type: ignore[assignment]
    except ImportError:
        Protocol = object  # type: ignore[assignment,misc]

from .constants import DEFAULT_PORT
from .relay import BoundedDatagramQueue

MAX_PAYLOAD = 16384

CMD_HELLO = 0x01
CMD_AP_START = 0x02
CMD_AP_STOP = 0x03
CMD_SET_ADVERTISEMENT = 0x04
CMD_RAW_TX = 0x05
CMD_SET_DATA_KEY = 0x06
CMD_INSTALL_PAIRWISE_KEY = 0x07
CMD_ETH_TX = 0x08
CMD_SET_PEER = 0x09
CMD_SET_PROMISCUOUS = 0x0E
CMD_DEAUTH = 0x0F
CMD_GET_STATS = 0x10
CMD_UDP_BIND = 0x11
CMD_UDP_DATA = 0x12
CMD_UDP_STOP = 0x13
CMD_OFFLINE_AP_START = 0x14
CMD_OFFLINE_AP_STOP = 0x15
CMD_TCP_CONNECT = 0x16
CMD_TCP_DATA = 0x17
CMD_TCP_SHUTDOWN_WR = 0x18
CMD_TCP_CLOSE = 0x19

# esp_err_t values the host distinguishes (firmware ACK status).
ESP_OK = 0
ESP_ERR_INVALID_STATE = 0x103
ESP_ERR_NOT_SUPPORTED = 0x106
ESP_ERR_TIMEOUT = 0x107

EVT_ACK = 0x81
EVT_STA_CONNECTED = 0x82
EVT_STA_DISCONNECTED = 0x83
EVT_ETH_RX = 0x84
EVT_RAW_RX = 0x85
EVT_LOG = 0x8A
EVT_UDP_DATA = 0x8B
EVT_TCP_DATA = 0x8C
EVT_TCP_RELAY_CLOSED = 0x8D
EVT_STA_IP = 0x8E


def _cobs_encode(data: bytes) -> bytes:
    out = bytearray()
    i, n = 0, len(data)
    while True:
        z = data.find(b"\x00", i, min(n, i + 254))
        if z < 0:
            end = min(n, i + 254)
            out.append(end - i + 1)
            out += data[i:end]
            i = end
            if i >= n:
                break
        else:
            out.append(z - i + 1)
            out += data[i:z]
            i = z + 1
            if i > n:
                break
            if i == n:
                out.append(1)
                break
    return bytes(out)


def _cobs_decode(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        code = data[i]
        i += 1
        if code == 0 or i + code - 1 > len(data):
            raise ValueError("invalid COBS block")
        out.extend(data[i : i + code - 1])
        i += code - 1
        if code < 0xFF and i < len(data):
            out.append(0)
    return bytes(out)


def encode_frame(type_: int, seq: int, payload: bytes = b"") -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payload too large: {len(payload)}")
    body = bytes((type_, seq)) + payload
    crc = binascii.crc32(body) & 0xFFFFFFFF
    return _cobs_encode(body + struct.pack("<I", crc)) + b"\x00"


def decode_frame(wire: bytes) -> tuple[int, int, bytes]:
    """Decode one COBS block without the trailing 0x00."""
    plain = _cobs_decode(wire)
    if len(plain) < 6:
        raise ValueError("frame too short")
    body, crc_raw = plain[:-4], plain[-4:]
    (want_crc,) = struct.unpack("<I", crc_raw)
    if binascii.crc32(body) & 0xFFFFFFFF != want_crc:
        raise ValueError("CRC mismatch")
    return body[0], body[1], body[2:]


class Transport(Protocol):
    """Byte stream to the ESP32 (USB CDC serial in production)."""

    def write(self, data: bytes) -> None: ...
    def read(self, timeout: float) -> bytes: ...
    def close(self) -> None: ...


class SerialTransport:
    """pyserial-backed transport; pyserial imported lazily."""

    def __init__(self, port: str, baudrate: int = 115200):
        import serial  # pyserial, Windows host dependency

        self._serial = serial.Serial(port, baudrate, timeout=0.1)
        # Flush any stale bytes the firmware may have accumulated before
        # the port was opened (e.g. from DTR/RTS toggling): a bare 0x00
        # delimiter makes the firmware's COBS decoder drop the garbage.
        self._serial.write(b"\x00")
        self._serial.flush()

    def write(self, data: bytes) -> None:
        self._serial.write(data)

    def read(self, timeout: float) -> bytes:
        # pyserial read(n) waits until n bytes arrive or the
        # timeout expires. read(4096) with a 0.2 s timeout therefore
        # delayed EVERY event/ACK by up to 200 ms (field log
        # 2026-12-16: AuthRequest -> AuthResponse took ~560 ms
        # because the auth RX plus two blocking command ACKs each
        # burned a full read timeout; the console retries at
        # 700 ms and deauths). Read one byte blocking, then drain
        # whatever is already buffered, so complete frames are
        # delivered immediately.
        self._serial.timeout = timeout
        first = self._serial.read(1)
        if not first:
            return b""
        waiting = getattr(self._serial, "in_waiting", 0)
        if waiting:
            return first + self._serial.read(waiting)
        return first

    def close(self) -> None:
        self._serial.close()


class Esp32Link:
    """Control + datagram link to the ESP32 firmware.

    Implements relay.DatagramLink (send_datagram / recv_datagram /
    close). Non-datagram events go to on_event(type, payload) if
    given; EVT_LOG text goes to on_log(str) if given.
    """

    def __init__(
        self,
        transport: Transport,
        *,
        on_event: Callable[[int, bytes], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        on_sta_ip: Callable[[bytes, bytes], None] | None = None,
        rx_queue_size: int = 128,
    ):
        self._transport = transport
        self._on_event = on_event
        self._on_log = on_log
        self._on_sta_ip = on_sta_ip
        # TCP relay stream (offline persistence send): data chunks
        # in arrival order; None marks EVT_TCP_RELAY_CLOSED.
        self._tcp_queue: queue.Queue = queue.Queue()
        self.tcp_closed_status: int | None = None
        self._seq = 0
        self._write_lock = threading.Lock()
        self._acks: dict[int, tuple[threading.Event, list]] = {}
        self._acks_lock = threading.Lock()
        self._rx_queue = BoundedDatagramQueue(rx_queue_size)
        # Last Switch-client address seen; destination for replies.
        self.peer_ip: bytes | None = None
        self.peer_port: int = DEFAULT_PORT
        self._stop = threading.Event()
        # Non-ACK events are handled on a worker thread, never on
        # the reader thread: event handlers (e.g. LDN auth) issue
        # commands and wait for ACKs, and the ACK can only be read
        # by the reader thread. Handling an AuthRequest inline
        # therefore deadlocked every command until its 5 s timeout
        # (field bug 2026-12-16: eth_tx/set_advertisement/stats all
        # "no ACK", console error 2203-0066), even though the
        # firmware had transmitted and ACKed normally.
        # Priority queue: station-disconnected events jump ahead
        # of queued auth frames. Otherwise auth requests queued
        # before a deauth are still answered afterwards
        # (eth_tx NOT_ASSOC, repeated "authorized"), because the
        # removal that would suppress them sits behind them in
        # FIFO order (field log 2026-12-16).
        self._event_queue: queue.PriorityQueue = queue.PriorityQueue(
            maxsize=256)
        self._event_counter = 0
        self._event_counter_lock = threading.Lock()
        self.dropped_events = 0
        self._event_worker = threading.Thread(
            target=self._event_loop, name="esp32-events", daemon=True)
        self._event_worker.start()
        self._reader = threading.Thread(
            target=self._read_loop, name="esp32-reader", daemon=True)
        self._reader.start()

    # -- framing / dispatch -------------------------------------------

    def _read_loop(self) -> None:
        buf = bytearray()
        while not self._stop.is_set():
            try:
                chunk = self._transport.read(0.2)
            except Exception:
                break
            if not chunk:
                continue
            buf.extend(chunk)
            while True:
                idx = buf.find(b"\x00")
                if idx < 0:
                    break
                block = bytes(buf[:idx])
                del buf[: idx + 1]
                if not block:
                    continue
                try:
                    type_, seq, payload = decode_frame(block)
                except ValueError:
                    continue  # resync at next delimiter
                self._dispatch(type_, seq, payload)

    def _dispatch(self, type_: int, seq: int, payload: bytes) -> None:
        if type_ == EVT_ACK and len(payload) >= 5:
            with self._acks_lock:
                entry = self._acks.pop(seq, None)
            if entry is not None:
                event, box = entry
                box.append(payload)
                event.set()
            return
        if type_ == EVT_UDP_DATA and len(payload) >= 6:
            self.peer_ip = payload[:4]
            self.peer_port = payload[4] | (payload[5] << 8)
            self._rx_queue.put(payload[6:])
            return
        if type_ == EVT_TCP_DATA:
            self._tcp_queue.put(payload)
            return
        if type_ == EVT_TCP_RELAY_CLOSED:
            status = (struct.unpack_from("<i", payload, 0)[0]
                      if len(payload) >= 4 else -1)
            self.tcp_closed_status = status
            self._tcp_queue.put(None)
            return
        if type_ == EVT_STA_IP and len(payload) >= 10:
            if self._on_sta_ip is not None:
                self._on_sta_ip(payload[:6], payload[6:10])
            return
        if type_ == EVT_LOG and self._on_log is not None:
            self._on_log(payload.decode("utf-8", errors="replace"))
            return
        if self._on_event is not None:
            priority = 0 if type_ == EVT_STA_DISCONNECTED else 1
            with self._event_counter_lock:
                self._event_counter += 1
                counter = self._event_counter
            try:
                self._event_queue.put_nowait(
                    (priority, counter, type_, payload))
            except queue.Full:
                self.dropped_events += 1

    def _event_loop(self) -> None:
        while True:
            item = self._event_queue.get()
            _priority, _counter, type_, payload = item
            if type_ is None:
                return
            if self._on_event is not None:
                try:
                    self._on_event(type_, payload)
                except Exception:
                    pass  # a handler bug must not kill dispatch

    def _send_locked(self, type_: int, payload: bytes = b"") -> int:
        """Allocate a seq and write the frame; caller holds the lock."""
        self._seq = (self._seq + 1) & 0xFF
        seq = self._seq
        self._transport.write(encode_frame(type_, seq, payload))
        return seq

    def _send(self, type_: int, payload: bytes = b"") -> int:
        with self._write_lock:
            return self._send_locked(type_, payload)

    def command(self, type_: int, payload: bytes = b"",
                timeout: float = 5.0) -> tuple[int, bytes]:
        """Send a command and wait for its ACK. Returns (status, extra)."""
        if threading.current_thread() is self._reader:
            # Would self-deadlock: the ACK is read by this thread.
            raise RuntimeError(
                "command() called from ESP32 reader thread "
                "(would deadlock waiting for its own ACK)")
        event = threading.Event()
        box: list = []
        # Allocate the seq, register the waiter, and write the
        # frame atomically. Predicting the next seq outside the
        # write lock raced with concurrent commands (advertisement
        # refresh / stats poll / auth eth_tx) and with UDP sends:
        # two waiters could share one seq and steal each other's
        # ACK, timing the other out.
        with self._write_lock:
            seq = (self._seq + 1) & 0xFF
            with self._acks_lock:
                self._acks[seq] = (event, box)
            self._send_locked(type_, payload)
        if not event.wait(timeout):
            with self._acks_lock:
                self._acks.pop(seq, None)
            raise TimeoutError(f"no ACK for command 0x{type_:02x}")
        ack = box[0]
        status = struct.unpack_from("<i", ack, 1)[0]
        return status, ack[5:]

    # -- control commands ----------------------------------------------

    def hello(self) -> tuple[int, bytes]:
        return self.command(CMD_HELLO)

    def ap_start(self, channel: int, ssid: bytes, host_ip: bytes) -> int:
        payload = bytes((channel, len(ssid))) + ssid + host_ip
        return self.command(CMD_AP_START, payload)[0]

    def ap_stop(self) -> int:
        return self.command(CMD_AP_STOP)[0]

    def set_advertisement(self, frame: bytes, interval_ms: int) -> int:
        """frame is the full 802.11 advertisement action frame built
        by the host LDN layer (contains the 240-byte advertiseData)."""
        payload = struct.pack("<H", interval_ms) + frame
        return self.command(CMD_SET_ADVERTISEMENT, payload)[0]

    def set_data_key(self, key: bytes) -> int:
        if len(key) != 16:
            raise ValueError("data key must be 16 bytes")
        return self.command(CMD_SET_DATA_KEY, key)[0]

    def set_peer_arp(self, ip: bytes, mac: bytes) -> int:
        return self.command(CMD_SET_PEER, ip + mac)[0]

    def hello_info(self) -> dict:
        """HELLO with parsed ACK extra: fw_version + AP MAC + chip."""
        _status, extra = self.command(CMD_HELLO, b"\x01")
        if len(extra) < 7:
            raise ValueError("HELLO ACK extra too short")
        mac = extra[-7:-1]
        return {
            "fw_version": extra[:-7].decode("utf-8", errors="replace"),
            "ap_mac": mac,
            "chip_model": extra[-1],
        }

    def eth_tx(self, frame: bytes) -> int:
        return self.command(CMD_ETH_TX, frame)[0]

    def set_promiscuous(self, enable: bool, filter_flags: int) -> int:
        return self.command(
            CMD_SET_PROMISCUOUS,
            bytes((1 if enable else 0, filter_flags & 0xFF)),
        )[0]

    def stop_advertisement(self) -> int:
        return self.command(
            CMD_SET_ADVERTISEMENT, struct.pack("<H", 0))[0]

    def deauth(self, mac: bytes) -> int:
        if len(mac) != 6:
            raise ValueError("MAC address must be 6 bytes")
        return self.command(CMD_DEAUTH, mac)[0]

    def get_stats(self) -> dict:
        """Firmware counters (CMD_GET_STATS ACK extra, little-endian).

        adv_count is the number of advertisement action frames the
        firmware actually transmitted; it distinguishes "host set
        the frame once" from "frame is on the air repeating".
        """
        _status, extra = self.command(CMD_GET_STATS)
        if len(extra) < 12:
            raise ValueError("GET_STATS ACK extra too short")
        adv_count, free_heap, ap_running = struct.unpack_from(
            "<III", extra, 0)
        stats = {
            "adv_tx": adv_count,
            "free_heap": free_heap,
            "ap_running": ap_running,
        }
        if len(extra) >= 32:
            rx = struct.unpack_from("<IIII", extra, 12)
            stats["fw_rx_88b7"], stats["fw_rx_888e"] = rx[0], rx[1]
            stats["fw_rx_arp"], stats["fw_rx_ipv4"] = rx[2], rx[3]
            stats["fw_promisc_fwd"] = struct.unpack_from(
                "<I", extra, 28)[0]
        return stats

    def udp_bind(self, port: int = DEFAULT_PORT) -> int:
        return self.command(CMD_UDP_BIND, struct.pack("<H", port))[0]

    def udp_stop(self) -> int:
        return self.command(CMD_UDP_STOP)[0]

    # -- offline persistence AP + TCP relay (fw 0.2.0+) --------------

    def offline_ap_start(self, channel: int, ssid: bytes,
                         password: bytes, ap_ip: bytes) -> int:
        """Start the isolated offline AP (visible WPA2 + DHCP).

        Exclusive with the LDN AP; the firmware stops any running
        mode first. Returns the ACK status (ESP_ERR_NOT_SUPPORTED
        on pre-0.2.0 firmware).
        """
        if len(ap_ip) != 4:
            raise ValueError("ap_ip must be 4 bytes")
        payload = (bytes((channel, len(ssid))) + ssid
                   + bytes((len(password),)) + password + ap_ip)
        return self.command(CMD_OFFLINE_AP_START, payload)[0]

    def offline_ap_stop(self) -> int:
        return self.command(CMD_OFFLINE_AP_STOP)[0]

    def tcp_connect(self, ip: bytes, port: int,
                    timeout: float = 15.0) -> int:
        """Connect via the offline AP; ACK after the attempt."""
        if len(ip) != 4:
            raise ValueError("ip must be 4 bytes")
        # Drop stale stream items from any previous connection.
        while True:
            try:
                self._tcp_queue.get_nowait()
            except queue.Empty:
                break
        self.tcp_closed_status = None
        payload = ip + struct.pack("<H", port)
        return self.command(CMD_TCP_CONNECT, payload,
                            timeout=timeout)[0]

    def tcp_send(self, data: bytes) -> None:
        """Stream payload bytes (chunked to the frame limit)."""
        view = memoryview(data)
        for off in range(0, len(data), 8192):
            self._send(CMD_TCP_DATA, bytes(view[off:off + 8192]))

    def tcp_shutdown_wr(self) -> int:
        return self.command(CMD_TCP_SHUTDOWN_WR)[0]

    def tcp_close(self) -> int:
        return self.command(CMD_TCP_CLOSE)[0]

    def recv_tcp(self, timeout: float | None = None):
        """Next TCP chunk, b"" on clean close, None on timeout."""
        try:
            item = self._tcp_queue.get(timeout=timeout)
        except queue.Empty:
            return None
        return b"" if item is None else item

    # -- DatagramLink interface -----------------------------------------

    def send_datagram(self, data: bytes) -> None:
        if self.peer_ip is None:
            return  # no client yet; drop like UDP would
        payload = self.peer_ip + struct.pack("<H", self.peer_port) + data
        self._send(CMD_UDP_DATA, payload)

    def recv_datagram(self, timeout: float | None = None) -> bytes | None:
        return self._rx_queue.get(timeout=timeout)

    def close(self) -> None:
        self._stop.set()
        try:
            self._event_queue.put_nowait((-1, 0, None, None))
        except queue.Full:
            pass
        self._transport.close()

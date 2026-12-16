import struct
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))

from bedrop_host import esp_link
from bedrop_host.esp_link import Esp32Link, decode_frame, encode_frame


class FrameTest(unittest.TestCase):
    def test_roundtrip_with_zeros(self):
        payload = b"\x00\x01\x00" + bytes(range(256)) + b"\x00"
        wire = encode_frame(esp_link.CMD_UDP_DATA, 7, payload)
        self.assertTrue(wire.endswith(b"\x00"))
        type_, seq, got = decode_frame(wire[:-1])
        self.assertEqual((type_, seq, got), (esp_link.CMD_UDP_DATA, 7, payload))

    def test_crc_mismatch_rejected(self):
        wire = bytearray(encode_frame(0x01, 1, b"hello")[:-1])
        wire[-2] ^= 0xFF
        with self.assertRaises(ValueError):
            decode_frame(bytes(wire))


class SerialTransportReadTest(unittest.TestCase):
    def test_read_returns_buffered_bytes_without_full_timeout(self):
        # pyserial read(n) waits for n bytes or timeout; the
        # transport must read 1 byte then drain in_waiting so
        # events/ACKs are not delayed by the full 0.2 s timeout
        # (field bug 2026-12-16, AuthResponse ~560 ms late).
        class FakeSerial:
            timeout = None
            def __init__(self):
                self.buf = bytearray(b"hello")
                self.read_sizes = []
            @property
            def in_waiting(self):
                return len(self.buf)
            def read(self, n):
                self.read_sizes.append(n)
                out = bytes(self.buf[:n])
                del self.buf[:n]
                return out
        transport = esp_link.SerialTransport.__new__(
            esp_link.SerialTransport)
        transport._serial = FakeSerial()
        self.assertEqual(transport.read(0.2), b"hello")
        self.assertEqual(transport._serial.read_sizes, [1, 4])


class FakeTransport:
    """Loopback transport: records writes, lets tests inject reads.

    With auto_ack, every command frame gets an ACK reply queued.
    """

    def __init__(self, auto_ack=True):
        self.written = []
        self.auto_ack = auto_ack
        self._inbox = bytearray()
        self._cond = threading.Condition()
        self.closed = False

    def write(self, data):
        self.written.append(data)
        if self.auto_ack:
            type_, seq, _ = decode_frame(data[:-1])
            ack = bytes((type_,)) + struct.pack("<i", 0) + b"extra"
            self.inject(encode_frame(esp_link.EVT_ACK, seq, ack))

    def inject(self, data):
        with self._cond:
            self._inbox.extend(data)
            self._cond.notify()

    def read(self, timeout):
        with self._cond:
            if not self._inbox:
                self._cond.wait(timeout)
            data = bytes(self._inbox)
            self._inbox.clear()
            return data

    def close(self):
        self.closed = True
        with self._cond:
            self._cond.notify()


class Esp32LinkTest(unittest.TestCase):
    def setUp(self):
        self.transport = FakeTransport()
        self.link = Esp32Link(self.transport)

    def tearDown(self):
        self.link.close()

    def test_command_ack(self):
        status, extra = self.link.hello()
        self.assertEqual(status, 0)
        self.assertEqual(extra, b"extra")

    def test_udp_bind_payload(self):
        self.link.udp_bind(19132)
        type_, _, payload = decode_frame(self.transport.written[-1][:-1])
        self.assertEqual(type_, esp_link.CMD_UDP_BIND)
        self.assertEqual(payload, struct.pack("<H", 19132))

    def test_udp_rx_then_tx_to_peer(self):
        # Switch client datagram arrives from ESP32.
        payload = bytes((169, 254, 1, 2)) + struct.pack("<H", 19132) + b"ping"
        self.transport.inject(encode_frame(esp_link.EVT_UDP_DATA, 0, payload))
        self.assertEqual(self.link.recv_datagram(timeout=2), b"ping")
        self.assertEqual(self.link.peer_ip, bytes((169, 254, 1, 2)))
        # Reply goes back to the same peer via CMD_UDP_DATA.
        self.link.send_datagram(b"pong")
        type_, _, payload = decode_frame(self.transport.written[-1][:-1])
        self.assertEqual(type_, esp_link.CMD_UDP_DATA)
        self.assertEqual(payload[:4], bytes((169, 254, 1, 2)))
        self.assertEqual(payload[6:], b"pong")

    def test_send_before_peer_drops(self):
        before = len(self.transport.written)
        self.link.send_datagram(b"nowhere")
        self.assertEqual(len(self.transport.written), before)

    def test_event_handler_can_issue_command(self):
        # Regression (2026-12-16 field bug): the LDN auth handler
        # runs from on_event and calls eth_tx(), which waits for an
        # ACK. If on_event ran on the reader thread, the ACK could
        # never be read and every command timed out ("no ACK for
        # command 0x08", console 2203-0066) although the firmware
        # had ACKed. Events must be dispatched off the reader.
        done = threading.Event()
        results = []
        link = None

        def on_event(type_, payload):
            results.append(link.eth_tx(b"\x00" * 14))
            done.set()

        link = Esp32Link(FakeTransport(), on_event=on_event)
        try:
            link._transport.inject(
                encode_frame(esp_link.EVT_ETH_RX, 0, b"auth-request"))
            self.assertTrue(done.wait(2),
                            "event handler command deadlocked")
            self.assertEqual(results, [0])
        finally:
            link.close()

    def test_concurrent_commands_get_own_acks(self):
        # Advertisement refresh, stats poll and auth eth_tx issue
        # commands from different threads; seq allocation and
        # waiter registration must be atomic so no two commands
        # share a seq or steal each other's ACK.
        errors = []

        def worker():
            try:
                for _ in range(25):
                    status, extra = self.link.command(
                        esp_link.CMD_ETH_TX, b"\x00" * 14, timeout=2)
                    assert status == 0 and extra == b"extra"
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(errors, [])

    def test_command_from_reader_thread_rejected(self):
        # on_log runs on the reader thread; a command from there
        # would wait for an ACK only it can read.
        seen = []
        done = threading.Event()
        link = None

        def on_log(_text):
            try:
                link.hello()
            except RuntimeError as exc:
                seen.append(str(exc))
            done.set()

        link = Esp32Link(FakeTransport(auto_ack=False), on_log=on_log)
        try:
            link._transport.inject(
                encode_frame(esp_link.EVT_LOG, 0, b"boot"))
            self.assertTrue(done.wait(2))
            self.assertIn("reader thread", seen[0])
        finally:
            link.close()

    def test_disconnect_event_jumps_auth_queue(self):
        # Field log 2026-12-16: AuthRequests queued before a
        # deauth were answered after it because the disconnect
        # sat behind them in FIFO order.
        seen = []
        gate = threading.Event()
        first = threading.Event()

        def on_event(type_, payload):
            if type_ == esp_link.EVT_ETH_RX and not first.is_set():
                first.set()
                gate.wait(2)
            seen.append(type_)

        link = Esp32Link(FakeTransport(), on_event=on_event)
        try:
            link._transport.inject(
                encode_frame(esp_link.EVT_ETH_RX, 0, b"first"))
            self.assertTrue(first.wait(2))
            link._transport.inject(
                encode_frame(esp_link.EVT_ETH_RX, 0, b"queued-auth"))
            link._transport.inject(encode_frame(
                esp_link.EVT_STA_DISCONNECTED, 0, b"\x01" * 6))
            gate.set()
            for _ in range(100):
                if len(seen) >= 3:
                    break
                threading.Event().wait(0.02)
            self.assertEqual(seen, [esp_link.EVT_ETH_RX,
                                    esp_link.EVT_STA_DISCONNECTED,
                                    esp_link.EVT_ETH_RX])
        finally:
            gate.set()
            link.close()

    def test_log_event(self):
        logs = []
        link = Esp32Link(FakeTransport(auto_ack=False), on_log=logs.append)
        try:
            link._transport.inject(
                encode_frame(esp_link.EVT_LOG, 0, b"boot fw=0.1.0-bedrop"))
            for _ in range(50):
                if logs:
                    break
                threading.Event().wait(0.02)
            self.assertEqual(logs, ["boot fw=0.1.0-bedrop"])
        finally:
            link.close()


class OfflineTcpTest(unittest.TestCase):
    def setUp(self):
        self.transport = FakeTransport()
        self.sta_ips = []
        self.link = Esp32Link(
            self.transport,
            on_sta_ip=lambda mac, ip: self.sta_ips.append((mac, ip)))

    def tearDown(self):
        self.link.close()

    def test_offline_ap_start_payload(self):
        status = self.link.offline_ap_start(
            6, b"bedrop-offline", b"bedrop1234",
            bytes((192, 168, 4, 1)))
        self.assertEqual(status, 0)
        type_, _, payload = decode_frame(
            self.transport.written[-1][:-1])
        self.assertEqual(type_, esp_link.CMD_OFFLINE_AP_START)
        self.assertEqual(
            payload,
            bytes((6, 14)) + b"bedrop-offline"
            + bytes((10,)) + b"bedrop1234"
            + bytes((192, 168, 4, 1)))

    def test_tcp_stream_roundtrip_and_close(self):
        self.assertEqual(
            self.link.tcp_connect(bytes((192, 168, 4, 2)), 9026), 0)
        type_, _, payload = decode_frame(
            self.transport.written[-1][:-1])
        self.assertEqual(type_, esp_link.CMD_TCP_CONNECT)
        self.assertEqual(payload, bytes((192, 168, 4, 2))
                         + struct.pack("<H", 9026))
        self.link.tcp_send(b"x" * 9000)  # chunked at 8192
        frames = [decode_frame(w[:-1])
                  for w in self.transport.written[-2:]]
        self.assertEqual([f[0] for f in frames],
                         [esp_link.CMD_TCP_DATA] * 2)
        self.assertEqual([len(f[2]) for f in frames], [8192, 808])
        self.assertEqual(self.link.tcp_shutdown_wr(), 0)
        self.transport.inject(encode_frame(
            esp_link.EVT_TCP_DATA, 0, b"persist install: OK\n"))
        self.transport.inject(encode_frame(
            esp_link.EVT_TCP_RELAY_CLOSED, 0, struct.pack("<i", 0)))
        self.assertEqual(self.link.recv_tcp(timeout=2),
                         b"persist install: OK\n")
        self.assertEqual(self.link.recv_tcp(timeout=2), b"")
        self.assertEqual(self.link.tcp_closed_status, 0)

    def test_sta_ip_event(self):
        payload = bytes((1, 2, 3, 4, 5, 6)) + bytes((192, 168, 4, 2))
        self.transport.inject(
            encode_frame(esp_link.EVT_STA_IP, 0, payload))
        for _ in range(100):
            if self.sta_ips:
                break
            threading.Event().wait(0.01)
        self.assertEqual(
            self.sta_ips,
            [(bytes((1, 2, 3, 4, 5, 6)), bytes((192, 168, 4, 2)))])


if __name__ == "__main__":
    unittest.main()

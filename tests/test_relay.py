import socket
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))

from bedrop_host.relay import BoundedDatagramQueue, UdpRelay


class BoundedQueueTest(unittest.TestCase):
    def test_fifo(self):
        queue = BoundedDatagramQueue(max_items=4)
        queue.put(b"a")
        queue.put(b"b")
        self.assertEqual(queue.get(timeout=0), b"a")
        self.assertEqual(queue.get(timeout=0), b"b")
        self.assertIsNone(queue.get(timeout=0))

    def test_overflow_drops_oldest(self):
        queue = BoundedDatagramQueue(max_items=2)
        queue.put(b"1")
        queue.put(b"2")
        queue.put(b"3")
        self.assertEqual(queue.dropped, 1)
        self.assertEqual(queue.get(timeout=0), b"2")
        self.assertEqual(queue.get(timeout=0), b"3")


class FakeLink:
    def __init__(self):
        self.sent = []
        self.inbox = []
        self.closed = False

    def send_datagram(self, data):
        self.sent.append(data)

    def recv_datagram(self, timeout=None):
        return self.inbox.pop(0) if self.inbox else None

    def close(self):
        self.closed = True


class FakeSocket:
    """Stand-in for the BDS UDP socket (no real network in tests)."""

    def __init__(self):
        self.sent = []
        self.inbox = []
        self.closed = False

    def settimeout(self, _timeout):
        pass

    def sendto(self, data, addr):
        self.sent.append((data, addr))

    def recvfrom(self, _size):
        if not self.inbox:
            raise socket.timeout
        return self.inbox.pop(0), ("127.0.0.1", 19132)

    def close(self):
        self.closed = True


class UdpRelayTest(unittest.TestCase):
    def test_forward_and_poll(self):
        link = FakeLink()
        relay = UdpRelay(link, bds_port=19132)
        relay._sock.close()
        fake = FakeSocket()
        relay._sock = fake

        relay.forward_to_bds(b"ping")
        self.assertEqual(fake.sent, [(b"ping", ("127.0.0.1", 19132))])

        self.assertIsNone(relay.poll_from_bds())
        fake.inbox.append(b"echo:ping")
        self.assertEqual(relay.poll_from_bds(), b"echo:ping")
        self.assertEqual(relay.to_client.get(timeout=0), b"echo:ping")


if __name__ == "__main__":
    unittest.main()

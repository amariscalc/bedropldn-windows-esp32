"""UDP relay skeleton between the ESP32 link and the local BDS.

The ESP32-side wire protocol is not decided yet. This module defines
the interface the ESP32 link must provide (datagram in / datagram out,
boundaries preserved) and implements the PC side: forwarding datagrams
to the Bedrock server on localhost and sending replies back.

Design note: resource-pack delivery produces bursts; the queue toward
the ESP32 is kept shallow so RakNet keepalives are not starved behind
pack data (the same concern bedROPldn addresses by tuning its TAP
queue). Overflow drops the oldest queued datagram.
"""

from __future__ import annotations

import collections
import socket
import threading
try:
    from typing import Protocol
except ImportError:  # Python < 3.8
    try:
        from typing_extensions import Protocol  # type: ignore[assignment]
    except ImportError:
        Protocol = object  # type: ignore[assignment,misc]

from .constants import DEFAULT_PORT


class DatagramLink(Protocol):
    """Interface for the ESP32 side of the relay (USB, TBD framing)."""

    def send_datagram(self, data: bytes) -> None:
        """Send one UDP datagram toward the Switch client."""
        ...

    def recv_datagram(self, timeout: float | None = None) -> bytes | None:
        """Receive one UDP datagram from the Switch client, or None."""
        ...

    def close(self) -> None:
        ...


class BoundedDatagramQueue:
    """Thread-safe FIFO with a hard cap; oldest item drops on overflow."""

    def __init__(self, max_items: int = 128):
        if max_items <= 0:
            raise ValueError("max_items must be positive")
        self._max = max_items
        self._items: collections.deque[bytes] = collections.deque()
        self._cond = threading.Condition()
        self.dropped = 0

    def put(self, data: bytes) -> None:
        with self._cond:
            while len(self._items) >= self._max:
                self._items.popleft()
                self.dropped += 1
            self._items.append(data)
            self._cond.notify()

    def get(self, timeout: float | None = None) -> bytes | None:
        with self._cond:
            if not self._items:
                self._cond.wait(timeout)
            if self._items:
                return self._items.popleft()
            return None

    def __len__(self) -> int:
        with self._cond:
            return len(self._items)


class UdpRelay:
    """Forward datagrams between a DatagramLink and localhost BDS."""

    def __init__(
        self,
        link: DatagramLink,
        *,
        bds_host: str = "127.0.0.1",
        bds_port: int = DEFAULT_PORT,
        queue_size: int = 128,
    ):
        self.link = link
        self.bds_addr = (bds_host, bds_port)
        self.to_client = BoundedDatagramQueue(queue_size)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.settimeout(0.5)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # -- single-step helpers (unit-testable without threads) -----------

    def forward_to_bds(self, data: bytes) -> None:
        self._sock.sendto(data, self.bds_addr)

    def poll_from_bds(self) -> bytes | None:
        try:
            data, _ = self._sock.recvfrom(65535)
        except (socket.timeout, TimeoutError):
            return None
        self.to_client.put(data)
        return data

    # -- threaded operation ---------------------------------------------

    def start(self) -> None:
        self._stop.clear()
        for target in (self._pump_client_to_bds, self._pump_bds_to_client, self._pump_queue_to_link):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self, *, close_link: bool = True) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=2)
        self._threads.clear()
        self._sock.close()
        if close_link:
            self.link.close()

    def _pump_client_to_bds(self) -> None:
        while not self._stop.is_set():
            data = self.link.recv_datagram(timeout=0.5)
            if data:
                self.forward_to_bds(data)

    def _pump_bds_to_client(self) -> None:
        while not self._stop.is_set():
            self.poll_from_bds()

    def _pump_queue_to_link(self) -> None:
        while not self._stop.is_set():
            data = self.to_client.get(timeout=0.5)
            if data is not None:
                self.link.send_datagram(data)

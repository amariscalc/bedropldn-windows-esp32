import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))

from bedrop_host.raknet import (
    RAKNET_MAGIC,
    build_ping,
    parse_pong,
    query_server_info,
)


def make_pong(guid=987654321, motd=None):
    data = (
        bytes([0x1C])
        + struct.pack(">Q", 1234567890)
        + struct.pack(">Q", guid)
        + RAKNET_MAGIC
    )
    if motd is not None:
        raw = motd.encode()
        data += struct.pack(">H", len(raw)) + raw
    return data


class PingTest(unittest.TestCase):
    def test_ping_shape(self):
        ping = build_ping(timestamp_ms=42)
        self.assertEqual(ping[0], 0x01)
        self.assertEqual(struct.unpack_from(">Q", ping, 1)[0], 42)
        self.assertEqual(ping[9:25], RAKNET_MAGIC)
        self.assertEqual(len(ping), 33)


class ParsePongTest(unittest.TestCase):
    def test_full_motd(self):
        info = parse_pong(make_pong(motd="MCPE;My World;2225;1.26.62;1;8;"))
        self.assertEqual(info.guid, "987654321")
        self.assertEqual(info.name, "My World")
        self.assertEqual(info.protocol, 2225)
        self.assertEqual(info.version, "1.26.62")

    def test_bare_pong_uses_fallbacks(self):
        info = parse_pong(make_pong())
        self.assertEqual(info.guid, "987654321")
        self.assertEqual(info.protocol, 2225)
        self.assertEqual(info.version, "1.26.62")

    def test_rejects_garbage(self):
        with self.assertRaises(ValueError):
            parse_pong(b"\x00" * 40)
        with self.assertRaises(ValueError):
            parse_pong(b"\x1c\x00")


class QueryTimeoutTest(unittest.TestCase):
    def test_default_timeout_covers_bds_startup(self):
        # BDS on Windows took ~3s from process start to "Server
        # started." in the field; the query must wait well past that.
        import inspect

        default = inspect.signature(query_server_info).parameters[
            "timeout"].default
        self.assertGreaterEqual(default, 30.0)


if __name__ == "__main__":
    unittest.main()

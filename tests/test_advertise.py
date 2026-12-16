import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))

from bedrop_host.advertise import AdvertiseParams, build_advertise_data, parse_nsa_id


class ParseNsaIdTest(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_nsa_id("0123456789abcdef"), 0x0123456789ABCDEF)
        self.assertEqual(parse_nsa_id(" 0123456789ABCDEF "), 0x0123456789ABCDEF)

    def test_invalid(self):
        for bad in ("", "0123", "0123456789abcdef0", "zzzzzzzzzzzzzzzz", "0123456789abcdeg"):
            with self.assertRaises(ValueError):
                parse_nsa_id(bad)


class BuildAdvertiseDataTest(unittest.TestCase):
    def setUp(self):
        self.data = build_advertise_data(
            AdvertiseParams(
                host_nsa_id=0x0123456789ABCDEF,
                host_name="HostName",
                world_name="My World",
                game_version="1.26.62",
                raknet_guid="123456789",
                port=19132,
                protocol_version=2225,
            )
        )

    def test_length_is_240(self):
        self.assertEqual(len(self.data), 240)

    def test_header_and_nsa_id(self):
        zero, protocol, zero2 = struct.unpack_from("<HHI", self.data, 0)
        self.assertEqual((zero, protocol, zero2), (0, 2225, 0))
        (nsa_id,) = struct.unpack_from("<Q", self.data, 8)
        self.assertEqual(nsa_id, 0x0123456789ABCDEF)

    def test_text_fields(self):
        self.assertEqual(self.data[16:16 + 0x20].split(b"\x00")[0], b"HostName")
        self.assertEqual(self.data[48:48 + 0x40].split(b"\x00")[0], b"My World")
        self.assertEqual(self.data[112:112 + 0x0C].split(b"\x00")[0], b"1.26.62")
        self.assertEqual(self.data[124:124 + 0x20].split(b"\x00")[0], b"123456789")

    def test_port_and_players(self):
        port, game_type = struct.unpack_from("<HH", self.data, 156)
        self.assertEqual((port, game_type), (19132, 1))
        max_players, current = struct.unpack_from("<HH", self.data, 172)
        self.assertEqual((max_players, current), (8, 1))

    def test_member_list_defaults_to_host(self):
        members = struct.unpack_from("<8Q", self.data, 176)
        self.assertEqual(members[0], 0x0123456789ABCDEF)
        self.assertEqual(members[1:], (0,) * 7)

    def test_long_names_truncated_with_nul(self):
        data = build_advertise_data(
            AdvertiseParams(
                host_nsa_id=1,
                host_name="x" * 100,
                world_name="y" * 100,
                game_version="1.26.62",
                raknet_guid="1",
            )
        )
        self.assertEqual(len(data), 240)
        self.assertEqual(data[16 + 0x1F], 0)


if __name__ == "__main__":
    unittest.main()

import hashlib
import hmac
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))

from bedrop_host import esp_link, ldn_protocol as ldn
from bedrop_host.advertise import AdvertiseParams, build_advertise_data
from bedrop_host.constants import LOCAL_COMMUNICATION_ID, SCENE_ID
from bedrop_host.secrets import (
    LdnSecrets,
    SecretsError,
    assemble_secrets,
    parse_prod_keys,
)
from bedrop_host.session import ETH_P_OUI, LdnSession

AP_MAC = bytes.fromhex("aabbccddeeff")
STA_MAC = bytes.fromhex("112233445566")


def synthetic_secrets():
    return LdnSecrets(
        master_key_00=bytes(range(16)),
        aes_kek_generation_source=bytes(range(16, 32)),
        aes_key_generation_source=bytes(range(32, 48)),
        ldn_advertise_source=bytes(range(48, 64)),
        ldn_data_source=bytes(range(64, 80)),
        ldn_challenge_key=bytes(range(80, 112)),
    )


class FakeLink:
    def __init__(self):
        self.calls = []
        self._on_event = None

    def hello_info(self):
        self.calls.append(("hello_info",))
        return {"fw_version": "0.1.0-bedrop", "ap_mac": AP_MAC,
                "chip_model": 9}

    def ap_start(self, channel, ssid, host_ip):
        self.calls.append(("ap_start", channel, ssid, host_ip))
        return 0

    def ap_stop(self):
        self.calls.append(("ap_stop",))
        return 0

    def set_advertisement(self, frame, interval_ms):
        self.calls.append(("set_advertisement", frame, interval_ms))
        return 0

    def stop_advertisement(self):
        self.calls.append(("stop_advertisement",))
        return 0

    def set_data_key(self, key):
        self.calls.append(("set_data_key", key))
        return 0

    def set_promiscuous(self, enable, flags):
        self.calls.append(("set_promiscuous", enable, flags))
        return 0

    def eth_tx(self, frame):
        self.calls.append(("eth_tx", frame))
        return 0

    def set_peer_arp(self, ip, mac):
        self.calls.append(("set_peer_arp", ip, mac))
        return 0

    def get_stats(self):
        self.calls.append(("get_stats",))
        return {"adv_tx": 1234, "ap_running": 1}

    def names(self):
        return [c[0] for c in self.calls]


def make_session(**kw):
    adv = build_advertise_data(AdvertiseParams(
        host_nsa_id=0x0123456789ABCDEF, host_name="BedrockLDN",
        world_name="BedrockLDN World", game_version="1.26.62",
        raknet_guid="12345"))
    link = FakeLink()
    session = LdnSession(link, synthetic_secrets(), adv, **kw)
    return link, session


def build_auth_request(session, *, token=None, version=4,
                       local_comm_id=LOCAL_COMMUNICATION_ID,
                       plain=False):
    """Craft a client AuthRequest the way decode_auth_frame parses."""
    payload = bytearray(0x64)
    payload[0:8] = b"Kazuma\x00\x00"
    struct.pack_into(">H", payload, 0x20, 0)      # app_version
    payload[0x22] = ldn.PLATFORM_OUNCE
    if version >= 3:
        chal = bytearray(0x300)
        struct.pack_into("<Q", chal, 0x38,
                         session.challenge_token if token is None else token)
        struct.pack_into("<Q", chal, 0x40, 0x1122334455667788)  # nonce
        struct.pack_into("<Q", chal, 0x48, 0x99AABBCCDDEEFF00)  # device
        chal[0x50:0x60] = bytes(range(16))
        digest = hmac.new(session.kd.challenge_key, bytes(chal[0x30:]),
                          hashlib.sha256).digest()
        chal[0x04:0x24] = digest
        payload += chal
    header = bytearray(0x48)
    header[0] = version
    header[1] = len(payload) & 0xFF
    header[4] = (len(payload) >> 8) & 0xFF
    header[0x08:0x28] = ldn._session_info(
        local_comm_id, SCENE_ID, session.ssid_bytes, little_endian=True)
    header[0x28:0x38] = session.server_random
    header[0x38:0x48] = bytes(range(16, 32))  # client_random
    if plain:
        # Plain form: format=0, payload directly after header.
        header[5] = ldn.AUTH_FORMAT_PLAIN
        return (b"\x00\x22\xaa\x01\x02\x00" + bytes(header)
                + bytes(payload))
    # Protocol 3 form: format=1, AES-GCM tag after the header.
    header[5] = ldn.AUTH_FORMAT_AES_GCM
    auth_key = session.kd.derive_authentication_key(bytes(range(16, 32)))
    ciphertext, tag = ldn.aes_gcm_encrypt(
        auth_key, bytes(header[:12]), bytes(payload), aad=bytes(header))
    return (b"\x00\x22\xaa\x01\x02\x00" + bytes(header)
            + tag + ciphertext)


class SessionTest(unittest.TestCase):
    def test_start_drives_link(self):
        link, session = make_session()
        session.start()
        self.assertEqual(
            link.names(),
            ["hello_info", "ap_start", "set_advertisement",
             "set_data_key", "set_promiscuous"])
        _name, channel, ssid, host_ip = link.calls[1]
        self.assertEqual(channel, 6)
        self.assertEqual(len(ssid), 32)  # hex SSID material
        self.assertEqual(host_ip[0], 169)
        session.stop()
        self.assertIn("stop_advertisement", link.names())
        self.assertIn("ap_stop", link.names())

    def test_advertisement_roundtrip(self):
        link, session = make_session()
        session.start(enable_join=False)
        frame = [c for c in link.calls
                 if c[0] == "set_advertisement"][0][1]
        body = frame[24:]  # 802.11 management header
        decoded = ldn.decode_advertisement_action_gcm(session.kd, body)
        self.assertEqual(decoded["local_comm_id"], LOCAL_COMMUNICATION_ID)
        self.assertEqual(decoded["scene_id"], SCENE_ID)
        self.assertEqual(decoded["version"], 4)
        plain = decoded["plaintext"]
        # V2 layout: 40-byte header + 1 connected participant (48)
        # + app-data size (2) + application data.
        self.assertEqual(len(plain), 40 + 48 + 2 + 240)
        self.assertEqual(plain[0x18], ldn.SECURITY_MODE_PROD)
        app_len = struct.unpack_from(">H", plain, 40 + 48)[0]
        self.assertEqual(app_len, 240)
        self.assertEqual(plain[40 + 48 + 2:], session.advertise_data)
        session.stop()

    def test_auth_success_authorizes_station(self):
        authed = []
        link, session = make_session(
            on_station_authenticated=lambda ip, mac, user:
            authed.append((ip, mac, user)))
        session.start()
        session.handle_event(
            esp_link.EVT_STA_CONNECTED, STA_MAC + bytes((1,)))
        body = build_auth_request(session)
        eth = AP_MAC + STA_MAC + struct.pack(">H", ETH_P_OUI) + body
        session.handle_event(esp_link.EVT_ETH_RX, eth)
        self.assertIn(STA_MAC, session.authed_macs)
        self.assertEqual(len(authed), 1)
        self.assertEqual(authed[0][1], STA_MAC)
        self.assertEqual(authed[0][2], "Kazuma")
        self.assertIn("set_peer_arp", link.names())
        # AuthResponse went out with success status.
        tx = [c[1] for c in link.calls if c[0] == "eth_tx"]
        resp = ldn.decode_auth_frame(tx[0][14:], session.kd)
        self.assertTrue(resp.is_response)
        self.assertEqual(resp.status_code, ldn.AUTH_SUCCESS)
        self.assertEqual(resp.local_comm_id, LOCAL_COMMUNICATION_ID)
        session.stop()

    def _auth_eth(self, session):
        body = build_auth_request(session)
        return AP_MAC + STA_MAC + struct.pack(">H", ETH_P_OUI) + body

    def test_auth_response_sent_before_blocking_registration(self):
        # Field bug 2026-12-16 (auth_format=1, frame_len=962):
        # set_peer_arp + set_advertisement before the response,
        # each ACK delayed by the serial read timeout, pushed
        # the AuthResponse to ~560 ms; console retried at
        # 700 ms and deauthed (2203-0066). Participant is
        # registered in memory first, but the response eth_tx
        # must precede every blocking registration command.
        link, session = make_session()
        session.start()
        session.handle_event(
            esp_link.EVT_STA_CONNECTED, STA_MAC + bytes((1,)))
        link.calls.clear()
        session.handle_event(esp_link.EVT_ETH_RX, self._auth_eth(session))
        names = link.names()
        self.assertLess(names.index("eth_tx"),
                        names.index("set_peer_arp"))
        self.assertLess(names.index("eth_tx"),
                        names.index("set_advertisement"))
        self.assertTrue(session.participants[1].connected)
        self.assertEqual(session.participants[1].mac_address, STA_MAC)
        session.stop()

    def test_auth_response_resent_once_after_300ms(self):
        # NX2 field-proven: one resend covers a dropped first
        # frame without waiting for the 700 ms console retry.
        import time as _time
        link, session = make_session()
        session.start()
        session.handle_event(
            esp_link.EVT_STA_CONNECTED, STA_MAC + bytes((1,)))
        link.calls.clear()
        session.handle_event(esp_link.EVT_ETH_RX, self._auth_eth(session))
        _time.sleep(0.45)
        tx = [c[1] for c in link.calls if c[0] == "eth_tx"]
        auth_tx = [f for f in tx
                   if struct.unpack(">H", f[12:14])[0] == ETH_P_OUI]
        self.assertEqual(len(auth_tx), 2)
        self.assertEqual(auth_tx[0], auth_tx[1])
        session.stop()

    def test_auth_retry_after_recent_removal_answered(self):
        # Disconnect events jump the queue; a retry queued
        # before deauth must not be ignored as non-associated.
        link, session = make_session()
        session.start()
        session.handle_event(
            esp_link.EVT_STA_CONNECTED, STA_MAC + bytes((1,)))
        session.handle_event(esp_link.EVT_ETH_RX, self._auth_eth(session))
        session.handle_event(
            esp_link.EVT_STA_DISCONNECTED, STA_MAC + b"\x03\x00")
        self.assertNotIn(STA_MAC, session.authed_macs)
        import time as _time
        _time.sleep(0.2)
        session.handle_event(esp_link.EVT_ETH_RX, self._auth_eth(session))
        self.assertIn(STA_MAC, session.authed_macs)
        session.stop()

    def test_auth_retry_answered_but_not_recounted(self):
        link, session = make_session()
        session.start()
        session.handle_event(
            esp_link.EVT_STA_CONNECTED, STA_MAC + bytes((1,)))
        session.handle_event(esp_link.EVT_ETH_RX, self._auth_eth(session))
        # Console retry (identical frame, >150 ms later) must be
        # answered, not deduped away, but not re-authorized.
        import time as _time
        _time.sleep(0.2)
        session.handle_event(esp_link.EVT_ETH_RX, self._auth_eth(session))
        self.assertEqual(session.stats["auth_req"], 2)
        self.assertEqual(session.stats["auth_ok"], 1)
        tx = [c[1] for c in link.calls if c[0] == "eth_tx"]
        auth_tx = [f for f in tx
                   if struct.unpack(">H", f[12:14])[0] == ETH_P_OUI]
        self.assertGreaterEqual(len(auth_tx), 2)
        session.stop()

    def test_auth_from_non_associated_ignored(self):
        # After deauth, queued AuthRequests must not be answered
        # or re-authorized (eth_tx NOT_ASSOC loop in field log).
        link, session = make_session()
        session.start()
        session.handle_event(esp_link.EVT_ETH_RX, self._auth_eth(session))
        self.assertNotIn(STA_MAC, session.authed_macs)
        self.assertEqual(session.stats["auth_ok"], 0)
        self.assertNotIn("eth_tx", link.names())
        session.stop()

    def test_plain_auth_request_answered_plain(self):
        # Field log 2026-12-16: console AuthRequest frame was
        # 1016 bytes (plain form, no GCM tag) but the host
        # answered AES-GCM; console retried every 700 ms and
        # deauthed (2203-0066). Mirror the request format.
        link, session = make_session()
        session.start()
        session.handle_event(
            esp_link.EVT_STA_CONNECTED, STA_MAC + bytes((1,)))
        body = build_auth_request(session, plain=True)
        self.assertEqual(ldn.decode_auth_frame(body).auth_format,
                         ldn.AUTH_FORMAT_PLAIN)
        eth = AP_MAC + STA_MAC + struct.pack(">H", ETH_P_OUI) + body
        session.handle_event(esp_link.EVT_ETH_RX, eth)
        self.assertIn(STA_MAC, session.authed_macs)
        tx = [c[1] for c in link.calls if c[0] == "eth_tx"]
        auth_tx = [f for f in tx
                   if struct.unpack(">H", f[12:14])[0] == ETH_P_OUI]
        self.assertGreaterEqual(len(auth_tx), 1)
        # Ethernet 14 + OUI header 6 + auth header 0x48 +
        # payload 0x184, no GCM tag.
        self.assertEqual(len(auth_tx[0]), 14 + 6 + 0x48 + 0x184)
        resp = ldn.decode_auth_frame(auth_tx[0][14:])
        self.assertEqual(resp.auth_format, ldn.AUTH_FORMAT_PLAIN)
        self.assertTrue(resp.is_response)
        self.assertEqual(resp.status_code, ldn.AUTH_SUCCESS)
        self.assertEqual(resp.platform, ldn.PLATFORM_OUNCE)
        self.assertEqual(len(resp.challenge), 0x100)
        session.stop()

    def test_auth_wrong_token_rejected(self):
        link, session = make_session()
        session.start()
        session.handle_event(
            esp_link.EVT_STA_CONNECTED, STA_MAC + bytes((1,)))
        body = build_auth_request(session, token=0xDEAD)
        eth = AP_MAC + STA_MAC + struct.pack(">H", ETH_P_OUI) + body
        session.handle_event(esp_link.EVT_ETH_RX, eth)
        self.assertNotIn(STA_MAC, session.authed_macs)
        tx = [c[1] for c in link.calls if c[0] == "eth_tx"]
        resp = ldn.decode_auth_frame(tx[0][14:], session.kd)
        self.assertEqual(resp.status_code, ldn.AUTH_CHALLENGE_FAILURE)
        session.stop()

    def test_auth_wrong_title_rejected(self):
        link, session = make_session()
        session.start()
        session.handle_event(
            esp_link.EVT_STA_CONNECTED, STA_MAC + bytes((1,)))
        body = build_auth_request(session, local_comm_id=0x0100000000001000)
        eth = AP_MAC + STA_MAC + struct.pack(">H", ETH_P_OUI) + body
        session.handle_event(esp_link.EVT_ETH_RX, eth)
        self.assertNotIn(STA_MAC, session.authed_macs)
        session.stop()

    def test_station_leave_updates_participants(self):
        left = []
        link, session = make_session(
            on_station_left=lambda mac: left.append(mac))
        session.start()
        session.handle_event(
            esp_link.EVT_STA_CONNECTED, STA_MAC + bytes((1,)))
        body = build_auth_request(session)
        eth = AP_MAC + STA_MAC + struct.pack(">H", ETH_P_OUI) + body
        session.handle_event(esp_link.EVT_ETH_RX, eth)
        session.handle_event(esp_link.EVT_STA_DISCONNECTED, STA_MAC)
        self.assertEqual(left, [STA_MAC])
        self.assertFalse(session.participants[1].connected)
        session.stop()


    def test_stats_counters(self):
        link, session = make_session()
        session.start()
        self.assertEqual(session.stats["adv_set"], 1)
        session.handle_event(
            esp_link.EVT_STA_CONNECTED, STA_MAC + bytes((1,)))
        body = build_auth_request(session)
        eth = AP_MAC + STA_MAC + struct.pack(">H", ETH_P_OUI) + body
        session.handle_event(esp_link.EVT_ETH_RX, eth)
        self.assertEqual(session.stats["sta_connected"], 1)
        self.assertEqual(session.stats["eth_rx_88b7"], 1)
        self.assertEqual(session.stats["auth_req"], 1)
        self.assertEqual(session.stats["auth_ok"], 1)
        self.assertIn("auth_ok=1", session.stats_line())
        session.stop()

    def test_advertisement_selfcheck_and_fw_stats_poll(self):
        link, session = make_session()
        session.start()
        self.assertEqual(session.stats["adv_selfcheck_ok"], 1)
        self.assertEqual(session.stats["adv_selfcheck_fail"], 0)
        # 24 hdr + 12 prefix + 40 header + 16 tag + 330 plaintext
        self.assertEqual(session.stats["adv_frame_len"], 422)
        session._poll_firmware_stats()
        self.assertEqual(session.stats["adv_tx"], 1234)
        self.assertEqual(session.stats["ap_running"], 1)
        self.assertIn("adv_tx=1234", session.stats_line())
        session.stop()

    def test_advertisement_bssid_broadcast_and_seq_advances(self):
        # Reference LDN ActionFrame: addr1 and addr3 (BSSID) are
        # broadcast, addr2 is the host; sequence id increments on
        # every advertisement sent.
        link, session = make_session()
        session.start()
        frames = [c[1] for c in link.calls
                  if c[0] == "set_advertisement"]
        self.assertEqual(len(frames), 1)
        frame = frames[0]
        self.assertEqual(frame[4:10], b"\xff" * 6)
        self.assertEqual(frame[10:16], AP_MAC)
        self.assertEqual(frame[16:22], b"\xff" * 6)
        seq1 = struct.unpack_from("<H", frame, 22)[0] >> 4
        session._send_advertisement()
        frames = [c[1] for c in link.calls
                  if c[0] == "set_advertisement"]
        seq2 = struct.unpack_from("<H", frames[-1], 22)[0] >> 4
        self.assertEqual(seq2, (seq1 + 1) & 0xFFF)
        session.stop()

    def test_auth_response_format_byte_is_gcm_1(self):
        # Reference LDN: AUTH_FORMAT_PLAIN=0, AUTH_FORMAT_AES_GCM=1.
        self.assertEqual(ldn.AUTH_FORMAT_PLAIN, 0)
        self.assertEqual(ldn.AUTH_FORMAT_AES_GCM, 1)
        link, session = make_session()
        session.start()
        session.handle_event(
            esp_link.EVT_STA_CONNECTED, STA_MAC + bytes((1,)))
        body = build_auth_request(session)
        # Request format byte (header offset 5 after 6-byte prefix).
        self.assertEqual(body[6 + 5], 1)
        eth = AP_MAC + STA_MAC + struct.pack(">H", ETH_P_OUI) + body
        session.handle_event(esp_link.EVT_ETH_RX, eth)
        responses = [c[1] for c in link.calls if c[0] == "eth_tx"]
        self.assertTrue(responses)
        resp = responses[0][14:]
        self.assertEqual(resp[6 + 5], 1)
        session.stop()


class SecretsTest(unittest.TestCase):
    PROD_KEYS = "\n".join([
        "# synthetic",
        "master_key_00 = " + "00" * 16,
        "aes_kek_generation_source = " + "11" * 16,
        "aes_key_generation_source = " + "22" * 16,
        "unrelated_key = " + "ff" * 16,
    ])

    def test_parse_prod_keys(self):
        fields = parse_prod_keys(self.PROD_KEYS)
        self.assertEqual(set(fields), {
            "master_key_00", "aes_kek_generation_source",
            "aes_key_generation_source"})
        self.assertEqual(fields["master_key_00"], bytes(16))

    def test_parse_missing_field(self):
        with self.assertRaises(SecretsError):
            parse_prod_keys("master_key_00 = " + "00" * 16)

    # Synthetic stand-in for the installed ldn package source:
    # same structure, dummy constant values.
    FAKE_LDN_SOURCE = "\n".join([
        "CHALLENGE_KEY = bytes.fromhex(\"" + "aa" * 32 + "\")",
        "class KeyDerivation:",
        "    def derive_data_key(self, server_random, password):",
        "        source = bytes.fromhex(\"" + "bb" * 16 + "\")",
        "        return source",
        "    def derive_advertise_key(self, data):",
        "        source = bytes.fromhex(\"" + "cc" * 16 + "\")",
        "        return source",
    ])

    def test_assemble_with_injected_extracted(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "prod.keys"
            path.write_text(self.PROD_KEYS)
            secrets = assemble_secrets(path, extracted={
                "ldn_advertise_source": bytes(16),
                "ldn_data_source": bytes(16),
                "ldn_challenge_key": bytes(32),
            })
            self.assertEqual(secrets.master_key_00, bytes(16))
            self.assertIsNone(secrets.master_key_12)

    def test_extract_from_ldn_package_source(self):
        import tempfile
        from bedrop_host.secrets import (
            extract_ldn_fields, parse_ldn_package_source)
        fields = parse_ldn_package_source(self.FAKE_LDN_SOURCE)
        self.assertEqual(fields["ldn_challenge_key"], bytes.fromhex("aa" * 32))
        self.assertEqual(fields["ldn_data_source"], bytes.fromhex("bb" * 16))
        self.assertEqual(fields["ldn_advertise_source"],
                         bytes.fromhex("cc" * 16))
        with tempfile.TemporaryDirectory() as td:
            init = Path(td) / "__init__.py"
            init.write_text(self.FAKE_LDN_SOURCE)
            self.assertEqual(
                extract_ldn_fields(ldn_init_path=init), fields)
            keys = Path(td) / "prod.keys"
            keys.write_text(self.PROD_KEYS + "\nmaster_key_12 = " + "33" * 16)
            secrets = assemble_secrets(keys, ldn_init_path=init)
            self.assertEqual(secrets.master_key_12, bytes.fromhex("33" * 16))
            self.assertEqual(secrets.ldn_data_source,
                             bytes.fromhex("bb" * 16))

    def test_extract_ldn_source_with_type_alias(self):
        # ldn 0.0.22 uses PEP 695 type statements (Python 3.12+);
        # parsing must not fail on older Pythons (ESP-IDF venv).
        from bedrop_host.secrets import (
            _strip_type_aliases, parse_ldn_package_source)
        source = "\n".join([
            "type EventType = int | str",
            "type Pair[T] = tuple[T,",
            "                   T]",
            "CHALLENGE_KEY = bytes.fromhex(",
            "    \"" + "aa" * 32 + "\"",
            ")",
            "class KeyDerivation:",
            "    def derive_data_key(self, server_random, password):",
            "        source = bytes.fromhex(\"" + "bb" * 16 + "\")",
            "        return source",
            "    def derive_advertise_key(self, data):",
            "        source = bytes.fromhex(\"" + "cc" * 16 + "\")",
            "        return source",
        ])
        stripped = _strip_type_aliases(source)
        self.assertNotIn("type EventType", stripped)
        self.assertNotIn("type Pair", stripped)
        fields = parse_ldn_package_source(source)
        self.assertEqual(fields["ldn_challenge_key"],
                         bytes.fromhex("aa" * 32))
        self.assertEqual(fields["ldn_data_source"],
                         bytes.fromhex("bb" * 16))
        self.assertEqual(fields["ldn_advertise_source"],
                         bytes.fromhex("cc" * 16))

    def test_extract_ldn_source_regex_fallback(self):
        # Even if ast.parse fails for other syntax reasons, the
        # known constant shapes are still extracted.
        from bedrop_host.secrets import parse_ldn_package_source
        source = "\n".join([
            "def broken(:",
            "CHALLENGE_KEY = bytes.fromhex(\"" + "aa" * 32 + "\")",
            "class KeyDerivation:",
            "    def derive_data_key(self, server_random, password):",
            "        source = bytes.fromhex(\"" + "bb" * 16 + "\")",
            "    def derive_advertise_key(self, data):",
            "        source = bytes.fromhex(\"" + "cc" * 16 + "\")",
        ])
        fields = parse_ldn_package_source(source)
        self.assertEqual(fields["ldn_challenge_key"],
                         bytes.fromhex("aa" * 32))
        self.assertEqual(fields["ldn_data_source"],
                         bytes.fromhex("bb" * 16))
        self.assertEqual(fields["ldn_advertise_source"],
                         bytes.fromhex("cc" * 16))

    def test_extract_bad_ldn_source(self):
        from bedrop_host.secrets import parse_ldn_package_source
        with self.assertRaises(SecretsError):
            parse_ldn_package_source("x = 1\n")

    def test_secrets_repr_hides_values(self):
        self.assertNotIn("\\\\x", repr(synthetic_secrets()))


if __name__ == "__main__":
    unittest.main()

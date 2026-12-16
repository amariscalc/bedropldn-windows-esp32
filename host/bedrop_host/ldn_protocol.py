"""Self-written LDN protocol helpers (advertisement / auth / keys).

Copied from kazuma's own NX2 host code
(nx2-windows-esp32/host/nx2esp/ldn_protocol.py), which was written
from the public LDN wire-format descriptions (NintendoClients Wiki
"LDN Protocol" and Switchbrew "LDN services"). It contains no
PC_SERVER code and no key constants: key derivation operates on
secret material extracted by the user (see secrets.py for what is
still missing).

Scope: key derivation from already-extracted secret material,
advertisement encoding/decoding, 0x88B7 authentication and challenge
frames, disconnect frames, ARP helpers, and CCMP data-frame
pack/unpack for promiscuous capture.
"""

from __future__ import annotations

import hashlib
import hmac
import socket
import struct
from dataclasses import dataclass, field

# --- protocol constants (functional wire-format facts) -------------------

ACCEPT_ALL = 0
PLATFORM_NX = 0
PLATFORM_OUNCE = 1
SECURITY_MODE_PROD = 1
QLAUNCH_LOCAL_COMM_ID = 0x0100000000001000
LCS_SCENE_ID = 1

AUTH_SUCCESS = 0
AUTH_PARTICIPATION_DENIED = 1
AUTH_MALFORMED_REQUEST = 2
AUTH_INVALID_VERSION = 4
AUTH_UNEXPECTED_REQUEST = 5
AUTH_CHALLENGE_FAILURE = 6

DISCONNECT_NETWORK_DESTROYED = 3
DISCONNECT_NETWORK_DESTROYED_FORCEFULLY = 4
DISCONNECT_STATION_REJECTED = 5

_NINTENDO_OUI = b"\x00\x22\xaa"
_ADVERTISEMENT_SIZE = 0x500
_APPLICATION_DATA_MAX = 384
_AUTH_REQUEST_PAYLOAD_SIZE = 0x64
_AUTH_RESPONSE_PAYLOAD_SIZE = 0x84
_CHALLENGE_REQUEST_SIZE = 0x300
_CHALLENGE_RESPONSE_SIZE = 0x100


# --- AES-128 block cipher -------------------------------------------------
#
# A small self-contained implementation is used instead of importing
# ``cryptography`` so the built-in LDN path has no extra dependency
# and can be unit-tested anywhere.  Only single-block encrypt/decrypt
# is needed: key derivation uses ECB decryption of individual blocks,
# advertisements use CTR mode, and CCMP uses AES-CCM.  Throughput is
# irrelevant here (advertisements are ~1.3 KiB and only rebuilt on
# state changes; CCMP unpacking handles small captured frames).

def _gf_mul(a: int, b: int) -> int:
    result = 0
    while b:
        if b & 1:
            result ^= a
        a = ((a << 1) ^ (0x1B if a & 0x80 else 0)) & 0xFF
        b >>= 1
    return result


def _gf_pow(a: int, exponent: int) -> int:
    result = 1
    while exponent:
        if exponent & 1:
            result = _gf_mul(result, a)
        a = _gf_mul(a, a)
        exponent >>= 1
    return result


def _build_sboxes() -> tuple[list[int], list[int]]:
    sbox = []
    for value in range(256):
        inverse = 0 if value == 0 else _gf_pow(value, 254)
        substituted = inverse
        for shift in (1, 2, 3, 4):
            substituted ^= ((inverse << shift) | (inverse >> (8 - shift))) & 0xFF
        sbox.append((substituted ^ 0x63) & 0xFF)
    inverse_sbox = [0] * 256
    for value, substituted in enumerate(sbox):
        inverse_sbox[substituted] = value
    return sbox, inverse_sbox


_SBOX, _INV_SBOX = _build_sboxes()
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _expand_key(key: bytes) -> list[list[int]]:
    if len(key) != 16:
        raise ValueError("AES-128 key must be 16 bytes")
    words = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for index in range(4, 44):
        temp = list(words[index - 1])
        if index % 4 == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[byte] for byte in temp]
            temp[0] ^= _RCON[index // 4 - 1]
        words.append([words[index - 4][i] ^ temp[i] for i in range(4)])
    round_keys = []
    for round_index in range(11):
        round_key = [0] * 16
        for column in range(4):
            word = words[round_index * 4 + column]
            for row in range(4):
                round_key[row + 4 * column] = word[row]
        round_keys.append(round_key)
    return round_keys


def _add_round_key(state: list[int], round_key: list[int]) -> None:
    for index in range(16):
        state[index] ^= round_key[index]


def _shift_rows(state: list[int]) -> list[int]:
    return [
        state[row + 4 * ((column + row) % 4)]
        for column in range(4)
        for row in range(4)
    ]


def _inverse_shift_rows(state: list[int]) -> list[int]:
    return [
        state[row + 4 * ((column - row) % 4)]
        for column in range(4)
        for row in range(4)
    ]


def _mix_columns(state: list[int]) -> list[int]:
    mixed = [0] * 16
    for column in range(4):
        offset = 4 * column
        a, b, c, d = state[offset:offset + 4]
        mixed[offset] = _gf_mul(a, 2) ^ _gf_mul(b, 3) ^ c ^ d
        mixed[offset + 1] = a ^ _gf_mul(b, 2) ^ _gf_mul(c, 3) ^ d
        mixed[offset + 2] = a ^ b ^ _gf_mul(c, 2) ^ _gf_mul(d, 3)
        mixed[offset + 3] = _gf_mul(a, 3) ^ b ^ c ^ _gf_mul(d, 2)
    return mixed


def _inverse_mix_columns(state: list[int]) -> list[int]:
    mixed = [0] * 16
    for column in range(4):
        offset = 4 * column
        a, b, c, d = state[offset:offset + 4]
        mixed[offset] = (
            _gf_mul(a, 14) ^ _gf_mul(b, 11) ^ _gf_mul(c, 13) ^ _gf_mul(d, 9)
        )
        mixed[offset + 1] = (
            _gf_mul(a, 9) ^ _gf_mul(b, 14) ^ _gf_mul(c, 11) ^ _gf_mul(d, 13)
        )
        mixed[offset + 2] = (
            _gf_mul(a, 13) ^ _gf_mul(b, 9) ^ _gf_mul(c, 14) ^ _gf_mul(d, 11)
        )
        mixed[offset + 3] = (
            _gf_mul(a, 11) ^ _gf_mul(b, 13) ^ _gf_mul(c, 9) ^ _gf_mul(d, 14)
        )
    return mixed


def aes128_encrypt_block(key: bytes, block: bytes) -> bytes:
    if len(block) != 16:
        raise ValueError("AES block must be 16 bytes")
    round_keys = _expand_key(key)
    state = list(block)
    _add_round_key(state, round_keys[0])
    for round_index in range(1, 10):
        state = [_SBOX[byte] for byte in state]
        state = _shift_rows(state)
        state = _mix_columns(state)
        _add_round_key(state, round_keys[round_index])
    state = [_SBOX[byte] for byte in state]
    state = _shift_rows(state)
    _add_round_key(state, round_keys[10])
    return bytes(state)


def aes128_decrypt_block(key: bytes, block: bytes) -> bytes:
    if len(block) != 16:
        raise ValueError("AES block must be 16 bytes")
    round_keys = _expand_key(key)
    state = list(block)
    _add_round_key(state, round_keys[10])
    for round_index in range(9, 0, -1):
        state = _inverse_shift_rows(state)
        state = [_INV_SBOX[byte] for byte in state]
        _add_round_key(state, round_keys[round_index])
        state = _inverse_mix_columns(state)
    state = _inverse_shift_rows(state)
    state = [_INV_SBOX[byte] for byte in state]
    _add_round_key(state, round_keys[0])
    return bytes(state)


def _aes_ctr_crypt(key: bytes, initial_counter: bytes, data: bytes) -> bytes:
    if len(initial_counter) != 16:
        raise ValueError("AES-CTR initial counter must be 16 bytes")
    counter = int.from_bytes(initial_counter, "big")
    output = bytearray()
    for offset in range(0, len(data), 16):
        keystream = aes128_encrypt_block(
            key, counter.to_bytes(16, "big"))
        chunk = data[offset:offset + 16]
        output.extend(a ^ b for a, b in zip(chunk, keystream))
        counter = (counter + 1) & ((1 << 128) - 1)
    return bytes(output)


def _ghash(h: bytes, data: bytes) -> bytes:
    """GHASH over data (multiple of 16 bytes) with hash subkey h."""
    h_int = int.from_bytes(h, "big")
    y = 0
    for offset in range(0, len(data), 16):
        y ^= int.from_bytes(data[offset:offset + 16], "big")
        # Multiply in GF(2^128) with the GCM polynomial.
        z = 0
        v = h_int
        for i in range(128):
            if (y >> (127 - i)) & 1:
                z ^= v
            if v & 1:
                v = (v >> 1) ^ 0xE1000000000000000000000000000000
            else:
                v >>= 1
        y = z
    return y.to_bytes(16, "big")


def _pad16(data: bytes) -> bytes:
    return data + b"\x00" * (-len(data) % 16)


def aes_gcm_encrypt(key: bytes, nonce: bytes, plaintext: bytes,
                    aad: bytes = b"") -> tuple[bytes, bytes]:
    """AES-128-GCM encrypt; returns (ciphertext, 16-byte tag)."""
    if len(nonce) != 12:
        raise ValueError("GCM nonce must be 12 bytes")
    h = aes128_encrypt_block(key, b"\x00" * 16)
    j0 = nonce + b"\x00\x00\x00\x01"
    counter = int.from_bytes(nonce + b"\x00\x00\x00\x02", "big")
    ciphertext = bytearray()
    for offset in range(0, len(plaintext), 16):
        keystream = aes128_encrypt_block(
            key, counter.to_bytes(16, "big"))
        chunk = plaintext[offset:offset + 16]
        ciphertext.extend(a ^ b for a, b in zip(chunk, keystream))
        counter = (counter + 1) & ((1 << 128) - 1)
    lengths = struct.pack(">QQ", len(aad) * 8, len(plaintext) * 8)
    s = _ghash(h, _pad16(aad) + _pad16(bytes(ciphertext)) + lengths)
    tag = bytes(a ^ b for a, b in zip(
        s, aes128_encrypt_block(key, j0)))
    return bytes(ciphertext), tag


def aes_gcm_decrypt(key: bytes, nonce: bytes, ciphertext: bytes,
                    tag: bytes, aad: bytes = b"") -> bytes:
    """AES-128-GCM decrypt; raises ValueError on tag mismatch."""
    if len(tag) != 16:
        raise ValueError("GCM tag must be 16 bytes")
    h = aes128_encrypt_block(key, b"\x00" * 16)
    j0 = nonce + b"\x00\x00\x00\x01"
    lengths = struct.pack(">QQ", len(aad) * 8, len(ciphertext) * 8)
    s = _ghash(h, _pad16(aad) + _pad16(ciphertext) + lengths)
    expected = bytes(a ^ b for a, b in zip(
        s, aes128_encrypt_block(key, j0)))
    if not hmac.compare_digest(expected, tag):
        raise ValueError("AES-GCM tag mismatch")
    counter = int.from_bytes(nonce + b"\x00\x00\x00\x02", "big")
    plaintext = bytearray()
    for offset in range(0, len(ciphertext), 16):
        keystream = aes128_encrypt_block(
            key, counter.to_bytes(16, "big"))
        chunk = ciphertext[offset:offset + 16]
        plaintext.extend(a ^ b for a, b in zip(chunk, keystream))
        counter = (counter + 1) & ((1 << 128) - 1)
    return bytes(plaintext)


# --- key derivation --------------------------------------------------------

def _secret_field(secrets_obj, name: str, size: int) -> bytes:
    value = getattr(secrets_obj, name, None)
    if not isinstance(value, (bytes, bytearray)) or len(value) != size:
        raise ValueError(
            f"secret material field {name} must be {size} bytes")
    return bytes(value)


class LdnKeyDerivation:
    """Derive LDN advertisement/data keys from extracted material.

    The procedure is the public LDN one: decrypt the AES KEK
    generation source with master key generation 0, decrypt the
    per-purpose input key with the result, decrypt the AES key
    generation source with that, and finally decrypt the first half
    of SHA-256(input buffer) with the result.  The input keys and
    generation sources come from the user's own extracted material;
    no key constants are embedded in this module.
    """

    def __init__(self, secrets_obj, protocol: int = 3) -> None:
        self._protocol = protocol
        self._master_key_00 = _secret_field(
            secrets_obj, "master_key_00", 16)
        master_key_12 = getattr(secrets_obj, "master_key_12", None)
        self._master_key_12 = (
            bytes(master_key_12) if master_key_12 is not None else None)
        self._aes_kek_generation_source = _secret_field(
            secrets_obj, "aes_kek_generation_source", 16)
        self._aes_key_generation_source = _secret_field(
            secrets_obj, "aes_key_generation_source", 16)
        self._advertise_source = _secret_field(
            secrets_obj, "ldn_advertise_source", 16)
        self._data_source = _secret_field(
            secrets_obj, "ldn_data_source", 16)
        self.challenge_key = _secret_field(
            secrets_obj, "ldn_challenge_key", 32)

    def _master_key(self) -> bytes:
        # Protocol 3 (Switch 2) selects master_key_12 in the
        # reference LDN implementation (kinnay/LDN); protocol 1
        # selects master_key_00. Fall back to master_key_00 when
        # master_key_12 was not supplied. Unverified on hardware.
        if self._protocol == 3 and self._master_key_12 is not None:
            return self._master_key_12
        return self._master_key_00

    def _derive(self, input_key: bytes, input_buffer: bytes) -> bytes:
        kek = aes128_decrypt_block(
            self._master_key(), self._aes_kek_generation_source)
        unwrapped_input = aes128_decrypt_block(kek, input_key)
        key_generation_key = aes128_decrypt_block(
            unwrapped_input, self._aes_key_generation_source)
        digest_prefix = hashlib.sha256(input_buffer).digest()[:16]
        return aes128_decrypt_block(key_generation_key, digest_prefix)

    def derive_advertise_key(self, session_info: bytes) -> bytes:
        if len(session_info) != 32:
            raise ValueError("session info must be 32 bytes")
        return self._derive(self._advertise_source, session_info)

    def derive_data_key(self, server_random: bytes,
                        passphrase: bytes) -> bytes:
        if len(server_random) != 16:
            raise ValueError("server_random must be 16 bytes")
        if not isinstance(passphrase, (bytes, bytearray)):
            raise ValueError("passphrase must be bytes")
        return self._derive(
            self._data_source, server_random + bytes(passphrase))

    def derive_authentication_key(self, client_random: bytes) -> bytes:
        """Protocol 3 auth frames: same input key as data frames,
        input buffer is the client random (reference LDN impl)."""
        if len(client_random) != 16:
            raise ValueError("client_random must be 16 bytes")
        return self._derive(self._data_source, client_random)


# --- participants and advertisements ---------------------------------------

@dataclass
class ParticipantInfo:
    ip_address: str | bytes = "0.0.0.0"
    mac_address: bytes = b"\x00" * 6
    connected: bool = False
    name: bytes | str = b""
    app_version: int = 0
    platform: int = PLATFORM_NX

    def encode(self) -> bytes:
        if isinstance(self.ip_address, str):
            ip_bytes = socket.inet_aton(self.ip_address)
        else:
            ip_bytes = bytes(self.ip_address)
            if len(ip_bytes) != 4:
                raise ValueError("participant IP address must be 4 bytes")
        mac = bytes(self.mac_address)
        if len(mac) != 6:
            raise ValueError("participant MAC address must be 6 bytes")
        name = (
            self.name.encode("utf-8")
            if isinstance(self.name, str)
            else bytes(self.name)
        )
        entry = bytearray(56)
        entry[0:4] = ip_bytes
        entry[4:10] = mac
        entry[10] = 1 if self.connected else 0
        entry[11] = self.platform & 0xFF
        entry[12:44] = name[:32].ljust(32, b"\x00")
        struct.pack_into(">H", entry, 44, self.app_version & 0xFFFF)
        return bytes(entry)


def encode_advertisement_info_v1(
    *,
    server_random: bytes,
    security_mode: int,
    accept_policy: int,
    band: int,
    channel: int,
    max_participants: int,
    num_participants: int,
    participants,
    application_data: bytes,
    challenge: int,
) -> bytes:
    """Build the 0x500-byte plaintext advertisement data block."""
    if len(server_random) != 16:
        raise ValueError("server_random must be 16 bytes")
    if len(application_data) > _APPLICATION_DATA_MAX:
        raise ValueError("application_data exceeds 384 bytes")
    participants = list(participants)
    if len(participants) > 8:
        raise ValueError("at most 8 participants fit in an advertisement")

    data = bytearray(_ADVERTISEMENT_SIZE)
    data[0:16] = server_random
    struct.pack_into(">H", data, 0x10, security_mode & 0xFFFF)
    data[0x12] = accept_policy & 0xFF
    struct.pack_into(
        ">H", data, 0x14, ((band & 0x3F) << 10) | (channel & 0x03FF))
    data[0x16] = max_participants & 0xFF
    data[0x17] = num_participants & 0xFF
    for index in range(8):
        participant = (
            participants[index] if index < len(participants)
            else ParticipantInfo()
        )
        offset = 0x18 + index * 56
        data[offset:offset + 56] = participant.encode()
    struct.pack_into(">H", data, 0x1DA, len(application_data))
    data[0x1DC:0x1DC + len(application_data)] = application_data
    struct.pack_into(">Q", data, 0x4F8, challenge & ((1 << 64) - 1))
    return bytes(data)


def encode_advertisement_info_v2(
    *,
    server_random: bytes,
    security_mode: int,
    accept_policy: int,
    band: int,
    channel: int,
    max_participants: int,
    num_participants: int,
    participants,
    application_data: bytes,
    challenge: int,
    app_version: int = 0,
) -> bytes:
    """Protocol 3 (AES-GCM) advertisement info layout.

    Unlike the fixed 0x500-byte V1 block, this is variable length:
    header, only the connected participants (48 bytes each, with
    player index instead of app_version), then application data.
    Layout follows the public LDN protocol documentation.
    """
    if len(server_random) != 16:
        raise ValueError("server_random must be 16 bytes")
    if len(application_data) > _APPLICATION_DATA_MAX:
        raise ValueError("application_data exceeds 384 bytes")
    out = bytearray()
    out += server_random
    out += struct.pack(">Q", challenge & ((1 << 64) - 1))
    out.append(security_mode & 0xFF)
    out.append(accept_policy & 0xFF)
    out += struct.pack(">H", app_version & 0xFFFF)
    out += b"\x00" * 8
    out += struct.pack(
        ">H", ((band & 0x3F) << 10) | (channel & 0x03FF))
    out.append(max_participants & 0xFF)
    out.append(num_participants & 0xFF)
    for index, participant in enumerate(participants):
        if not participant.connected:
            continue
        ip = participant.ip_address
        ip_bytes = (socket.inet_aton(ip) if isinstance(ip, str)
                    else bytes(ip))
        name = (participant.name.encode("utf-8")
                if isinstance(participant.name, str)
                else bytes(participant.name))
        out += ip_bytes
        out += bytes(participant.mac_address)
        out.append(index & 0xFF)
        out.append(participant.platform & 0xFF)
        out += name[:32].ljust(32, b"\x00")
        out += b"\x00" * 4
    out += struct.pack(">H", len(application_data))
    out += application_data
    return bytes(out)


def _session_info(local_comm_id: int, scene_id: int, ssid: bytes,
                  *, little_endian: bool = False) -> bytes:
    if len(ssid) != 16:
        raise ValueError("SSID material must be 16 bytes")
    if little_endian:
        return (
            struct.pack("<Q", local_comm_id)
            + b"\x00\x00"
            + struct.pack("<H", scene_id & 0xFFFF)
            + b"\x00" * 4
            + bytes(ssid)
        )
    return (
        struct.pack(">Q", local_comm_id)
        + b"\x00\x00"
        + struct.pack(">H", scene_id & 0xFFFF)
        + b"\x00" * 4
        + bytes(ssid)
    )


def encode_advertisement_action(
    key_derivation: LdnKeyDerivation,
    *,
    local_comm_id: int,
    scene_id: int,
    ssid: bytes,
    version: int,
    nonce4: bytes,
    plaintext_0x500: bytes,
) -> bytes:
    """Build the vendor-specific action-frame body for an advertisement."""
    if len(nonce4) != 4:
        raise ValueError("advertisement nonce must be 4 bytes")
    if len(plaintext_0x500) != _ADVERTISEMENT_SIZE:
        raise ValueError("advertisement plaintext must be 0x500 bytes")

    session_info = _session_info(local_comm_id, scene_id, ssid)
    header = (
        session_info
        + bytes((version & 0xFF, 2))  # LDN version, AES-CTR
        + struct.pack(">H", _ADVERTISEMENT_SIZE)
        + bytes(nonce4)
    )
    # The digest covers the whole payload with the digest field zeroed;
    # digest and plaintext are then encrypted together.
    digest = hashlib.sha256(
        header + b"\x00" * 32 + plaintext_0x500).digest()
    advertise_key = key_derivation.derive_advertise_key(session_info)
    encrypted = _aes_ctr_crypt(
        advertise_key, bytes(nonce4) + b"\x00" * 12,
        digest + plaintext_0x500)
    prefix = bytes((127,)) + _NINTENDO_OUI + b"\x04\x00\x01\x01\x00\x00\x00\x00"
    return prefix + header + encrypted


def decode_advertisement_action(
    key_derivation: LdnKeyDerivation, action_body: bytes
) -> dict:
    """Decode and verify an advertisement action-frame body.

    This is not needed by the host path; it exists so the encoder can
    be round-trip tested and so captures can be inspected offline.
    """
    prefix = bytes((127,)) + _NINTENDO_OUI + b"\x04\x00\x01\x01\x00\x00\x00\x00"
    if not action_body.startswith(prefix):
        raise ValueError("not an LDN advertisement action body")
    payload = action_body[len(prefix):]
    if len(payload) < 40 + 32:
        raise ValueError("advertisement payload is truncated")
    session_info = payload[:32]
    version = payload[32]
    encryption_type = payload[33]
    data_size = struct.unpack(">H", payload[34:36])[0]
    nonce4 = payload[36:40]
    if encryption_type != 2:
        raise ValueError("only AES-CTR advertisements are supported")
    if len(payload) != 40 + 32 + data_size:
        raise ValueError("advertisement size field does not match payload")
    advertise_key = key_derivation.derive_advertise_key(session_info)
    decrypted = _aes_ctr_crypt(
        advertise_key, nonce4 + b"\x00" * 12, payload[40:])
    digest, plaintext = decrypted[:32], decrypted[32:]
    expected = hashlib.sha256(
        payload[:40] + b"\x00" * 32 + plaintext).digest()
    if not hmac.compare_digest(digest, expected):
        raise ValueError("advertisement digest mismatch")
    local_comm_id = struct.unpack(">Q", session_info[0:8])[0]
    scene_id = struct.unpack(">H", session_info[10:12])[0]
    return {
        "local_comm_id": local_comm_id,
        "scene_id": scene_id,
        "ssid": session_info[16:32],
        "version": version,
        "nonce4": nonce4,
        "plaintext": plaintext,
    }


ADVERTISE_FORMAT_AES_CTR = 2
ADVERTISE_FORMAT_AES_GCM = 3
AUTH_FORMAT_PLAIN = 0
AUTH_FORMAT_AES_GCM = 1


def encode_advertisement_action_gcm(
    key_derivation: LdnKeyDerivation,
    *,
    local_comm_id: int,
    scene_id: int,
    ssid: bytes,
    version: int,
    nonce4: bytes,
    plaintext: bytes,
) -> bytes:
    """Protocol 3 advertisement: AES-GCM, header as AAD.

    Wire form: prefix + header(40) + tag(16) + ciphertext.
    GCM nonce is nonce4 followed by 8 zero bytes.
    """
    if len(nonce4) != 4:
        raise ValueError("advertisement nonce must be 4 bytes")
    session_info = _session_info(local_comm_id, scene_id, ssid)
    header = (
        session_info
        + bytes((version & 0xFF, ADVERTISE_FORMAT_AES_GCM))
        + struct.pack(">H", len(plaintext))
        + bytes(nonce4)
    )
    advertise_key = key_derivation.derive_advertise_key(session_info)
    ciphertext, tag = aes_gcm_encrypt(
        advertise_key, bytes(nonce4) + b"\x00" * 8, plaintext,
        aad=header)
    prefix = bytes((127,)) + _NINTENDO_OUI + b"\x04\x00\x01\x01\x00\x00\x00\x00"
    return prefix + header + tag + ciphertext


def decode_advertisement_action_gcm(
    key_derivation: LdnKeyDerivation, action_body: bytes
) -> dict:
    """Decode/verify a protocol 3 advertisement (round-trip tests)."""
    prefix = bytes((127,)) + _NINTENDO_OUI + b"\x04\x00\x01\x01\x00\x00\x00\x00"
    if not action_body.startswith(prefix):
        raise ValueError("not an LDN advertisement action body")
    payload = action_body[len(prefix):]
    if len(payload) < 40 + 16:
        raise ValueError("advertisement payload is truncated")
    header = payload[:40]
    session_info = header[:32]
    version = header[32]
    if header[33] != ADVERTISE_FORMAT_AES_GCM:
        raise ValueError("not an AES-GCM advertisement")
    data_size = struct.unpack(">H", header[34:36])[0]
    nonce4 = header[36:40]
    if len(payload) != 40 + 16 + data_size:
        raise ValueError("advertisement size field does not match payload")
    advertise_key = key_derivation.derive_advertise_key(session_info)
    plaintext = aes_gcm_decrypt(
        advertise_key, nonce4 + b"\x00" * 8,
        payload[56:], payload[40:56], aad=header)
    return {
        "local_comm_id": struct.unpack(">Q", session_info[0:8])[0],
        "scene_id": struct.unpack(">H", session_info[10:12])[0],
        "ssid": session_info[16:32],
        "version": version,
        "nonce4": nonce4,
        "plaintext": plaintext,
    }


def build_action_frame(ap_mac: bytes, action_body: bytes,
                       seq_id: int) -> bytes:
    """Wrap an action-frame body in an 802.11 management header."""
    mac = bytes(ap_mac)
    if len(mac) != 6:
        raise ValueError("AP MAC address must be 6 bytes")
    header = (
        b"\xd0\x00"              # management, action subtype
        + b"\x00\x00"            # duration
        + b"\xff" * 6           # broadcast receiver
        + mac                    # transmitter
        + b"\xff" * 6           # BSSID broadcast (reference LDN
                                 # ActionFrame; NX2/qlaunch also
                                 # accepted BSSID=AP MAC, but the
                                 # game-side LDN scanner may filter
                                 # on the reference shape)
        + struct.pack("<H", (seq_id & 0xFFF) << 4)
    )
    return header + bytes(action_body)


# --- 0x88B7 authentication --------------------------------------------------

@dataclass
class AuthFrame:
    version: int
    is_response: bool
    status_code: int
    local_comm_id: int
    scene_id: int
    ssid: bytes
    server_random: bytes
    client_random: bytes
    username: bytes = b""
    app_version: int = 0
    platform: int = PLATFORM_NX
    challenge: bytes = b""
    auth_format: int = AUTH_FORMAT_PLAIN
    payload: bytes = field(default=b"", repr=False)


def decode_auth_frame(data: bytes,
                      key_derivation: LdnKeyDerivation | None = None
                      ) -> AuthFrame:
    """Parse an authentication frame body (after the Ethernet header).

    Protocol 3 frames carry format=1 at header offset 5 and an
    AES-GCM tag between header and payload; pass key_derivation
    to decrypt them. Plain (protocol 1) frames need no key.
    """
    if len(data) < 6 + 0x48:
        raise ValueError("authentication frame is truncated")
    if data[:3] != _NINTENDO_OUI or data[3:5] != b"\x01\x02":
        raise ValueError("not an LDN authentication frame")
    auth = data[6:]
    version = auth[0]
    payload_size = auth[1] | (auth[4] << 8)
    status_code = auth[2]
    is_response = auth[3] != 0
    auth_format = auth[5]
    if auth_format == AUTH_FORMAT_AES_GCM:
        if key_derivation is None:
            raise ValueError(
                "AES-GCM auth frame needs key derivation to decode")
        if len(auth) < 0x48 + 16 + payload_size:
            raise ValueError("authentication payload is truncated")
        header = auth[:0x48]
        tag = auth[0x48:0x58]
        ciphertext = auth[0x58:0x58 + payload_size]
        auth_key = key_derivation.derive_authentication_key(
            auth[0x38:0x48])
        payload = aes_gcm_decrypt(
            auth_key, header[:12], ciphertext, tag, aad=header)
    else:
        if len(auth) < 0x48 + payload_size:
            raise ValueError("authentication payload is truncated")
        payload = auth[0x48:0x48 + payload_size]
    session_info = auth[0x08:0x28]
    local_comm_id = struct.unpack("<Q", session_info[0:8])[0]
    scene_id = struct.unpack("<H", session_info[10:12])[0]
    frame = AuthFrame(
        version=version,
        is_response=is_response,
        status_code=status_code,
        local_comm_id=local_comm_id,
        scene_id=scene_id,
        ssid=session_info[16:32],
        server_random=auth[0x28:0x38],
        client_random=auth[0x38:0x48],
        auth_format=auth_format,
        payload=payload,
    )
    if not is_response and len(payload) >= 0x40:
        frame.username = payload[0:32].split(b"\x00", 1)[0]
        frame.app_version = struct.unpack(">H", payload[0x20:0x22])[0]
        frame.platform = payload[0x22]
        if len(payload) >= _AUTH_REQUEST_PAYLOAD_SIZE + _CHALLENGE_REQUEST_SIZE:
            start = _AUTH_REQUEST_PAYLOAD_SIZE
            frame.challenge = payload[start:start + _CHALLENGE_REQUEST_SIZE]
    elif is_response and payload:
        frame.platform = payload[0]
        if len(payload) > _AUTH_RESPONSE_PAYLOAD_SIZE:
            frame.challenge = payload[_AUTH_RESPONSE_PAYLOAD_SIZE:]
    return frame


def encode_auth_response(
    *,
    version: int,
    status_code: int,
    local_comm_id: int,
    scene_id: int,
    ssid: bytes,
    server_random: bytes,
    client_random: bytes,
    platform: int,
    challenge_resp: bytes = b"",
    key_derivation: LdnKeyDerivation | None = None,
) -> bytes:
    """Build an authentication response frame body.

    With key_derivation, emit the protocol 3 AES-GCM form
    (format=1, tag after header); without, the plain form.
    """
    if len(server_random) != 16 or len(client_random) != 16:
        raise ValueError("server/client random values must be 16 bytes")
    if status_code == AUTH_SUCCESS:
        payload = bytearray(_AUTH_RESPONSE_PAYLOAD_SIZE)
        payload[0] = platform & 0xFF
        payload += bytes(challenge_resp)
    else:
        # Error responses carry no payload.
        payload = bytearray()
    header = bytearray(0x48)
    header[0] = version & 0xFF
    header[1] = len(payload) & 0xFF
    header[2] = status_code & 0xFF
    header[3] = 1
    header[4] = (len(payload) >> 8) & 0xFF
    header[0x08:0x28] = _session_info(
        local_comm_id, scene_id, ssid, little_endian=True)
    header[0x28:0x38] = server_random
    header[0x38:0x48] = client_random
    if key_derivation is not None:
        header[5] = AUTH_FORMAT_AES_GCM
        auth_key = key_derivation.derive_authentication_key(client_random)
        ciphertext, tag = aes_gcm_encrypt(
            auth_key, bytes(header[:12]), bytes(payload),
            aad=bytes(header))
        return (_NINTENDO_OUI + b"\x01\x02\x00" + bytes(header)
                + tag + ciphertext)
    header[5] = AUTH_FORMAT_PLAIN
    return _NINTENDO_OUI + b"\x01\x02\x00" + bytes(header) + bytes(payload)


@dataclass
class ChallengeRequest:
    token: int
    nonce: int
    device_id: int
    unk: bytes
    flags: int = 0
    p: int = 0
    q: int = 0


def decode_challenge_request(challenge: bytes,
                             challenge_key: bytes) -> ChallengeRequest:
    if len(challenge) != _CHALLENGE_REQUEST_SIZE:
        raise ValueError("challenge request must be 0x300 bytes")
    expected = hmac.new(
        challenge_key, challenge[0x30:], hashlib.sha256).digest()
    if not hmac.compare_digest(challenge[0x04:0x24], expected):
        raise ValueError("challenge request HMAC mismatch")
    # Challenge bodies are little-endian (public LDN documentation).
    return ChallengeRequest(
        token=struct.unpack("<Q", challenge[0x38:0x40])[0],
        nonce=struct.unpack("<Q", challenge[0x40:0x48])[0],
        device_id=struct.unpack("<Q", challenge[0x48:0x50])[0],
        unk=challenge[0x50:0x60],
        flags=challenge[0x34],
        p=challenge[0x32],
        q=challenge[0x33],
    )


def encode_challenge_response(
    challenge_key: bytes,
    *,
    nonce: int,
    device_id_client: int,
    device_id_host: int,
    unk_client: bytes,
) -> bytes:
    if len(unk_client) != 16:
        raise ValueError("challenge unknown field must be 16 bytes")
    response = bytearray(_CHALLENGE_RESPONSE_SIZE)
    struct.pack_into("<I", response, 0x34, 2)  # flags
    struct.pack_into("<Q", response, 0x38, nonce & ((1 << 64) - 1))
    struct.pack_into(
        "<Q", response, 0x40, device_id_client & ((1 << 64) - 1))
    struct.pack_into(
        "<Q", response, 0x48, device_id_host & ((1 << 64) - 1))
    response[0x50:0x60] = unk_client
    digest = hmac.new(
        challenge_key, bytes(response[0x30:]), hashlib.sha256).digest()
    response[0x04:0x24] = digest
    return bytes(response)


def encode_disconnect_frame(reason: int) -> bytes:
    return (
        _NINTENDO_OUI + b"\x01\x03\x00"
        + bytes((reason & 0xFF,)) + b"\x00" * 31
    )


# --- ARP helpers -------------------------------------------------------------

def parse_arp_request(payload: bytes):
    """Return (sender_mac, sender_ip, target_ip) for an ARP request."""
    if len(payload) < 28:
        return None
    hardware_type, protocol_type = struct.unpack(">HH", payload[0:4])
    hardware_len, protocol_len, operation = payload[4], payload[5], \
        struct.unpack(">H", payload[6:8])[0]
    if (hardware_type != 1 or protocol_type != 0x0800
            or hardware_len != 6 or protocol_len != 4 or operation != 1):
        return None
    sender_mac = payload[8:14]
    sender_ip = socket.inet_ntoa(payload[14:18])
    target_ip = socket.inet_ntoa(payload[24:28])
    return sender_mac, sender_ip, target_ip


def build_arp_reply_eth(ap_mac: bytes, host_ip: str,
                        dst_mac: bytes, dst_ip: str) -> bytes:
    mac = bytes(ap_mac)
    destination = bytes(dst_mac)
    if len(mac) != 6 or len(destination) != 6:
        raise ValueError("ARP MAC addresses must be 6 bytes")
    arp = (
        struct.pack(">HHBBH", 1, 0x0800, 6, 4, 2)
        + mac
        + socket.inet_aton(host_ip)
        + destination
        + socket.inet_aton(dst_ip)
    )
    return destination + mac + struct.pack(">H", 0x0806) + arp


# --- CCMP data frames ---------------------------------------------------------
#
# Standard IEEE 802.11 CCMP: AES-CCM with an 8-byte MIC, a 13-byte
# nonce (priority, transmitter address, packet number), and AAD made
# from the masked frame-control field, addresses, sequence control,
# and QoS control when present.

def _ccmp_header_length(frame_control: int) -> int:
    length = 24
    to_ds = bool(frame_control & 0x0100)
    from_ds = bool(frame_control & 0x0200)
    if to_ds and from_ds:
        length += 6
    subtype = (frame_control >> 4) & 0xF
    if subtype & 0x8:  # QoS data
        length += 2
    if frame_control & 0x8000:  # +HTC order bit
        length += 4
    return length


def _ccmp_aad(frame: bytes, header_length: int) -> bytes:
    frame_control = struct.unpack("<H", frame[0:2])[0]
    masked_control = frame_control & ~(
        0x0800 | 0x1000 | 0x2000 | 0x4000)  # retry/pwr/more/protected
    aad = bytearray(struct.pack("<H", masked_control))
    aad += frame[4:22]  # addr1, addr2, addr3
    sequence_control = struct.unpack("<H", frame[22:24])[0]
    aad += struct.pack("<H", sequence_control & 0xFFF0)
    offset = 24
    if frame_control & 0x0100 and frame_control & 0x0200:
        aad += frame[offset:offset + 6]
        offset += 6
    subtype = (frame_control >> 4) & 0xF
    if subtype & 0x8:
        qos = struct.unpack("<H", frame[offset:offset + 2])[0]
        aad += struct.pack("<H", qos & 0x000F)
    return bytes(aad)


def _ccm_crypt(key: bytes, nonce: bytes, aad: bytes, data: bytes,
               mic: bytes | None) -> tuple[bytes, bytes]:
    """AES-CCM encrypt (mic=None) or decrypt+verify.

    Returns (plaintext_or_ciphertext, mic).  On verification failure
    the plaintext is still returned with the computed MIC so callers
    can compare; ``unpack_ccmp_data_frame`` rejects mismatches.
    """
    if len(nonce) != 13:
        raise ValueError("CCMP nonce must be 13 bytes")
    length = len(data)
    first_block = (
        bytes((0x59,)) + nonce + struct.pack(">H", length))
    mac = aes128_encrypt_block(key, first_block)
    if aad:
        aad_block = struct.pack(">H", len(aad)) + aad
        aad_block = aad_block.ljust(
            ((len(aad_block) + 15) // 16) * 16, b"\x00")
        for offset in range(0, len(aad_block), 16):
            block = bytes(
                a ^ b for a, b in zip(mac, aad_block[offset:offset + 16]))
            mac = aes128_encrypt_block(key, block)

    def counter_block(counter: int) -> bytes:
        return bytes((0x01,)) + nonce + struct.pack(">H", counter)

    if mic is None:
        plaintext = data
        for offset in range(0, length, 16):
            chunk = plaintext[offset:offset + 16].ljust(16, b"\x00")
            block = bytes(a ^ b for a, b in zip(mac, chunk))
            mac = aes128_encrypt_block(key, block)
        output = _aes_ctr_crypt(
            key, counter_block(1), plaintext)
        mic_mask = aes128_encrypt_block(key, counter_block(0))
        return output, bytes(
            a ^ b for a, b in zip(mac[:8], mic_mask[:8]))

    plaintext = _aes_ctr_crypt(key, counter_block(1), data)
    for offset in range(0, length, 16):
        chunk = plaintext[offset:offset + 16].ljust(16, b"\x00")
        block = bytes(a ^ b for a, b in zip(mac, chunk))
        mac = aes128_encrypt_block(key, block)
    mic_mask = aes128_encrypt_block(key, counter_block(0))
    computed = bytes(a ^ b for a, b in zip(mac[:8], mic_mask[:8]))
    return plaintext, computed


def pack_ccmp_data_frame(
    *,
    addr1: bytes,
    addr2: bytes,
    addr3: bytes,
    ethertype: int,
    body: bytes,
    data_key: bytes,
    packet_number: int = 1,
    to_ds: bool = False,
    from_ds: bool = True,
    sequence: int = 0,
    key_id: int = 0,
) -> bytes:
    """Build a protected non-QoS data frame carrying LLC/SNAP data.

    The host path only needs unpacking; packing exists for tests and
    for a possible future fallback transmit path.
    """
    for address in (addr1, addr2, addr3):
        if len(address) != 6:
            raise ValueError("802.11 addresses must be 6 bytes")
    frame_control = 0x0008 | 0x4000  # data, protected
    if to_ds:
        frame_control |= 0x0100
    if from_ds:
        frame_control |= 0x0200
    header = (
        struct.pack("<H", frame_control)
        + b"\x00\x00"
        + bytes(addr1) + bytes(addr2) + bytes(addr3)
        + struct.pack("<H", (sequence & 0xFFF) << 4)
    )
    pn = packet_number & ((1 << 48) - 1)
    pn_bytes = pn.to_bytes(6, "little")  # PN0 first
    ccmp_header = (
        pn_bytes[0:2]
        + b"\x00"
        + bytes((((key_id & 0x3) << 6) | 0x20,))
        + pn_bytes[2:6]
    )
    plaintext = (
        b"\xaa\xaa\x03\x00\x00\x00"
        + struct.pack(">H", ethertype) + bytes(body)
    )
    nonce = b"\x00" + bytes(addr2) + pn.to_bytes(6, "big")
    ciphertext, mic = _ccm_crypt(
        data_key, nonce, _ccmp_aad(header, len(header)),
        plaintext, None)
    return header + ccmp_header + ciphertext + mic


def unpack_ccmp_data_frame(frame: bytes, data_key: bytes):
    """Decrypt a protected data frame.

    Returns ``(addr1, addr2, addr3, to_ds, from_ds, ethertype, body)``
    or ``None`` when the frame is not a valid CCMP data frame for
    this key.  Returning ``None`` (rather than raising) matches the
    promiscuous-capture call site, which probes frames that may
    include an FCS or belong to another network.
    """
    if len(frame) < 24 + 8 + 8:
        return None
    frame_control = struct.unpack("<H", frame[0:2])[0]
    frame_type = (frame_control >> 2) & 0x3
    if frame_type != 2 or not (frame_control & 0x4000):
        return None
    header_length = _ccmp_header_length(frame_control)
    if len(frame) < header_length + 8 + 8:
        return None
    addr1, addr2, addr3 = frame[4:10], frame[10:16], frame[16:22]
    to_ds = bool(frame_control & 0x0100)
    from_ds = bool(frame_control & 0x0200)
    ccmp_header = frame[header_length:header_length + 8]
    if not (ccmp_header[3] & 0x20):  # extended IV must be present
        return None
    pn_bytes = ccmp_header[0:2] + ccmp_header[4:8]  # PN0..PN5
    packet_number = int.from_bytes(pn_bytes, "little")
    subtype = (frame_control >> 4) & 0xF
    priority = 0
    if subtype & 0x8:
        qos_offset = 24 + (6 if to_ds and from_ds else 0)
        priority = frame[qos_offset] & 0x0F
    nonce = bytes((priority,)) + addr2 + packet_number.to_bytes(6, "big")
    ciphertext = frame[header_length + 8:-8]
    mic = frame[-8:]
    plaintext, computed_mic = _ccm_crypt(
        data_key, nonce, _ccmp_aad(frame, header_length),
        ciphertext, mic)
    if not hmac.compare_digest(mic, computed_mic):
        return None
    if len(plaintext) >= 8 and plaintext[:3] == b"\xaa\xaa\x03":
        ethertype = struct.unpack(">H", plaintext[6:8])[0]
        body = plaintext[8:]
    elif len(plaintext) >= 2:
        ethertype = struct.unpack(">H", plaintext[0:2])[0]
        body = plaintext[2:]
    else:
        return None
    return addr1, addr2, addr3, to_ds, from_ds, ethertype, body

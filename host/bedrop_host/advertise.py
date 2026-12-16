"""Builder for the 240-byte Minecraft LDN advertiseData payload.

Field layout follows the format documented by bedROPldn (Belopode,
GPL-3.0); this implementation is written independently.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass

from .constants import ADVERTISE_DATA_SIZE, DEFAULT_PORT, DEFAULT_PROTOCOL_VERSION, MAX_PARTICIPANTS

_NSA_ID_RE = re.compile(r"^[0-9a-fA-F]{16}$")


def parse_nsa_id(text: str) -> int:
    """Validate and parse a friend's NSA ID (16 hex digits)."""
    value = text.strip()
    if not _NSA_ID_RE.match(value):
        raise ValueError("NSA ID must be exactly 16 hexadecimal digits")
    return int(value, 16)


def _fixed_text(text: str, size: int) -> bytes:
    raw = text.encode("utf-8")[: size - 1]
    return raw + bytes(size - len(raw))


@dataclass(frozen=True)
class AdvertiseParams:
    host_nsa_id: int
    host_name: str
    world_name: str
    game_version: str
    raknet_guid: str
    port: int = DEFAULT_PORT
    protocol_version: int = DEFAULT_PROTOCOL_VERSION
    game_type: int = 1
    max_players: int = MAX_PARTICIPANTS
    current_players: int = 1
    member_nsa_ids: tuple[int, ...] = ()


def build_advertise_data(params: AdvertiseParams) -> bytes:
    """Serialize AdvertiseParams into the 240-byte advertiseData block."""
    if not 0 <= params.host_nsa_id <= 0xFFFFFFFFFFFFFFFF:
        raise ValueError("host_nsa_id out of u64 range")
    members = list(params.member_nsa_ids) or [params.host_nsa_id]
    members = (members[:8] + [0] * 8)[:8]

    parts = [
        struct.pack("<HHI", 0, params.protocol_version & 0xFFFF, 0),
        struct.pack("<Q", params.host_nsa_id),
        _fixed_text(params.host_name, 0x20),
        _fixed_text(params.world_name, 0x40),
        _fixed_text(params.game_version, 0x0C),
        _fixed_text(params.raknet_guid, 0x20),
        struct.pack("<HH", params.port & 0xFFFF, params.game_type & 0xFFFF),
        _fixed_text(params.game_version, 0x0C),
        struct.pack(
            "<HH",
            params.max_players & 0xFFFF,
            params.current_players & 0xFFFF,
        ),
    ]
    parts.extend(struct.pack("<Q", member) for member in members)

    data = b"".join(parts)
    if len(data) != ADVERTISE_DATA_SIZE:
        raise AssertionError(f"advertiseData is {len(data)} bytes, expected {ADVERTISE_DATA_SIZE}")
    return data

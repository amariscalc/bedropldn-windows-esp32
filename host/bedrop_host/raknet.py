"""Minimal RakNet unconnected ping/pong handling.

Used to ask the local Bedrock Dedicated Server for its GUID, protocol
version and game version before building the LDN advertiseData.
"""

from __future__ import annotations

import socket
import struct
import time
from dataclasses import dataclass

from .constants import DEFAULT_GAME_VERSION, DEFAULT_PORT, DEFAULT_PROTOCOL_VERSION

# RakNet offline message magic (protocol constant).
RAKNET_MAGIC = bytes.fromhex("00ffff00fefefefefdfdfdfd12345678")
_PING_ID = 0x01
_PONG_ID = 0x1C
_CLIENT_GUID = 0x1122334455667788


@dataclass(frozen=True)
class ServerInfo:
    guid: str
    protocol: int
    version: str
    name: str


def build_ping(timestamp_ms: int | None = None) -> bytes:
    if timestamp_ms is None:
        timestamp_ms = int(time.time() * 1000)
    return (
        bytes([_PING_ID])
        + struct.pack(">Q", timestamp_ms & 0xFFFFFFFFFFFFFFFF)
        + RAKNET_MAGIC
        + struct.pack(">Q", _CLIENT_GUID)
    )


def parse_pong(
    data: bytes,
    *,
    fallback_protocol: int = DEFAULT_PROTOCOL_VERSION,
    fallback_version: str = DEFAULT_GAME_VERSION,
    fallback_name: str = "BedrockLDN World",
) -> ServerInfo:
    """Parse a RakNet unconnected pong.

    Worlds imported from a client may answer with a bare 33-byte pong
    (no MOTD); in that case the fallback values are used.
    """
    if len(data) < 33 or data[0] != _PONG_ID:
        raise ValueError("not a RakNet unconnected pong")
    guid = str(struct.unpack_from(">Q", data, 9)[0])
    if len(data) >= 35:
        motd_len = struct.unpack_from(">H", data, 33)[0]
        motd = data[35 : 35 + motd_len].decode("utf-8", errors="replace")
        fields = motd.split(";")
        if len(fields) >= 4 and fields[0] == "MCPE":
            return ServerInfo(
                guid=guid,
                protocol=int(fields[2]),
                version=fields[3],
                name=fields[1],
            )
    return ServerInfo(
        guid=guid,
        protocol=fallback_protocol,
        version=fallback_version,
        name=fallback_name,
    )


def query_server_info(
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    timeout: float = 30.0,
    **fallbacks,
) -> ServerInfo:
    """Ping a Bedrock server until it answers or the timeout expires.

    The default timeout is generous because BDS needs a few seconds to
    load the world before it starts answering pings (observed ~3s on
    Windows, which raced the previous 3s default).
    """
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.5)
            sock.sendto(build_ping(), (host, port))
            data, _ = sock.recvfrom(2048)
            return parse_pong(data, **fallbacks)
        except (OSError, ValueError) as exc:
            last_error = exc
        finally:
            sock.close()
        time.sleep(0.25)
    raise TimeoutError(
        f"no RakNet pong from {host}:{port} "
        "(check transport=raknet and enable-lan-visibility=true)"
    ) from last_error

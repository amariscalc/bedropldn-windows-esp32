"""Minecraft (Switch 1 edition) LDN constants.

The values below are interoperability constants documented by the
bedROPldn project (Belopode, GPL-3.0): https://github.com/Belopode/bedROPldn
They are reproduced here so this host can advertise a Minecraft local
wireless world; no bedROPldn code is copied.
"""

# Title / local-communication identity of Minecraft for Nintendo Switch.
LOCAL_COMMUNICATION_ID = 0x0100D71004694000
SCENE_ID = 1
APP_VERSION = 0
MAX_PARTICIPANTS = 8

# Fixed LDN passphrase Minecraft uses for local wireless worlds.
LDN_PASSPHRASE = bytes.fromhex("2d2088a5249cd6e4d85092ed525a994c")

# LDN protocol parameters for a Switch 2 ("Ounce") host network.
LDN_PROTOCOL_SWITCH2 = 3
LDN_VERSION_SWITCH2 = 4
LDN_PROTOCOL_SWITCH1 = 1
LDN_VERSION_SWITCH1 = 3

# Bedrock server defaults.
DEFAULT_BDS_VERSION = "1.26.62.1"
DEFAULT_GAME_VERSION = "1.26.62"
DEFAULT_PORT = 19132
DEFAULT_PROTOCOL_VERSION = 2225

ADVERTISE_DATA_SIZE = 0xF0  # 240 bytes


def format_mac(mac: bytes) -> str:
    """Colon-separated MAC string (bytes.hex(sep) needs Python 3.8+)."""
    return ":".join("%02x" % b for b in mac)

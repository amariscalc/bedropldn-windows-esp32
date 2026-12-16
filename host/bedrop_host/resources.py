"""Runtime resource locations (source tree vs PyInstaller exe).

The distributed form is a PyInstaller onedir build: double-clicking
``bedrop-ldn-host.exe`` must work with no Python installed. Bundled
resources (the prebuilt firmware images, README) therefore have to be
found in several possible places, in this order:

1. next to the exe (``<exe dir>/firmware/bin/...``) -- user-visible and
   writable, so a firmware image saved from a board or dropped in by
   hand wins over the bundled copy;
2. inside the PyInstaller bundle (``sys._MEIPASS/...``);
3. the source tree (development / ``start-gui.bat`` route).

Writable per-user data (the downloaded ``ldn`` package cache, the BDS
server folder in exe form) goes to the per-user app-data directory,
never into the bundle (``_MEIPASS`` is a temp extraction in onefile
builds and may be read-only in onedir installs under Program Files).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "bedropldn-windows-esp32"

# Hidden exe mode: run the bundled esptool (see entry.py / flash.py).
ESPTOOL_FLAG = "--internal-esptool"
# Console helper exe shipped next to the windowed GUI exe so esptool
# output can stream back into the GUI log (a windowed exe has no
# usable stdout of its own).
ESPTOOL_HELPER_NAME = "bedrop-esptool-helper.exe"


def is_frozen() -> bool:
    """True when running as a PyInstaller-built exe."""
    return bool(getattr(sys, "frozen", False))


def meipass_root() -> Path | None:
    """PyInstaller bundle root (sys._MEIPASS), or None from source."""
    root = getattr(sys, "_MEIPASS", None)
    return Path(root) if root else None


def exe_dir() -> Path | None:
    """Folder containing the exe when frozen, else None."""
    if not is_frozen():
        return None
    return Path(sys.executable).resolve().parent


def source_root() -> Path:
    """Project root in the source tree (host/ and firmware/ parent)."""
    return Path(__file__).resolve().parents[2]


def resource_candidates(*parts: str) -> list[Path]:
    """Possible locations for a bundled resource, best first."""
    candidates: list[Path] = []
    for base in (exe_dir(), meipass_root(), source_root()):
        if base is not None:
            candidate = base.joinpath(*parts)
            if candidate not in candidates:
                candidates.append(candidate)
    return candidates


def find_resource(*parts: str) -> Path | None:
    """First existing bundled-resource path, or None."""
    for candidate in resource_candidates(*parts):
        if candidate.exists():
            return candidate
    return None


def firmware_bin_dirs() -> list[Path]:
    """Folders searched for prebuilt firmware images, best first."""
    return resource_candidates("firmware", "bin")


def writable_firmware_bin_dir() -> Path:
    """Where a firmware image saved from a board should be written.

    Next to the exe in exe form (so the flash button finds it again
    and it survives restarts -- ``_MEIPASS`` would not), the source
    tree's ``firmware/bin`` otherwise.
    """
    base = exe_dir() or source_root()
    return base / "firmware" / "bin"


def app_data_dir() -> Path:
    """Per-user writable data folder for this tool."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / APP_NAME
    return Path.home() / ".cache" / APP_NAME

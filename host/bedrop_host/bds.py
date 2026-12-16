"""Bedrock Dedicated Server (Windows) management.

Downloads the official BDS zip from Mojang, generates server.properties,
installs a user-supplied world folder, and starts/stops the server.
No world or resource pack is bundled with this tool: the world folder
must be supplied by the user.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import urllib.request
import zipfile
from pathlib import Path

from .constants import DEFAULT_BDS_VERSION, DEFAULT_PORT, MAX_PARTICIPANTS

BDS_WINDOWS_URL = (
    "https://www.minecraft.net/bedrockdedicatedserver/bin-win/"
    "bedrock-server-{version}.zip"
)

# Settings required so a Switch client joining over LDN can connect and
# is forced to download the world's resource pack.
REQUIRED_PROPERTIES = {
    "online-mode": "false",
    "texturepack-required": "true",
    "transport": "raknet",
    "enable-lan-visibility": "true",
    "allow-list": "false",
}


def bds_download_url(version: str = DEFAULT_BDS_VERSION) -> str:
    return BDS_WINDOWS_URL.format(version=version)


def render_server_properties(
    *,
    world_name: str,
    port: int = DEFAULT_PORT,
    max_players: int = MAX_PARTICIPANTS,
    existing: str = "",
) -> str:
    """Return server.properties text with required keys enforced.

    Existing unrelated keys and comments are preserved.
    """
    wanted = dict(REQUIRED_PROPERTIES)
    wanted["server-name"] = world_name
    wanted["level-name"] = world_name
    wanted["server-port"] = str(port)
    wanted["max-players"] = str(max_players)

    lines: list[str] = []
    seen: set[str] = set()
    for line in existing.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in wanted:
                lines.append(f"{key}={wanted[key]}")
                seen.add(key)
                continue
        lines.append(line)
    for key, value in wanted.items():
        if key not in seen:
            lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def _extract_zip_safely(archive: Path, dest: Path) -> None:
    dest_resolved = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        for member in zf.infolist():
            target = (dest / member.filename).resolve()
            if not str(target).startswith(str(dest_resolved)):
                raise ValueError(f"unsafe path in zip: {member.filename}")
        zf.extractall(dest)


def ensure_bds(server_dir: Path, version: str = DEFAULT_BDS_VERSION) -> Path:
    """Download and extract BDS into server_dir if not already present."""
    exe = server_dir / "bedrock_server.exe"
    if exe.exists():
        return exe
    server_dir.mkdir(parents=True, exist_ok=True)
    archive = server_dir / f"bedrock-server-{version}.zip"
    if not archive.exists():
        request = urllib.request.Request(
            bds_download_url(version),
            headers={"User-Agent": "bedropldn-windows-esp32"},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            with open(archive, "wb") as out:
                shutil.copyfileobj(response, out)
    _extract_zip_safely(archive, server_dir)
    if not exe.exists():
        raise FileNotFoundError(f"bedrock_server.exe not found after extracting {archive}")
    return exe


def configure_bds(
    server_dir: Path,
    world_source: Path,
    *,
    world_name: str,
    port: int = DEFAULT_PORT,
    max_players: int = MAX_PARTICIPANTS,
) -> None:
    """Write server.properties and install the user-supplied world.

    world_source is a folder the user obtained themselves (for example
    from the bedROP / bedROPldn releases). It is copied into
    server_dir/worlds/<world_name>. Resource packs placed by the user
    in world_source/resource_packs or a sibling "packs" folder are
    copied to server_dir/resource_packs when present.
    """
    if not world_source.is_dir():
        raise FileNotFoundError(f"world folder not found: {world_source}")
    server_dir.mkdir(parents=True, exist_ok=True)

    props_path = server_dir / "server.properties"
    existing = props_path.read_text(encoding="utf-8") if props_path.exists() else ""
    props_path.write_text(
        render_server_properties(
            world_name=world_name,
            port=port,
            max_players=max_players,
            existing=existing,
        ),
        encoding="utf-8",
    )

    world_dest = server_dir / "worlds" / world_name
    if world_dest.exists():
        shutil.rmtree(world_dest)
    shutil.copytree(world_source, world_dest)

    packs_source = world_source / "resource_packs"
    if not packs_source.is_dir():
        packs_source = world_source.parent / "packs"
    if packs_source.is_dir():
        packs_dest = server_dir / "resource_packs"
        packs_dest.mkdir(exist_ok=True)
        for entry in packs_source.iterdir():
            target = packs_dest / entry.name
            if entry.is_dir():
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(entry, target)
            else:
                shutil.copy2(entry, target)


class BedrockServer:
    """Start/stop wrapper around bedrock_server.exe."""

    def __init__(self, server_dir: Path):
        self.server_dir = server_dir
        self._process: subprocess.Popen | None = None

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self) -> None:
        if self.running:
            return
        exe = self.server_dir / "bedrock_server.exe"
        if not exe.exists():
            raise FileNotFoundError(f"BDS executable not found: {exe}")
        kwargs: dict = {}
        if os.name == "nt":
            # bedrock_server.exe is a console app; keep its window
            # hidden behind the GUI (output is piped to the log).
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NO_WINDOW", 0)
        self._process = subprocess.Popen(
            [str(exe)],
            cwd=self.server_dir,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            **kwargs,
        )

    def stop(self, timeout: float = 10.0) -> None:
        if not self.running:
            self._process = None
            return
        assert self._process is not None
        try:
            if self._process.stdin:
                self._process.stdin.write("stop\n")
                self._process.stdin.flush()
            self._process.wait(timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
        finally:
            self._process = None

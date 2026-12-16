"""Flash the ESP32-S3 firmware without ESP-IDF, via esptool.

Prebuilt images live in ``firmware/bin/`` next to the project root:

- preferred: ``bedrop-firmware-0.2.0-bedrop.bin`` — a merged flash
  image (bootloader + partition table + app) written at 0x0;
- or the ESP-IDF build trio copied as-is: ``bootloader.bin`` (0x0),
  ``partition-table.bin`` (0x8000), ``bedrop_esp32_radio.bin``
  (0x10000, ``app.bin`` also accepted).

The merged image and the trio are bundled in ``firmware/bin/``.
See ``firmware/bin/README.md`` for how to regenerate them.

esptool is a pip package; if it is missing, the GUI installs it
(``pip install esptool``) before flashing, so end users never need
ESP-IDF. Flashing runs ``python -m esptool`` as a subprocess and
streams its output to the GUI log. In exe form (PyInstaller, no
Python/pip on the user's PC) esptool is bundled instead and run by
re-invoking the shipped console helper exe with
``--internal-esptool``; firmware images are searched next to the
exe first, then inside the bundle (``sys._MEIPASS``), then in the
source tree (see resources.py). Images saved from a board go next
to the exe so they persist.

Extraction is the reverse route, also ESP-IDF-free: read a clean
merged image back from a board that was already flashed with this
firmware (``esptool read_flash``), scrub the board-specific NVS /
phy_init area, verify it really is this firmware version, and save
it as the merged image above. After that, the flash button can write
it to other boards. This is how a bundled binary can be produced on
a PC that has no ESP-IDF, as long as one already-flashed board is at
hand.
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .resources import (
    ESPTOOL_FLAG,
    ESPTOOL_HELPER_NAME,
    firmware_bin_dirs,
    is_frozen,
    source_root,
    writable_firmware_bin_dir,
)

FIRMWARE_VERSION = "0.2.0-bedrop"
MERGED_IMAGE_NAME = f"bedrop-firmware-{FIRMWARE_VERSION}.bin"

# (filename, flash offset) for the ESP-IDF build trio on ESP32-S3.
TRIO_IMAGES = (
    ("bootloader.bin", 0x0),
    ("partition-table.bin", 0x8000),
)
APP_IMAGE_NAMES = ("bedrop_esp32_radio.bin", "app.bin")
APP_OFFSET = 0x10000


def project_root() -> Path:
    """Project root (the folder containing host/ and firmware/)."""
    return source_root()


def firmware_bin_dir(root: Path | None = None) -> Path:
    """Default firmware/bin folder (save target / error guidance).

    Next to the exe in exe form, the source tree otherwise. Image
    lookup searches more places; see find_firmware_images().
    """
    if root is not None:
        return root / "firmware" / "bin"
    return writable_firmware_bin_dir()


@dataclass(frozen=True)
class FlashImage:
    path: Path
    offset: int


def _image_has_current_version(path: Path) -> bool:
    try:
        return FIRMWARE_VERSION.encode() in path.read_bytes()
    except OSError:
        return False


def _images_in(directory: Path) -> list[FlashImage]:
    merged = directory / MERGED_IMAGE_NAME
    if merged.is_file() and _image_has_current_version(merged):
        return [FlashImage(merged, 0x0)]
    images: list[FlashImage] = []
    for name, offset in TRIO_IMAGES:
        path = directory / name
        if not path.is_file():
            return []
        images.append(FlashImage(path, offset))
    for name in APP_IMAGE_NAMES:
        path = directory / name
        if path.is_file() and _image_has_current_version(path):
            images.append(FlashImage(path, APP_OFFSET))
            return images
    return []


def find_firmware_images(
        bin_dir: Path | None = None) -> list[FlashImage]:
    """Return flash images ([] = none bundled yet).

    With no bin_dir, searches next to the exe, then the PyInstaller
    bundle (sys._MEIPASS), then the source tree -- first folder with
    a complete image set wins. A merged image wins over the trio
    when both are present in the same folder.
    """
    directories = [bin_dir] if bin_dir is not None \
        else firmware_bin_dirs()
    for directory in directories:
        images = _images_in(directory)
        if images:
            return images
    return []


def esptool_command_prefix(python: str | None = None) -> list[str]:
    """How to run esptool in this form of the tool.

    Source form: ``<python> -m esptool``. Exe form: sys.executable
    is the GUI exe, not Python, so re-invoke the bundled console
    helper (falling back to the GUI exe itself) with the hidden
    --internal-esptool flag; esptool is bundled at build time.
    """
    if python:
        return [python, "-m", "esptool"]
    if is_frozen():
        exe = Path(sys.executable)
        helper = exe.parent / ESPTOOL_HELPER_NAME
        program = helper if helper.is_file() else exe
        return [str(program), ESPTOOL_FLAG]
    return [sys.executable, "-m", "esptool"]


def build_esptool_command(port: str, images: list[FlashImage],
                          python: str | None = None) -> list[str]:
    """esptool write_flash command for the selected port."""
    cmd = esptool_command_prefix(python) + [
        "--chip", "esp32s3",
        "--port", port.strip(),
        "--baud", "460800",
        "write_flash",
        "--flash_mode", "dio",
        "--flash_freq", "80m",
        "--flash_size", "16MB",
    ]
    for image in images:
        cmd += [hex(image.offset), str(image.path)]
    return cmd


def esptool_available(python: str | None = None,
                      runner=subprocess.run) -> bool:
    try:
        result = runner(
            esptool_command_prefix(python) + ["version"],
            capture_output=True, text=True, timeout=30)
    except Exception:
        return False
    return result.returncode == 0


def install_esptool(on_log, python: str | None = None,
                    runner=subprocess.run) -> bool:
    """pip install esptool, streaming a short log. True on success.

    Exe form bundles esptool and has no pip; if it is somehow
    missing there, say so instead of trying to install.
    """
    if python is None and is_frozen():
        on_log("error: 同梱esptoolを起動できませんでした。"
               "配布zipを展開し直してください。 / "
               "Could not run the bundled esptool. "
               "Please re-extract the distribution zip.")
        return False
    on_log("esptool が見つからないため pip でインストールします… / "
           "esptool not found; installing it with pip…")
    try:
        result = runner(
            [python or sys.executable, "-m", "pip", "install",
             "esptool"],
            capture_output=True, text=True, timeout=600)
    except Exception as exc:
        on_log(f"error: pip install esptool failed: {exc}")
        return False
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip()
        on_log("error: pip install esptool failed."
               + (f"\n{tail[-500:]}" if tail else ""))
        return False
    on_log("esptool をインストールしました。 / esptool installed.")
    return True


def _run_esptool_streaming(cmd: list[str], on_log,
                           popen=subprocess.Popen) -> int | None:
    """Run esptool, streaming output to on_log.

    Returns the exit code, or None if esptool could not be started
    (already logged).
    """
    on_log("$ " + " ".join(cmd))
    kwargs: dict = {}
    if os.name == "nt":
        # No flashing console window behind the GUI (exe form runs a
        # console helper exe; its output is piped to the log).
        kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = popen(cmd, stdout=subprocess.PIPE,
                     stderr=subprocess.STDOUT, text=True,
                     encoding="utf-8", errors="replace", **kwargs)
    except Exception as exc:
        on_log(f"error: esptool を起動できません: {exc} / "
               f"Could not start esptool: {exc}")
        return None
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip()
        if line:
            on_log(line)
    return proc.wait()


def flash_firmware(port: str, on_log,
                   bin_dir: Path | None = None,
                   python: str | None = None,
                   popen=subprocess.Popen,
                   runner=subprocess.run) -> bool:
    """Flash firmware/bin images to port. True on success.

    All user-facing progress goes through on_log (bilingual lines;
    the GUI adds its own localized framing around this).
    """
    if not port.strip():
        on_log("error: ESP32ポートが未選択です。 / "
               "No ESP32 port selected.")
        return False
    images = find_firmware_images(bin_dir)
    if not images:
        directory = bin_dir or firmware_bin_dir()
        on_log(
            "error: 書き込み用バイナリがありません: "
            f"{directory} に {MERGED_IMAGE_NAME}（統合イメージ）を"
            "置いてください。作り方は firmware/bin/README.md を"
            "参照。 / No firmware binary found: place "
            f"{MERGED_IMAGE_NAME} (merged image) in {directory}. "
            "See firmware/bin/README.md.")
        return False
    if not esptool_available(python, runner=runner):
        if not install_esptool(on_log, python, runner=runner):
            return False
    cmd = build_esptool_command(port, images, python)
    on_log("ファームウェアを書き込んでいます… "
           "（失敗する場合はBOOTボタンを押しながら再試行） / "
           "Flashing firmware… (if it fails, retry while holding "
           "BOOT)")
    return_code = _run_esptool_streaming(cmd, on_log, popen=popen)
    if return_code is None:
        return False
    if return_code == 0:
        on_log("ファームウェア書き込み完了。 / "
               "Firmware flashing complete.")
        return True
    on_log(f"error: 書き込みに失敗しました (exit {return_code})。"
           "BOOTボタンを押しながら接続し、もう一度試してください。"
           f" / Flashing failed (exit {return_code}). Connect "
           "while holding BOOT and try again.")
    return False


# --- Extraction: read a merged image back from a flashed board -----
#
# Layout on ESP32-S3 (ESP-IDF defaults): bootloader at 0x0, partition
# table at 0x8000 (0x1000 bytes), then NVS / phy_init, then the app
# partition (factory, normally 0x10000). Extraction reads the
# partition table first to learn the app offset/size, then reads
# 0x0..app_end in one go. The region between the end of the
# partition table (0x9000) and the app (NVS + phy_init, which hold
# board-specific state such as Wi-Fi config) is filled with 0xFF so
# nothing board-specific is cloned into the saved image; a freshly
# flashed board re-initialises NVS on first boot. Trailing 0xFF
# (the unused tail of the app partition) is trimmed to a 0x1000
# boundary. Before saving, the image must look like this firmware:
# ESP image magic 0xE9 at 0x0 and at the app offset, and the
# FIRMWARE_VERSION string present. Otherwise extraction is refused
# and nothing is saved (e.g. the board carries NX2 firmware).

PARTITION_TABLE_OFFSET = 0x8000
PARTITION_TABLE_SIZE = 0x1000
# First byte after the partition table; scrubbing starts here.
SCRUB_START = PARTITION_TABLE_OFFSET + PARTITION_TABLE_SIZE  # 0x9000
PARTITION_ENTRY_SIZE = 32
PARTITION_MAGIC = 0x50AA  # stored little-endian: AA 50
PARTITION_MD5_MAGIC = 0xEBEB
PARTITION_TYPE_APP = 0x00
PARTITION_SUBTYPE_FACTORY = 0x00
ESP_IMAGE_MAGIC = 0xE9
# Sanity bound for the app partition end (boards here are 16 MB).
MAX_FLASH_SIZE = 16 * 1024 * 1024


@dataclass(frozen=True)
class PartitionEntry:
    type: int
    subtype: int
    offset: int
    size: int
    label: str


def parse_partition_table(data: bytes) -> list[PartitionEntry]:
    """Parse an ESP-IDF partition table (32-byte entries).

    Raises ValueError on anything that does not look like a real
    partition table (bad magic, no entries).
    """
    if len(data) < PARTITION_ENTRY_SIZE:
        raise ValueError("partition table too short")
    entries: list[PartitionEntry] = []
    for start in range(0, len(data) - PARTITION_ENTRY_SIZE + 1,
                       PARTITION_ENTRY_SIZE):
        chunk = data[start:start + PARTITION_ENTRY_SIZE]
        if chunk == b"\xff" * PARTITION_ENTRY_SIZE:
            break  # erased flash: end of table
        magic, ptype, subtype, offset, size = struct.unpack(
            "<HBBII", chunk[:12])
        if magic == PARTITION_MD5_MAGIC:
            break  # MD5 checksum entry: end of table
        if magic != PARTITION_MAGIC:
            raise ValueError(
                f"bad partition entry magic 0x{magic:04X} "
                f"at table offset 0x{start:X}")
        label = chunk[12:28].split(b"\x00", 1)[0].decode(
            "ascii", errors="replace")
        entries.append(PartitionEntry(ptype, subtype, offset, size,
                                      label))
    if not entries:
        raise ValueError("no partition entries found")
    return entries


def find_app_partition(
        entries: list[PartitionEntry]) -> PartitionEntry:
    """Factory app partition, else the first app partition.

    Raises ValueError if there is no app partition at all.
    """
    apps = [e for e in entries if e.type == PARTITION_TYPE_APP]
    for entry in apps:
        if entry.subtype == PARTITION_SUBTYPE_FACTORY:
            return entry
    if apps:
        return apps[0]
    raise ValueError("no app partition found")


def build_esptool_read_command(port: str, offset: int, size: int,
                               out_path: Path,
                               python: str | None = None) -> list[str]:
    """esptool read_flash command: read_flash <offset> <size> <file>."""
    return esptool_command_prefix(python) + [
        "--chip", "esp32s3",
        "--port", port.strip(),
        "--baud", "460800",
        "read_flash",
        hex(offset), hex(size), str(out_path),
    ]


def scrub_and_trim(image: bytes, app_offset: int) -> bytes:
    """Erase NVS/phy_init (0x9000..app_offset) and trim 0xFF tail.

    The tail is trimmed to a 0x1000 boundary, keeping at least
    app_offset + 0x1000 bytes.
    """
    data = bytearray(image)
    if app_offset > SCRUB_START:
        end = min(app_offset, len(data))
        data[SCRUB_START:end] = b"\xff" * (end - SCRUB_START)
    last = len(data)
    while last > 0 and data[last - 1] == 0xFF:
        last -= 1
    keep = (last + 0xFFF) & ~0xFFF  # round up to 0x1000
    keep = max(keep, app_offset + 0x1000)
    return bytes(data[:keep])


def validate_extracted_image(image: bytes,
                             app_offset: int) -> list[str]:
    """Problems with an extracted image ([] = looks like ours)."""
    problems: list[str] = []
    if not image or image[0] != ESP_IMAGE_MAGIC:
        problems.append("bootloader magic (0xE9 at 0x0) missing")
    if (app_offset >= len(image)
            or image[app_offset] != ESP_IMAGE_MAGIC):
        problems.append(
            f"app magic (0xE9 at 0x{app_offset:X}) missing")
    if FIRMWARE_VERSION.encode() not in image:
        problems.append(f"version string {FIRMWARE_VERSION} missing")
    return problems


def extract_firmware(port: str, on_log,
                     bin_dir: Path | None = None,
                     python: str | None = None,
                     popen=subprocess.Popen,
                     runner=subprocess.run) -> bool:
    """Read firmware from an already-flashed board and save it as
    firmware/bin/<MERGED_IMAGE_NAME>. True on success.

    Refuses (saving nothing) when the board does not carry this
    firmware version. The NVS/phy_init area is scrubbed from the
    saved image, so no board-specific config is cloned.
    """
    if not port.strip():
        on_log("error: ESP32ポートが未選択です。 / "
               "No ESP32 port selected.")
        return False
    if not esptool_available(python, runner=runner):
        if not install_esptool(on_log, python, runner=runner):
            return False
    on_log("ボードからファームウェアを読み出しています… "
           "（ボードはリセットされます。失敗する場合はBOOTボタン"
           "を押しながら再試行） / Reading firmware from the "
           "board… (the board will reset; if it fails, retry "
           "while holding BOOT)")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)

        def read_flash(offset: int, size: int,
                       name: str) -> bytes | None:
            out_path = tmp_dir / name
            cmd = build_esptool_read_command(
                port, offset, size, out_path, python)
            return_code = _run_esptool_streaming(
                cmd, on_log, popen=popen)
            if return_code is None:
                return None
            if return_code != 0 or not out_path.is_file():
                on_log(
                    f"error: 読み出しに失敗しました "
                    f"(exit {return_code})。BOOTボタンを押しながら"
                    "接続し、もう一度試してください。 / Reading "
                    f"failed (exit {return_code}). Connect while "
                    "holding BOOT and try again.")
                return None
            return out_path.read_bytes()

        table = read_flash(PARTITION_TABLE_OFFSET,
                           PARTITION_TABLE_SIZE,
                           "partition-table.bin")
        if table is None:
            return False
        try:
            app = find_app_partition(parse_partition_table(table))
        except ValueError as exc:
            on_log(
                "error: パーティションテーブルを読めませんでした"
                f" ({exc})。このボードにはbedROPファームウェア"
                f"（{FIRMWARE_VERSION}）が入っていない可能性が"
                "あります。保存はしませんでした。 / Could not "
                f"read the partition table ({exc}). This board "
                "may not carry the bedROP firmware "
                f"({FIRMWARE_VERSION}); nothing was saved.")
            return False
        if (app.offset < SCRUB_START or app.size <= 0
                or app.offset + app.size > MAX_FLASH_SIZE):
            on_log(
                "error: アプリパーティションの位置が不正です "
                f"(offset 0x{app.offset:X}, size 0x{app.size:X})。"
                "保存はしませんでした。 / Implausible app "
                f"partition (offset 0x{app.offset:X}, size "
                f"0x{app.size:X}); nothing was saved.")
            return False
        on_log(f"アプリパーティション: offset 0x{app.offset:X}, "
               f"size 0x{app.size:X} / App partition: offset "
               f"0x{app.offset:X}, size 0x{app.size:X}")
        total = app.offset + app.size
        raw = read_flash(0x0, total, "flash-readback.bin")
        if raw is None:
            return False
        if len(raw) < total:
            on_log(
                f"error: 読み出しが途中で終わっています "
                f"({len(raw)} / {total} bytes)。保存はしません"
                f"でした。 / Readback was truncated ({len(raw)} / "
                f"{total} bytes); nothing was saved.")
            return False

    image = scrub_and_trim(raw, app.offset)
    problems = validate_extracted_image(image, app.offset)
    if problems:
        on_log(
            "error: このボードにはbedROPファームウェア"
            f"（{FIRMWARE_VERSION}）が入っていないようです"
            f"（{'; '.join(problems)}）。別のファームウェア"
            "（例: NX2）の可能性があります。保存はしません"
            "でした。 / This board does not appear to carry the "
            f"bedROP firmware ({FIRMWARE_VERSION}): "
            f"{'; '.join(problems)}. It may carry different "
            "firmware (e.g. NX2). Extraction refused; nothing "
            "was saved.")
        return False

    directory = bin_dir or firmware_bin_dir()
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / MERGED_IMAGE_NAME
    staging = directory / (MERGED_IMAGE_NAME + ".tmp")
    staging.write_bytes(image)
    os.replace(staging, destination)
    on_log(f"ファームウェアを保存しました: {destination} "
           f"({len(image)} bytes)。NVS領域は消去済みです。"
           "これで「ファームを書き込む」ボタンで他のボードへ"
           f"書き込めます。 / Saved firmware: {destination} "
           f"({len(image)} bytes), NVS area scrubbed. The "
           "\"Flash firmware\" button can now write it to other "
           "boards.")
    return True

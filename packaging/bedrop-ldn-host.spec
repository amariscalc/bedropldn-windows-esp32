# PyInstaller spec for the distributed Windows exe.
#
# Build (Windows, Python 3.12+):
#   pip install -r packaging/requirements-build.txt
#   pyinstaller packaging/bedrop-ldn-host.spec --noconfirm
# or just run packaging/build-exe.bat. CI does the same plus the
# ESP-IDF firmware build (.github/workflows/build-exe.yml).
#
# Form: onedir, windowed. Double-clicking bedrop-ldn-host.exe opens
# the GUI with no Python installed. Onedir (not onefile) so the
# firmware/bin folder can sit next to the exe, visible and writable:
# the GUI finds images there first, then in the bundle
# (sys._MEIPASS), then in the source tree -- see
# bedrop_host/resources.py. A firmware image saved from a board is
# written next to the exe, where onefile's temp extraction would
# have lost it.
#
# Bundled: Python, tkinter, pyserial, esptool (invoked by re-running
# this exe with --internal-esptool; see bedrop_host/entry.py).
# NOT bundled, on purpose:
#   - the `ldn` package / fixed LDN constants (excluded below; the
#     exe downloads the package from PyPI once at runtime and
#     AST-parses it -- bedrop_host/secrets.py);
#   - prod.keys, firmware dumps, world/packs, BDS (user-supplied /
#     downloaded by the tool itself, as in the source form).

import os

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
HOST = os.path.join(ROOT, "host")

datas = []
binaries = []
hiddenimports = [
    "serial",
    "serial.tools.list_ports",
    "serial.tools.list_ports_windows",
]

# esptool ships stub-flasher data files and loads target modules
# dynamically; collect everything so --internal-esptool works frozen.
for package in ("esptool", "serial"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# Prebuilt firmware images + docs, readable via sys._MEIPASS.
# build-exe.bat / CI also copy firmware/bin next to the exe.
firmware_bin = os.path.join(ROOT, "firmware", "bin")
if os.path.isdir(firmware_bin):
    for name in sorted(os.listdir(firmware_bin)):
        if name.endswith(".bin") or name == "README.md":
            datas.append(
                (os.path.join(firmware_bin, name), "firmware/bin"))
for name in ("README.md", "README.ja.md", "LICENSE"):
    path = os.path.join(ROOT, name)
    if os.path.isfile(path):
        datas.append((path, "."))

a = Analysis(
    [os.path.join(ROOT, "packaging", "entry_gui.py")],
    pathex=[HOST],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Never bundle ldn: its constants must come from the package the
    # user obtains (pip in source form, PyPI download in exe form).
    excludes=["ldn"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="bedrop-ldn-host",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX-packed exes trip antivirus heuristics
    console=False,  # windowed GUI; no console window behind it
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

# Console helper with the same entry point: the GUI re-invokes it
# with --internal-esptool so esptool output streams into the GUI log
# (the windowed GUI exe has no usable stdout). See flash.py.
# REQUIRED at runtime: without bedrop-esptool-helper.exe next to the
# GUI exe, the flash / save-from-board buttons cannot work. A
# single-exe form was considered and rejected for now (console GUI
# leaves a console window open; in-process esptool risks taking the
# GUI down with its exit/stdout handling). See README.md.
helper = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="bedrop-esptool-helper",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    helper,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="bedrop-ldn-host",
)

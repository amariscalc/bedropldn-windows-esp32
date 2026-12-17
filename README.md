# bedropldn-windows-esp32

English | [日本語](README.ja.md)

A Windows + ESP32-S3 bedROP LDN host (prototype).

It replaces bedROPldn's Linux + injection-capable Wi-Fi adapter setup
with an ESP32-S3 (LDN access point + UDP relay) and a Windows app
(BDS management + relay + GUI), so bedROP can be delivered to a
Switch 2 (Minecraft v26.62) without a modded Switch 1 host.

![GUI](docs/screenshot-en.png)

## Current status

The Windows host CLI/GUI, the ESP32 firmware prototype, the host-side
LDN session layer, and secret-material handling are implemented.
On real hardware (an online-experienced FW 23.6.0 multi-language
model, Minecraft 26.62), the full pipeline is verified: start
hosting -> world appears -> join -> 7.4 MB pack download ->
installation complete. A complete run on a target console
(FW 23.0.1 or lower) is not yet confirmed; it requires at least one
friend cached on the console.

Notes from real-hardware testing: the successful console was a
multi-language model. With Minecraft's display language set to
Japanese, the Payload runner pack fails to load after installation
("Failed to load resource pack"); with English display language it
loads. In this pre-release, only the multi-language model, which can switch the display
language to English, is supported; the Japanese domestic model is
not supported yet (instructions planned for the stable release) (its display language cannot be switched to English).
The pack itself is not bundled. To delete the pack:
opening Minecraft Settings may crash with an error. In that
case, delete the Minecraft save data from the console's
Settings -> Data Management -> Manage Save Data (note: your
worlds will also be deleted).

Implemented:
- advertiseData (240 bytes) builder and NSA ID validation
- RakNet pong query (UDP 19132)
- BDS management: download/extract the official Windows BDS
  1.26.62.1, generate server.properties, install the user-supplied
  world, start/stop
- UDP relay (localhost BDS forwarding + shallow queue)
- ESP32 firmware: NX2-based (LDN AP, static keys, USB link) plus a
  new UDP endpoint (19132) and USB relay; see firmware/README.md
- ESP32 <-> PC link (host/bedrop_host/esp_link.py; COBS+CRC32
  framing, control commands, DatagramLink implementation)
- LDN session layer (host/bedrop_host/session.py + ldn_protocol.py,
  reusing the NX2 implementation): 802.11 advertisement frames with
  the Minecraft constants + advertiseData, join authentication
  (0x88B7 + challenge verification), pairwise keys on the firmware
  side, data-key derivation/installation, ARP replies, participant
  management

Secret material (resolved):
- Key derivation needs master_key_00 / master_key_12 and the
  generation sources from prod.keys, plus fixed constants that are
  not in prod.keys: ldn_advertise_source / ldn_data_source /
  ldn_challenge_key. These are not bundled with this tool; they are
  read at runtime from the user's own `ldn` package (PyPI,
  kinnay/Yannik, GPL-3.0 -- the same package bedROPldn uses) via
  host/bedrop_host/secrets.py, which only AST-parses the source and
  never imports or executes it. The exe form does not bundle them
  either: on first use it downloads the `ldn` package (sdist) from
  PyPI, verifies its SHA-256, caches only `ldn/__init__.py` and the
  license in the user folder, and AST-parses that. Protocol 3 uses
  master_key_12 (matching the reference implementation; confirmed by
  the real-hardware join on FW 23.6.0).

Not yet done / remaining walls:
- Not confirmed on real hardware: a complete join -> pack delivery
  run on a target console (FW 23.0.1 or lower, with a cached friend)
- The exe distribution form (below) is set up, but building the exe,
  double-click startup, and real flashing on a Windows PC are not
  yet confirmed (the development environment is Linux; a Linux
  PyInstaller build verified the spec, the bundled esptool, and the
  self-test)

## Prerequisites (things you supply)

- **The exe form needs no Python** (PyInstaller bundle; double-click
  to start the GUI). Internet is needed on first hosting only, to
  fetch the `ldn` package and download BDS. Running from source
  needs **Python 3.12 or newer** (the `ldn` package needs it; older
  Python will not start). Install it from
  https://www.python.org/downloads/ with "Add python.exe to PATH"
  checked. `start-gui.bat` prefers a new Python (3.13 / 3.12) via
  the py launcher and stops with guidance if only an older one is
  found.
- Minecraft (Switch 1 edition) on the Switch 2 must be **exactly
  v26.62**. If it is below 26.62, raise it with official local
  version matching against a Switch 1 (no Switch-1-free method is
  established). Never update online: that overshoots to the latest
  version and cannot be undone.
- In this pre-release, only the multi-language model, which can switch Minecraft's
  display language to **English**, is supported. The Japanese
  domestic model is **not supported in this pre-release** (instructions planned for the stable release) (its display language cannot
  be switched to English, so the Payload runner pack fails to
  load). Set the display language to English before joining. To delete the pack: opening Minecraft Settings may
  crash with an error. In that case, delete the Minecraft save
  data from the console's Settings -> Data Management -> Manage
  Save Data (note: your worlds will also be deleted).
- `prod.keys` from your own Switch 1 (supply it yourself; not
  bundled. The tool only takes the file path and never logs its
  contents)
- The `ldn` package (the fixed LDN constants are read from it at
  runtime; not bundled. Source form: `pip install ldn`; exe form:
  fetched from PyPI automatically on first use and cached)
- A friend's NSA ID (16 hex digits; at least one friend must be
  cached on the console. Obtain it yourself, e.g. with nxapi; this
  tool does not proxy Nintendo Account authentication)
- The world + resource pack (get them yourself from the bedROP /
  bedROPldn releases; not bundled)

Pack delivery preserves the entry point. The FS privilege
escalation, kaiHEN startup, and persistence beyond that are
provided by kayvzXD's bedropFS-kaihen; see "Persistence
(bedropFS-kaihen)" below.

## Distribution form (exe)

Distribution is the exe form: extract
`bedrop-ldn-host-windows.zip` and double-click
`bedrop-ldn-host.exe` (no Python needed; pyserial,
esptool, and the firmware binary are bundled). Firmware images are
searched next to the exe in `firmware/bin/` and inside the bundle
(`sys._MEIPASS`); BDS and the `ldn` cache live in the user folder
(`%LOCALAPPDATA%\bedropldn-windows-esp32\`). Not bundled: the `ldn`
package / fixed LDN constants (fetched from PyPI on first use),
prod.keys, the world/pack, and BDS.

### About bedrop-esptool-helper.exe (do not delete it)

The distribution folder contains `bedrop-esptool-helper.exe` next to
`bedrop-ldn-host.exe` (the GUI). It is **required** for the exe
form's "Flash firmware" button:
delete it and flashing no longer works. You never double-click it
yourself; the GUI launches it automatically when flashing, so keep
it in the same folder as the GUI exe.

Why it exists: the GUI exe is a windowed build with no console and
no usable stdout. esptool reports progress and errors on stdout, so
running it inside the GUI process would leave the GUI log empty and
hide failure reasons. Instead, the same code is also built as a
console helper, launched as a separate process whose output is
piped into the GUI log. A single-exe form was considered (building
the GUI as a console app, or running esptool in-process), but the
first would leave a console window behind the GUI at all times, and
the second risks esptool's exit handling and stdout redirection
taking the GUI down with it, so the helper stays separate for now.
It shares the same onedir bundle as the GUI, so the extra size is
small.

Building (Windows, Python 3.12+):

```
packaging\build-exe.bat
```

This produces `dist\bedrop-ldn-host\bedrop-ldn-host.exe` and
`dist\bedrop-ldn-host-windows.zip` (see
`packaging/bedrop-ldn-host.spec` and
`packaging/requirements-build.txt`). GitHub Actions
(`.github/workflows/build-exe.yml`) builds the firmware in the
ESP-IDF v6.1.1 container, merges it into one image, then builds the
exe on a Windows runner, bundles everything, smoke-tests it
(`--internal-esptool version` / `--self-test`), and uploads the zip
as an artifact; `v*` tags also attach it to the GitHub Release.

## Usage

Normally everything is done from the GUI:

1. Exe form: double-click `bedrop-ldn-host.exe` (source form:
   double-click `start-gui.bat`; Python 3.12+ required,
   dependencies install automatically). In exe form, keep
   `bedrop-esptool-helper.exe` in the same folder (deleting it
   breaks firmware flashing).
2. Connect the ESP32-S3 to the native USB socket (not the UART
   socket). The port is auto-detected; use "Refresh" or manual
   selection if it picks the wrong one.
3. Press "Flash firmware" (bundled 0.2.0-bedrop binary; if it fails, retry while holding BOOT).
4. Set prod.keys, the world folder (bedROPldn's `save`), the
   friend's NSA ID, and the channel, then press "Start hosting".
5. Set Minecraft's display language to English. Then open Local
   Wireless in Minecraft on the Switch 2, join the world that
   appears, receive the pack, and leave the world. Stop hosting
   from the GUI. (With Japanese display language, the Payload
   runner pack fails to load. To delete the pack: opening
   Minecraft Settings may crash with an error. In that case,
   delete the Minecraft save data from the console's Settings ->
   Data Management -> Manage Save Data; note that your worlds
   will also be deleted.)

The GUI switches between Japanese and English and has "Hosting" and
"Guide" tabs. Links in the guide open in the browser, and the
command examples reflect your inputs (port, paths, channel, NSA ID).
Because the NSA ID appears in the command example, take care with
screen sharing, screenshots, and clipboard contents (the NSA ID is
never saved to a file or written to the log). The prod.keys and
world folder locations (and the channel) are saved to
%LOCALAPPDATA%\bedropldn-windows-esp32\settings.json and restored on
next launch (paths that no longer exist revert to empty).

Internal flow: prerequisite checks -> BDS download/configure/start
-> RakNet pong query -> advertiseData construction -> ESP32
connection -> LDN session start (advertisement, join-auth wait) ->
UDP relay -> join/leave display. Internet is needed on first
hosting only, to fetch the ldn package and BDS.

### CLI form (developers / advanced users)

Prerequisite check only (shows advertiseData):

```
cd host
python -m bedrop_host --nsa-id <16 hex digits> --prod-keys <path to prod.keys> --dry-run
```

Hosting:

```
pip install pyserial ldn
python -m bedrop_host --nsa-id <16 hex digits> --prod-keys <path> ^
    --world-dir <world folder> --serial-port COM5
```

Options: `--channel 1|6|11` (default 6), `--world-name`,
`--host-name`, `--server-dir`, `--port`. Errors for missing
prerequisites include remedies. prod.keys contents and key material
never appear in logs. Ctrl+C to stop.

Tests (202):

```
PYTHONPATH=host python -m unittest discover -s tests -v
```

The ESP32 firmware is bundled
(firmware/bin/bedrop-firmware-0.2.0-bedrop.bin merged image plus
the original trio) and can be written with the GUI's "Flash
firmware" button. firmware/bin/README.md for regeneration steps and
firmware/README.md for build steps and unverified items.

## Persistence (bedropFS-kaihen)

Beyond pack delivery, FS privilege escalation, kaiHEN startup, and
persistence (semi-untethered: after one install, Play alone reaches
kaiHEN, no PC/ESP32) are provided by kayvzXD's bedropFS-kaihen.
This tool does not bundle it. Obtain it yourself from
https://github.com/kayvzXD/bedropFS-kaihen and point the GUI's
persistence section at that folder; the GUI validates the prebuilt
`dist/persist/` artifacts and sends the install/uninstall payload
to the runner (TCP 9026) while Minecraft shows "Awaiting payload".
A brick-risk confirmation dialog appears every time.

Two send methods: **ESP32 offline** (recommended) -- with the new
firmware (0.2.0-bedrop) flashed, press "Start offline AP" in the
GUI and the ESP32 raises an isolated AP (SSID `bedrop-offline`,
password `bedrop1234`, DHCP, no NAT). Join the console to that
SSID and the payload is relayed PC -> USB -> ESP32 -> console:9026
without the console ever touching the internet (the
DHCP-assigned IP fills into the GUI automatically; exclusive with
LDN hosting). Or normal LAN (PC and console on the same LAN).
The offline send is unverified on real hardware.

Warning: bricking is possible; a failed wave may write to an
unknown heap address and the risk is not zero. Read
https://github.com/kayvzXD/bedropFS-kaihen/blob/main/BRICK_RISKS.md
first. Target: firmware 23.0.1 or lower and Minecraft exactly
26.62, with a cached friend and the kaiHEN files on the SD card.

Not yet verified: a full run has not been tested on the author's
consoles (the 23.0.1-or-lower units have no cached friend; the
units with a cached friend are on 23.6.0, out of scope).

## Credits

- Belopode -- bedROPldn (LDN host method; source of the
  advertiseData format and constants)
  https://github.com/Belopode/bedROPldn
- falsidge -- bedROP (packaging / installer)
  https://github.com/falsidge/bedROP
- Gezine -- the original exploit
- safenut -- custom panorama / in-game UI
- kinnay / Yannik -- the ldn package (GPL-3.0); source of the fixed
  LDN constants and reference for key derivation (master_key_12 for
  protocol 3)
  https://github.com/kinnay/LDN

- kayvzXD -- bedropFS-kaihen (FS + kaiHEN port and
  persistence; see its README for upstream credits)
  https://github.com/kayvzXD/bedropFS-kaihen

This tool's code was written independently, referencing the
advertiseData format and constants; no bedROP / bedROPldn code was
copied.

## License policy

To be released under GPL-3.0 (matching bedROPldn). The full LICENSE
text will be bundled when preparing the public release. prod.keys,
Nintendo firmware, game dumps, and the world/pack are never bundled
or redistributed in any form.

## ESP32-S2 Mini port

A port for the LOLIN S2 Mini (ESP32-S2FN4R2) is available: see [docs/s2-mini-port.md](docs/s2-mini-port.md).

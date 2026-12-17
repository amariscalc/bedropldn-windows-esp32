# bedropldn-windows-esp32 — ESP32-S2 Mini port

Windows + **ESP32-S2 Mini** bedROP LDN host for Switch 2 (Minecraft 26.62).

This fork ports the firmware to the **LOLIN S2 Mini** (ESP32-S2FN4R2: 4 MB flash,
2 MB quad PSRAM, native USB). The Windows host, BDS management and LDN session
layer are unchanged from upstream.

## Verified configuration

- Console: Switch 2, firmware **23.0.1**
- Game: Minecraft Bedrock **1.26.62** (Switch 1 edition + local update)
- Display language: **English**
- Console model: multi-language (Japanese domestic model not supported)
- A cached friend NSA ID
- Board: LOLIN S2 Mini (ESP32-S2FN4R2)

Verified end-to-end on real hardware: LDN access point + advertisements ->
Switch 2 join -> ~7.4 MB pack download -> Payload Runner installation complete
(12/12 files).

Persistence (optional) is verified with kayvzXD/bedropFS-kaihen + kaiHEN
20261201.1 (hbmenu boots). See the Persistence section below.

## Requirements

- Windows PC with Python 3.12+
- LOLIN S2 Mini board with USB-C data cable
- Switch 2 on firmware 23.0.1
- Minecraft Bedrock 1.26.62 (Switch 1 edition)
- Minecraft display language set to English
- prod.keys from your own Switch 1 (not bundled)
- The ldn PyPI package (host uses it; not bundled)
- A friend NSA ID (16 hex digits; at least one friend cached)
- World + resource pack from bedROP / bedROPldn releases (not bundled)

## 1. Flash the ESP32-S2 Mini

Prebuilt merged firmware:

    firmware/bin/bedrop-firmware-s2-0.2.0-bedrop.bin

Put the board in bootloader mode:

1. Hold BOOT
2. Tap RESET
3. Release BOOT

Then flash from Windows PowerShell (replace COMx; bootloader appears as 303a:0002):

    python -m esptool --chip esp32s2 -p COMx -b 460800 write_flash 0x0 firmware/bin/bedrop-firmware-s2-0.2.0-bedrop.bin

After flashing, press RESET once. The board re-enumerates as a TinyUSB CDC device
(303a:4001) and gets a new COM port. Use that port for the host.

Note: the GUI "Flash firmware" button and exe packaging in this fork still target
the original ESP32-S3 image. For S2 Mini use the esptool command above.

## 2. Install and run the host

From source:

    py -3.12 -m pip install --user pyserial ldn
    cd C:\path\to\bedropldn-windows-esp32\host
    py -3.12 -m bedrop_host --nsa-id <16 hex> --prod-keys C:\path\prod.keys --world-dir "C:\path\to\world\save" --serial-port COMx

--world-dir must point to the world folder containing level.dat (usually the
folder inside minecraftWorlds). Other options: --channel 1|6|11 (default 6),
--world-name, --host-name.

First run needs internet to download ldn and BDS 1.26.62.1.

From source GUI:

    cd C:\path\to\bedropldn-windows-esp32
    start-gui.bat

Select the S2 Mini CDC COM port, set prod.keys, world folder, friend NSA ID and
channel, then Start hosting.

On the Switch 2: Minecraft -> English display language -> Local Wireless -> join
the world -> receive the pack -> leave the world.

## Notes and caveats

- The LDN access point is hidden (ssid_hidden = 1), so it does not appear in
  normal Wi-Fi lists; use Local Wireless in Minecraft.
- With Japanese display language the Payload runner pack may fail to load
  ("Failed to load resource pack"). Set Minecraft to English.
- Opening Minecraft Settings with the pack installed may crash; to delete the
  pack, delete Minecraft save data from the console settings (this also deletes
  your worlds).
- Do not update Minecraft online above 26.62.
- Prebuilt S2 image: firmware/bin/bedrop-firmware-s2-0.2.0-bedrop.bin.
  Source build requires ESP-IDF v6.1.1.

## Persistence (optional)

Semi-untethered kaiHEN is provided separately by kayvzXD/bedropFS-kaihen:
https://github.com/kayvzXD/bedropFS-kaihen

Verified configuration for this port:

- Switch 2 firmware 23.0.1
- Minecraft 1.26.62
- kaiHEN 20261201.1 from ouncebrew/kaihen (hen/main = 224355, system.json = 1367)
- SD card with /kaihen/bin/bootstrap.bin, ro/main, hen/main, game/main,
  attach/subsdk, system.json, /kaihen/lib/*, hbmenu.nro,
  switch/ounceshell/ounceshell.nro
- Do not put kaihen-civswitch.json or civswitchfs-skipcheck on the SD for this
  configuration

Known issue: kaiHEN 20261201 (hen/main = 224304) hangs at the bootstrap stage
with "BS-disposable probe failed" / "bootstrap thread did not exit in time".
Use 20261201.1.

Persistence and FS escalation carry a real brick risk. Read BRICK_RISKS.md from
bedropFS-kaihen before using it. If you see STATE IS UNSAFE or STATE IS UNKNOWN,
hard reboot by holding Power for 15 seconds.

## Credits

- Belopode — bedROPldn (LDN host method; advertiseData format/constants)
- falsidge — bedROP (packaging/installer)
- Gezine — original exploit
- safenut — custom panorama / in-game UI
- kinnay / Yannik — ldn package (GPL-3.0)
- kayvzXD — bedropFS-kaihen (FS + kaiHEN port and persistence)
- kazumogux — bedropldn-windows-esp32 upstream

ESP32-S2 Mini port: Alberto Antonio Mariscal.

## License

GPL-3.0. See [LICENSE](LICENSE). prod.keys, Nintendo firmware, game dumps, the
world and the pack are never bundled or redistributed.

See also [docs/s2-mini-port.md](docs/s2-mini-port.md) for technical details.

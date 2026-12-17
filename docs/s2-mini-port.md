# ESP32-S2 Mini port

This fork adds support for the **LOLIN S2 Mini** (ESP32-S2FN4R2: 4 MB flash,
2 MB quad PSRAM) alongside the original ESP32-S3 target.

## Verified on real hardware

Full LDN pipeline on a Switch 2 (multi-language model, Minecraft v26.62,
English display language, cached friend NSA ID):

- LDN access point + 802.11 advertisement frames
- Switch 2 join
- ~7.4 MB pack download
- Payload Runner installation complete (12/12 files)
- Persistence via kaiHEN 20261201.1 + bedropFS-kaihen (hbmenu boots)

## What changed vs upstream

- `firmware/sdkconfig.defaults`: ESP32-S2 target, 4 MB flash, quad PSRAM 40 MHz,
  unicore, TinyUSB CDC, reduced lwIP, PSRAM BSS allowed.
- `firmware/main/usb_link.c`: rewritten for TinyUSB CDC-ACM (S2 has USB OTG,
  no USB Serial/JTAG). Calls `tusb_cdc_acm_init()` after
  `tinyusb_driver_install()`. COBS/CRC framing unchanged. Static `wire`/`accum`
  moved to PSRAM via `EXT_RAM_BSS_ATTR`.
- `firmware/main/radio_ap.c`, `firmware/main/static_key.c`: task pinning
  changed from core 1 to `tskNO_AFFINITY` (S2 is single-core).
- `firmware/main/CMakeLists.txt`, `firmware/main/idf_component.yml`: TinyUSB
  dependency, removed USB Serial/JTAG driver.
- `host/bedrop_host/esp_link.py`: sends an initial `0x00` delimiter when opening
  the serial port to flush stale bytes in the firmware COBS decoder.

## Build from source

Requires ESP-IDF v6.1.1 (pinned by `firmware/CMakeLists.txt`).

    . $IDF_PATH/export.sh
    cd firmware
    idf.py set-target esp32s2
    idf.py build
    idf.py merge-bin

## Flash prebuilt binary

Put the board in bootloader mode (**hold BOOT, tap RESET, release BOOT**) and
flash the merged image at `0x0`:

    python -m esptool --chip esp32s2 -p <PORT> -b 460800 \
      write_flash 0x0 firmware/bin/bedrop-firmware-s2-0.2.0-bedrop.bin

Or flash the individual images:

    python -m esptool --chip esp32s2 -p <PORT> -b 460800 \
      write_flash --flash_mode dio --flash_freq 80m --flash_size 4MB \
      0x1000 bootloader.bin 0x8000 partition-table.bin 0x10000 bedrop_esp32_radio.bin

USB IDs:

- `303a:0002` = ROM bootloader (flashing)
- `303a:4001` = TinyUSB CDC (host link, e.g. COM8)

## Host

Use the host from this repo (it includes the `esp_link.py` flush fix). Same
requirements as upstream:

- Switch 2 multi-language model
- Minecraft exactly v26.62
- Minecraft display language set to English
- cached friend NSA ID
- BDS 1.26.62.1, world/pack, `prod.keys` supplied by the user (not bundled)

Run:

    py -3.12 -m bedrop_host --nsa-id <16 hex> --prod-keys <path> \
      --world-dir <save folder> --serial-port COM8

## Persistence (optional, separate project)

Semi-untethered kaiHEN persistence is provided by `kayvzXD/bedropFS-kaihen`,
not this repo. Verified configuration:

- Switch 2 FW 23.0.1
- Minecraft 1.26.62 (Switch 1 edition + local update)
- kaiHEN **20261201.1** from `ouncebrew/kaihen` (`hen/main` = 224355,
  `system.json` = 1367)
- SD without `kaihen-civswitch.json` or `civswitchfs-skipcheck`

Known issue: kaiHEN `20261201` (hen/main 224304) hangs at the `bootstrap`
stage (`BS-disposable probe failed` / `bootstrap thread did not exit in
time`). Use `20261201.1`.

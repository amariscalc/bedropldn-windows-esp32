> **ESP32-S2 Mini port (LOLIN S2 Mini / ESP32-S2FN4R2)**
> このフォークは ESP32-S2 Mini 向けに移植されています。フラッシュ手順・要件・検証済み構成は
> [../../docs/s2-mini-port.md](../../docs/s2-mini-port.md) と [../../README.md](../../README.md) を参照してください。
> 以下は元の ESP32-S3 向け説明です（参考として残しています）。
>
> This fork targets the ESP32-S2 Mini. For S2 Mini flashing, requirements and verified configuration see
> [../../docs/s2-mini-port.md](../../docs/s2-mini-port.md) and [../../README.md](../../README.md).
> The text below is the original ESP32-S3 documentation, kept for reference.

# 書き込み済みバイナリ置き場 / Prebuilt firmware images

GUIの「ファームを書き込む」ボタンは、ここに置かれたバイナリを
esptool（exe版は同梱、ソース版はpipで自動インストール）で
ESP32-S3へ書き込みます。
exe版では、exeの隣の `firmware/bin/` → exe内蔵
（`sys._MEIPASS`）→ ソースツリーの順に探します。GitHub Actionsの
exeビルド（`.github/workflows/build-exe.yml`）はESP-IDFで
ファームもビルドして同梱します。

The GUI's "Flash firmware" button writes the binary placed here to
the ESP32-S3 via esptool (bundled in the exe form, auto-installed
with pip in the source form).
In exe form the search order is `firmware/bin/` next to the exe,
then inside the exe bundle (`sys._MEIPASS`), then the source tree.
The GitHub Actions exe build
(`.github/workflows/build-exe.yml`) also builds the firmware
with ESP-IDF and bundles it.

## 現在の状態 / Status

**バイナリ同梱済みです。** 統合イメージ
`bedrop-firmware-0.2.0-bedrop.bin`（bootloader 0x0 /
partition-table 0x8000 / app 0x10000、NVS領域は消去済み）と
元の3点（`bootloader.bin` / `partition-table.bin` /
`bedrop_esp32_radio.bin`）が入っています。通常の利用者は
GUIの「ファームを書き込む」ボタンを押すだけです。

**Binaries are bundled**: the merged image
`bedrop-firmware-0.2.0-bedrop.bin` (bootloader 0x0 /
partition-table 0x8000 / app 0x10000, NVS erased) plus the
original trio. End users just press the GUI's "Flash firmware"
button.

## 再生成（開発者向け）/ Regenerating (developers)

- ESP-IDF v6.1.xでビルドして下記A/Bの形で置き換える。

- Build with ESP-IDF v6.1.x and replace the files as in A/B below.

## 置き方A: 統合イメージ（推奨）/ Option A: merged image (preferred)

`firmware/` でビルド後、統合イメージを作ってこの名前で置く:

```
cd firmware
idf.py set-target esp32s3
idf.py build
python -m esptool --chip esp32s3 merge_bin -o bin\bedrop-firmware-0.2.0-bedrop.bin --flash_mode dio --flash_freq 80m --flash_size 16MB 0x0 build\bootloader\bootloader.bin 0x8000 build\partition_table\partition-table.bin 0x10000 build\bedrop_esp32_radio.bin
```

（esptoolのバージョンにより `merge_bin` / `merge-bin` の表記が
異なる場合があります。）

## 置き方B: ビルド成果物3点 / Option B: the three build outputs

ビルド後の次の3ファイルをそのままこのフォルダへコピーする:

- `build\bootloader\bootloader.bin` → `bootloader.bin`（0x0）
- `build\partition_table\partition-table.bin` → `partition-table.bin`（0x8000）
- `build\bedrop_esp32_radio.bin` → `bedrop_esp32_radio.bin`（0x10000）

両方ある場合は統合イメージ（A）が優先されます。

## 書き込み時の注意 / Flashing notes

- ボードは**ネイティブUSB側ソケット**で接続し、GUIでそのCOM
  ポートを選択してください。
- 書き込みに失敗する場合は、BOOTボタンを押しながら接続して
  再試行してください。
- ファームウェアに秘密情報は含まれません（鍵はホストから
  セッションごとに受け取りRAMのみ）。

## ESP32-S2 Mini

`bedrop-firmware-s2-0.2.0-bedrop.bin` is a merged image for the LOLIN S2 Mini (ESP32-S2FN4R2, 4 MB flash, 2 MB PSRAM). Flash at `0x0` with esptool `--chip esp32s2`.

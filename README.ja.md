> **ESP32-S2 Mini port**: このフォークは LOLIN S2 Mini (ESP32-S2FN4R2) 向けです。フラッシュ手順と要件は [docs/s2-mini-port.md](docs/s2-mini-port.md) と README.md を参照してください。以下は元の ESP32-S3 向け説明です。

# bedropldn-windows-esp32

[English](README.md) | 日本語

Windows + ESP32-S3 版 bedROP LDN ホスト（試作中）。

Linux + injection 対応 Wi-Fi アダプタを必要とする bedROPldn の方式を、
ESP32-S3（LDN AP + UDP 中継）と Windows アプリ（BDS 管理 + 中継 + GUI）
で置き換えることを目指す。改造済み Switch 1 なしで、Switch 2
（Minecraft v26.62）へ bedROP を配るためのツール。

![GUI](docs/screenshot-ja.png)

## 現在の状態

Windows 側ホスト CLI / GUI、ESP32 ファームウェア試作、ホスト側
LDN セッション層、秘密素材の取得まで実装済み。実機では
オンライン経験のある FW 23.6.0 機（多言語版、Minecraft 26.62）で、
ホスティング開始→ワールド表示→参加→パック 7.4MB
ダウンロード→インストール完了まで確認済み
（パイプライン検証済み）。対象機（FW 23.0.1 以下）での
参加〜パック配信の完走は未確認で、本体にキャッシュ済みの
フレンドが前提になる。

実機で判明した注意点: 成功した本体は多言語版で、Minecraft の
表示言語が日本語だと、インストール後に
「リソースパックの読み込みに失敗しました」となり、
Payload runner パックが読み込めない。英語表示だと読み込める。
preリリースでは表示言語を英語にできる多言語版のみ対応で、日本国内版は
未対応。正式リリースでは対応手順を記載予定（表示言語を英語にできないため）。
パック自体は同梱しない。パックを消すとき、Minecraftの
設定に入るとエラーで落ちる場合がある。その場合は本体の
設定→データ管理→セーブデータの管理からMinecraftの
セーブデータを削除する（ワールドも消えるので注意）。

実装済み:
- advertiseData（240 バイト）ビルダー、NSA ID 検証
- RakNet pong 照会（UDP 19132）
- BDS 管理: 公式 Windows 版 1.26.62.1 のダウンロード・展開、
  server.properties 生成、ユーザー指定ワールドの配置、起動/停止
- UDP 中継（localhost BDS 転送 + 浅いキュー）
- ESP32 ファームウェア: NX2 ベース（LDN AP・静的鍵・USB リンク）
  + 新規 UDP 終端（19132）・USB 中継。詳細は firmware/README.md
- ESP32 ⇔ PC リンク実装（host/bedrop_host/esp_link.py。
  COBS+CRC32 フレーミング、制御コマンド、DatagramLink 実装）
- LDN セッション層（host/bedrop_host/session.py +
  ldn_protocol.py。NX2 の自前実装を流用）: Minecraft 定数 +
  advertiseData を載せた 802.11 広告フレーム構築、join 認証
  （0x88B7 + チャレンジ検証）、pairwise はファーム側、
  data key 導出・設置、ARP 応答、参加者管理

秘密素材の取得（解消済み）:
- 鍵導出には prod.keys 内の master_key_00 / master_key_12 /
  生成ソースに加え、prod.keys に無い固定定数
  ldn_advertise_source / ldn_data_source / ldn_challenge_key が
  必要。これらは本ツールに同梱せず、利用者が自分で入れた
  `ldn` パッケージ（PyPI、kinnay/Yannik、GPL-3.0。bedROPldn が
  使うものと同じ）から実行時に読み取る
  （host/bedrop_host/secrets.py。ast 解析のみで import・実行は
  しない）。exe版も同梱はせず、初回使用時に PyPI から `ldn`
  パッケージ（sdist）を取得して SHA-256 を照合し、
  `ldn/__init__.py` とライセンスだけをユーザーフォルダに
  キャッシュして ast 解析する。protocol 3 では master_key_12 を
  使う（参照実装に合わせた。FW 23.6.0 機の実機参加で確認済み）。

未実装・残る壁:
- 実機未確認: 対象機（FW 23.0.1 以下、キャッシュ済みフレンド有り）
  での参加〜パック配信の完走
- exe配布形（下記）は構成・手順まで整備済みだが、Windows実機での
  exeビルド・ダブルクリック起動・実書き込みは未確認
  （開発環境はLinuxのため。Linux版PyInstallerビルドで
  spec・同梱esptool・自己診断までは確認済み）

## 前提（利用者側で用意するもの）

- **exe版は Python 不要**（PyInstaller同梱。ダブルクリックで
  GUI起動）。初回ホスティング時だけ、`ldn` パッケージ取得と
  BDSダウンロードのためインターネット接続が必要。
  ソース版は **Python 3.12 以上**（`ldn` パッケージの要件。
  古い Python では起動しない）。無い場合は
  https://www.python.org/downloads/ から 3.12 以上を入れ、
  インストール時に「Add python.exe to PATH」にチェックする。
  `start-gui.bat` は py ランチャー経由で新しい Python
  （3.13 / 3.12）を優先して探し、3.12 未満しか無ければ案内を
  表示して止まる。
- Switch 2 の Minecraft（Switch 1 版）が **v26.62 ちょうど**であること。
  26.62 より下の場合は、Switch 1 との公式ローカルバージョン合わせで
  上げること（Switch 1 なしで上げる方法は現時点で確立していない）。
  オンライン更新は最新版へ行き過ぎて戻せないため使わないこと。
- preリリースでは表示言語を**英語**にできる多言語版のみ対応。日本国内版は
  **未対応**で、正式リリースでは対応手順を記載予定（表示言語を英語にできず、日本語表示だと
  Payload runner パックが読み込めず「リソースパックの読み込みに
  失敗しました」になる）。参加前に表示言語を英語にすること。パックを消したい場合は
  Minecraftの設定に入るとエラーで落ちる場合がある。
  その場合は本体の設定→データ管理→セーブデータの管理から
  Minecraftのセーブデータを削除する
  （ワールドも消えるので注意）。
- Switch 1 の `prod.keys`（自分の本体から用意する。同梱しない。
  本ツールはパス指定のみで、中身をログに出さない）
- `ldn` パッケージ（固定 LDN 定数を実行時にここから読む。
  本ツールには同梱しない。ソース版は `pip install ldn`、
  exe版は初回に PyPI から自動取得してキャッシュする）
- フレンドの NSA ID（16 桁 hex。本体にキャッシュ済みのフレンドが
  最低 1 人必要。取得は nxapi 等で自分で行う。本ツールは
  Nintendo Account 認証を代行しない）
- ワールド + リソースパック（bedROP / bedROPldn のリリースから
  自分で取得する。同梱しない）

パック導入で入口を温存し、その先のFS権限昇格・kaiHEN起動・
常駐化はkayvzXDさんのbedropFS-kaihenが担います。
下の「常駐化（bedropFS-kaihen）」を参照してください。

## 配布形（exe）

配布は exe 形を想定する: `bedrop-ldn-host-windows.zip` を展開し、
`bedrop-ldn-host.exe` をダブルクリックするだけ（Python不要。pyserial / esptool / ファームバイナリ同梱）。
ファームバイナリは exe の隣の `firmware/bin/` と exe 内蔵
（`sys._MEIPASS`）の両方から探し、BDS と `ldn` キャッシュはユーザーフォルダ
（`%LOCALAPPDATA%\bedropldn-windows-esp32\`）に置かれる。
同梱しないもの: `ldn` パッケージ／固定LDN定数（初回にPyPIから
取得）、prod.keys、ワールド/パック、BDS。

### bedrop-esptool-helper.exe について（消さないでください）

配布フォルダには `bedrop-ldn-host.exe`（GUI 本体）と並んで
`bedrop-esptool-helper.exe` が入っている。これは exe 版で
「ファームを書き込む」ボタンを
使うために**必要なファイル**で、消すと書き込みができない。
直接ダブルクリックして使うものではないが、GUI が書き込み時に
自動で起動するので、同じフォルダに置いたままにすること。

理由: GUI 本体はコンソール窓を出さない windowed 形式で、
標準出力を持たない。書き込みに使う esptool は進捗やエラーを
標準出力へ出す前提のツールなので、GUI 本体の中でそのまま
実行すると出力が GUI ログへ流せず、失敗理由も見えなくなる。
そのため、同じコードをコンソール形式でビルドしたヘルパーを
別プロセスで起動し、出力をパイプで受けて GUI ログに表示する
形にしている。単一 exe 化（GUI 本体をコンソール形式にする／
esptool を GUI プロセス内で実行する）も検討したが、前者は
GUI の後ろにコンソール窓が常時出てしまい、後者は esptool の
終了処理や標準出力の差し替えが GUI 本体を巻き込む恐れがある
ため、現時点ではヘルパー分離のままにしている。ヘルパーは
本体と同じ同梱物（onedir）を共有するので、サイズの追加は
小さい。

ビルド方法（Windows、Python 3.12+）:

```
packaging\build-exe.bat
```

`dist\bedrop-ldn-host\bedrop-ldn-host.exe` と
`dist\bedrop-ldn-host-windows.zip` ができる
（構成は `packaging/bedrop-ldn-host.spec`、依存は
`packaging/requirements-build.txt`）。
GitHub Actions（`.github/workflows/build-exe.yml`）では
ESP-IDF v6.1.1 コンテナでファームをビルドして統合イメージ化し、
Windows ランナーで exe をビルド・同梱・自己診断
（`--internal-esptool version` / `--self-test`）して zip を
artifact 化する。`v*` タグでは GitHub Release にも添付する。

## 使い方

通常はGUI操作だけで完結する:

1. exe版は `bedrop-ldn-host.exe` をダブルクリック
   （ソース版は `start-gui.bat` をダブルクリック。
   Python 3.12以上が必要で、依存関係は自動で入る）。
   exe版では `bedrop-esptool-helper.exe` を同じフォルダに
   置いたままにすること（消すとファーム書き込みができない）。
2. ESP32-S3をネイティブUSB側のソケットに接続する
   （UART側ではない）。ポートは自動検出され、違う場合は
   「再検出」か手動選択。
3. 「ファームを書き込む」を押す（同梱バイナリ
   0.2.0-bedrop。失敗時はBOOTを押しながら再試行）。
4. prod.keys、ワールドフォルダ（bedROPldnのsave）、
   フレンドのNSA ID、チャンネルを設定し、
   「ホスティング開始」を押す。
5. Minecraftの表示言語を英語にしてから、
   Switch 2のMinecraftでLocal Wirelessを開き、表示された
   ワールドに参加し、パックを受け取ったらワールドを抜ける。
   終了はGUIの「停止」。（日本語表示だとPayload
   runnerパックが読み込めない。パックを消すとき設定に
   入るとエラーで落ちる場合がある。その場合は本体の
   設定→データ管理→セーブデータの管理からMinecraftの
   セーブデータを削除する。ワールドも消えるので注意。）

GUIは日本語／英語切り替え、「ホスティング」／「手順ガイド」
タブ付き。手順ガイド内のURL・参照先はクリックで開き、
コマンド例には入力値（ポート・パス・チャンネル・NSA ID）が
反映される。NSA IDがコマンド例に表示されるため、画面共有・
スクリーンショット・クリップボードの取り扱いに注意
（NSA IDはファイル保存・ログ出力されない）。
prod.keysとワールドフォルダの場所（とチャンネル）は
%LOCALAPPDATA%\bedropldn-windows-esp32\settings.json に保存され、
次回起動時に自動で読み込まれる（存在しないパスは空欄に戻る）。

内部の流れ: 前提チェック → BDSダウンロード/設定/起動 →
RakNet pong照会 → advertiseData構築 → ESP32接続 →
LDNセッション開始（広告・join認証待ち）→ UDP中継 →
参加/離脱表示。初回ホスティング時だけ、ldnパッケージと
BDSの取得にインターネット接続が必要。

### CLI版（開発者・上級者向け）

前提チェックのみ（advertiseData表示）:

```
cd host
python -m bedrop_host --nsa-id <16桁hex> --prod-keys <prod.keysのパス> --dry-run
```

ホスティング:

```
pip install pyserial ldn
python -m bedrop_host --nsa-id <16桁hex> --prod-keys <パス> ^
    --world-dir <ワールドフォルダ> --serial-port COM5
```

オプション: `--channel 1|6|11`（既定6）、`--world-name`、
`--host-name`、`--server-dir`、`--port`。
前提不足のエラーには対処法が付く。prod.keysの中身や鍵素材は
ログに出ない。終了はCtrl+C。

テスト（202 件）:

```
PYTHONPATH=host python -m unittest discover -s tests -v
```

ESP32ファームウェアは同梱済み
（firmware/bin/bedrop-firmware-0.2.0-bedrop.bin 統合イメージ＋
元の3点）で、GUIの「ファームを書き込む」ボタンで書ける
開発者向けの再生成手順は
firmware/bin/README.md、ビルド手順・未検証事項は
firmware/README.md参照。

## 常駐化（bedropFS-kaihen）

パック導入の先、FS権限昇格・kaiHEN起動・常駐化（一度入れれば
次回からはPlayだけでkaiHENまで進み、PC／ESP32不要）は
kayvzXDさんのbedropFS-kaihenが担います。このツールは同梱しません。
https://github.com/kayvzXD/bedropFS-kaihen から自分で取得し、
GUIの常駐化セクションでそのフォルダを指定してください。
GUIはビルド済み`dist/persist/`成果物を検証し、Minecraftが
「Awaiting payload」表示の間にインストール／解除ペイロードを
runner（TCP 9026）へ送ります。ブリックリスク確認ダイアログは
毎回出ます。

送信方法は2つあります。推奨は**ESP32オフライン**です: 新しい
ファームウェア（0.2.0-bedrop）を書き込んだESP32でGUIの
「オフラインAP開始」を押すと、隔離AP（SSID `bedrop-offline`、
パスワード `bedrop1234`、DHCP、NATなし）が立ちます。本体を
そのSSIDに接続すれば、インターネットに触れずに
PC→USB→ESP32→本体:9026と中継して送れます（DHCP割当IPは
GUIへ自動入力されます。LDNホスティングとは排他です）。
もう1つは通常LAN経由（PCと本体を同じLANに置く）です。
オフライン送信は実機未確認です。

警告: ブリックの可能性があります。失敗したwaveはヒープの未知の
アドレスに書き込む場合があり、リスクはゼロではありません。必ず
https://github.com/kayvzXD/bedropFS-kaihen/blob/main/BRICK_RISKS.md
を読んでください。対象はFW 23.0.1以下＋Minecraft 26.62ちょうど、
キャッシュ済みフレンドとSDカード内のkaiHENファイルが前提です。

未検証: かずまの本体では完走テストができていません
（23.0.1以下機にフレンドキャッシュがなく、フレンドキャッシュの
ある機は23.6.0で対象外）。

## クレジット

- Belopode — bedROPldn（LDN ホスト方式、advertiseData 形式・定数の出典）
  https://github.com/Belopode/bedROPldn
- falsidge — bedROP（パッケージ化・インストーラ）
  https://github.com/falsidge/bedROP
- Gezine — 元の exploit
- safenut — カスタムパノラマ・ゲーム内 UI
- kinnay / Yannik — ldn パッケージ（GPL-3.0）。固定 LDN 定数の
  取得元であり、鍵導出方式（protocol 3 で master_key_12）の参照
  https://github.com/kinnay/LDN

- kayvzXD — bedropFS-kaihen（FS＋kaiHEN移植・常駐化。
  上流クレジットは同リポジトリのREADME参照）
  https://github.com/kayvzXD/bedropFS-kaihen

本ツールのコードは、advertiseData の形式と定数を参考に独立に
書かれたもので、bedROP / bedROPldn のコードはコピーしていない。

## ライセンス方針

GPL-3.0 で公開する方針（bedROPldn が GPL-3.0 であることに合わせる）。
LICENSE ファイル全文の同梱は公開準備時に行う。
prod.keys・Nintendoのファームウェア・ゲームダンプ・ワールド/パックは
いかなる形でも同梱・再配布しない。

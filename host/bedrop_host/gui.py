"""Windows GUI for the bedROP LDN host (prototype).

tkinter (Python standard library) so no extra dependency beyond the
pyserial / ldn packages the CLI already needs. The hosting flow itself
is the existing cli.run_host, executed on a worker thread; the stop
button makes the injected wait() raise KeyboardInterrupt, which
run_host already treats as a clean shutdown (BDS stop included).

The NSA ID is held only in the entry widget / in-memory args for the
run and reflected into the guide's CLI command example at the user's
request. It is never written to a file and never logged. Only the
prod.keys / world folder *paths* (and channel) are persisted, in
settings.json under the per-user app-data folder, so they are restored
on the next launch. prod.keys, the
world/packs and BDS are user-supplied and not bundled.

UI text lives in the STRINGS dict (ja / en) so adding a language is
adding one dict. The startup language follows the OS locale
(Japanese locale -> Japanese, otherwise English), unless a language
was saved in settings; the selector in the header switches every
label immediately.

Launch:
    cd host
    python -m bedrop_host.gui
"""

from __future__ import annotations

import argparse
import json
import locale
import os
import logging
import queue
import re
import threading
import unicodedata
import webbrowser
from pathlib import Path

from .advertise import parse_nsa_id
from .cli import CliError, HostDeps, run_host
from .constants import DEFAULT_BDS_VERSION, DEFAULT_PORT
from .flash import flash_firmware
from .persist import (
    OFFLINE_PASSWORD, OFFLINE_SSID, OfflinePersistSession,
    PersistError, run_persist, validate_persist_inputs,
)
from .resources import app_data_dir, is_frozen

CHANNELS = (1, 6, 11)
DEFAULT_LANG = "ja"
LANGUAGES = ("ja", "en")
LANGUAGE_LABELS = {"ja": "日本語", "en": "English"}

def detect_startup_language(locale_name: str | None = None) -> str:
    """Startup UI language from the OS locale.

    Japanese locale -> "ja", anything else -> "en".  On Windows the
    user UI language (GetUserDefaultUILanguage) is consulted first,
    since locale.getlocale() often returns (None, None) there until
    setlocale() is called.  ``locale_name`` overrides detection
    (tests).
    """
    if locale_name is None:
        if os.name == "nt":
            try:
                import ctypes
                lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
                # Primary language id 0x11 is Japanese (any sublang).
                return "ja" if (lcid & 0x3FF) == 0x11 else "en"
            except Exception:
                pass
        for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
            value = os.environ.get(var)
            if value:
                locale_name = value
                break
        if locale_name is None:
            try:
                locale_name = locale.getlocale()[0]
            except Exception:
                locale_name = None
    name = (locale_name or "").strip().lower().replace("-", "_")
    if name.startswith("ja") or "japanese" in name:
        return "ja"
    return "en"

STRINGS: dict[str, dict[str, str]] = {
    "ja": {
        "title": "bedROP LDN ホスト（Windows + ESP32-S3）試作",
        "subtitle": "Windows + ESP32-S3 で Minecraft ワールドをホストします",
        "language": "言語",
        "prerequisites_title": "前提条件（必ず確認）",
        "prerequisites": (
            "・Switch 2 の Minecraft は v26.62 ちょうど（上でも下でも不可）\n"
            "・Switch 2 の FW は 23.0.1 以下\n"
            "・本体にキャッシュ済みのフレンドが最低1人必要"
            "（いないとワールドが表示されません）\n"
            "・オンライン更新は禁止（最新版へ行き過ぎて戻せません）\n"
            "・preリリースでは表示言語を英語にできる多言語版のみ対応で、"
            "日本国内版は未対応です。正式リリースでは対応手順を記載予定です（表示言語を英語にできず、"
            "Payload runnerパックが読み込めません）\n"
            "・prod.keys / ワールド / パックは自分で用意（同梱しません）"
        ),
        "settings_title": "設定",
        "port": "ESP32ポート",
        "port_hint": "ネイティブUSB側のソケットに接続（UART側ではありません）",
        "refresh_ports": "再検出",
        "port_autodetected": "ESP32ポートを自動検出しました: {port}",
        "port_candidates": (
            "ESP32らしいポートが複数あります: {ports}。"
            "手動で選択してください。"
        ),
        "port_not_detected": (
            "ESP32らしいポートが見つかりませんでした。"
            "接続を確認して再検出するか、手動で選択してください。"
        ),
        "prod_keys": "prod.keys",
        "world_dir": "ワールドフォルダ",
        "paths_saved_hint": "prod.keysとワールドフォルダの場所は保存され、次回起動時に自動で読み込まれます",
        "browse": "選択",
        "nsa_id": "フレンドNSA ID",
        "nsa_id_hint": "16桁hex・保存しません",
        "channel": "チャンネル",
        "flash_firmware": "ファームを書き込む",
        "flash_hint": (
            "失敗する場合はBOOTボタンを押しながら再試行"
        ),
        "flash_confirm_title": "ファームウェア書き込み",
        "flash_confirm_body": (
            "選択中のポートへファームウェア（0.2.0-bedrop）を"
            "書き込みます。ボードはネイティブUSB側のソケットに"
            "接続してください（UART側ではありません）。書き込み中はケーブルを抜かないで"
            "ください。失敗する場合はBOOTボタンを押しながら"
            "接続して再試行してください。\n\n実行しますか？"
        ),
        "state_flashing": "書き込み中",
        "persist_title": "常駐化（bedropFS-kaihen）",
        "persist_hint": (
            "パック導入後、Playで「Awaiting payload」表示にしてから"
            "実行します。bedropFS-kaihenは同梱しません。自分で"
            "取得したフォルダを指定してください。一度入れると"
            "次回からはPlayだけでkaiHENまで進みます"
            "（電源を切るとkaiHENは消えます）。"
        ),
        "persist_method": "送信方法",
        "persist_method_offline": "ESP32オフライン（推奨）",
        "persist_method_lan": "通常LAN",
        "offline_ap_start": "オフラインAP開始",
        "offline_ap_stop": "オフラインAP停止",
        "offline_hint": (
            "ESP32が隔離AP（SSID「bedrop-offline」、パスワード"
            "「bedrop1234」）を立て、本体はインターネットに"
            "繋がりません。AP開始→本体をそのSSIDに接続→"
            "MinecraftでPlay→IP自動入力→インストールの順です。"
            "新しいファームウェア（0.2.0-bedrop）の書き込みが"
            "必要です。LDNホスティングとは排他です。"
        ),
        "console_ip": "コンソールIP",
        "console_ip_hint": "Awaiting payload表示のIP",
        "persist_dir": "bedropFS-kaihenフォルダ",
        "persist_install": "常駐化をインストール",
        "persist_uninstall": "常駐化を解除",
        "persist_confirm_title": "常駐化インストール（ブリックリスク）",
        "persist_confirm_body": (
            "bedropFS-kaihenの常駐化をインストールします。\n\n"
            "・対象はFW 23.0.1以下＋Minecraft 26.62ちょうどのみです\n"
            "・ブリックの可能性があります。失敗したwaveはヒープの"
            "未知のアドレスに書き込む場合があり、リスクはゼロでは"
            "ありません（作者の警告）。詳細: "
            "https://github.com/kayvzXD/bedropFS-kaihen/blob/main/BRICK_RISKS.md\n"
            "・ワールド等のバックアップを取ってください\n"
            "・「STATE IS UNSAFE」「STATE IS UNKNOWN」が出たら、"
            "通常再起動せず電源ボタン15秒長押しでハードリブート"
            "してください\n"
            "・かずまの本体では完走テストができていません"
            "（23.0.1以下機にフレンドキャッシュがなく、"
            "フレンドキャッシュのある機は23.6.0で対象外）\n\n"
            "理解した上で実行しますか？"
        ),
        "persist_uninstall_confirm_title": "常駐化を解除",
        "persist_uninstall_confirm_body": (
            "常駐化を解除して元のPayload runnerに戻します。"
            "Minecraftが「Awaiting payload」表示であることを"
            "確認してください。解除後はMinecraftを通常終了して"
            "開き直してください。\n\n実行しますか？"
        ),
        "state_persisting": "常駐化中",
        "dialog_persist_dir": "bedropFS-kaihenフォルダを選択",
        "start": "ホスティング開始",
        "stop": "停止",
        "state_label": "状態",
        "state_stopped": "停止",
        "state_preparing": "準備中",
        "state_hosting": "ホスティング中",
        "state_stopping": "停止中",
        "state_error": "エラー",
        "progress_idle": "進捗: 待機中",
        "progress_flashing": "進捗: ファーム書き込み中",
        "progress_hosting": "進捗: ホスティング準備中",
        "progress_persist": "進捗: 常駐化送信中",
        "progress_offline": "進捗: オフラインAP操作中",
        "progress_done": "進捗: 完了",
        "progress_error": "進捗: エラー",
        "progress_done_flashing": "進捗: ファーム書き込み完了 ✓",
        "progress_error_flashing": "進捗: ファーム書き込み失敗 ✗",
        "flash_done_title": "書き込み完了",
        "flash_done_body": "ファームウェアの書き込みが完了しました。",
        "flash_failed_title": "書き込み失敗",
        "flash_failed_body": (
            "ファームウェアの書き込みに失敗しました。"
            "ログのエラーを確認してください。"),
        "stats_none": "LDN stats: （まだありません）",
        "log_title": "ログ",
        "credits": (
            "クレジット: Gezine / falsidge / safenut / Belopode / "
            "kinnay・Yannik / kayvzXD（詳細は手順ガイド）"
        ),
        "status_notice": "試作です。参加〜パック配信は実機確認済みです（FW 23.6.0）。対象機（23.0.1以下）での完走は未確認です。",
        "tab_host": "ホスティング",
        "tab_guide": "手順ガイド",
        "guide_intro_title": "このツールについて",
        "guide_intro_body": (
            "BelopodeさんのbedROPldn（Linux版）のLDNホスト方式を、"
            "Windows＋ESP32-S3で動くようにした試作です。ESP32-S3が"
            "注入対応Wi-Fiアダプタの代わりをします。参加〜パック配信は"
            "実機確認済みです（FW 23.6.0、Minecraft 26.62で参加→"
            "パック7.4MBダウンロード→インストール完了）。ただし対象機"
            "（FW 23.0.1以下）での完走は未確認なので、完成済みツール"
            "として扱わないでください。"
        ),
        "guide_prepare_title": "1. 準備するもの",
        "guide_prepare_body": (
            "・Windows PC（exe版はPython不要）\n"
            "・ESP32-S3ボード（ネイティブUSB側のソケットに接続。UART側ではありません）\n"
            "・Switch 2：FW 23.0.1以下、Minecraft（Switch 1版）"
            "v26.62ちょうど\n"
            "・本体にキャッシュ済みのフレンド最低1人\n"
            "・自分のSwitch 1から用意したprod.keys\n"
            "・bedROPldnのsaveフォルダ（ワールド＋パック）\n"
            "・キャッシュ済みフレンドのNSA ID（16桁hex）\n"
            "・preリリースでは表示言語を英語にできる多言語版のみ対応で、"
            "日本国内版は未対応です。正式リリースでは対応手順を記載予定です（表示言語を英語にできず、"
            "日本語表示ではインストール後に"
            "「リソースパックの読み込みに失敗しました」となり、"
            "Payload runnerパックが読み込めません）\n"
            "Minecraftが26.62より下なら、別本体とのローカルバージョン"
            "合わせで26.62ちょうどに上げます。相手が26.62より新しいと"
            "行き過ぎて戻せません。オンライン更新は絶対にしないでください。"
        ),
        "guide_firmware_title": "2. ESP32ファームウェアを書き込む",
        "guide_firmware_body": (
            "ESP32-S3をネイティブUSB側のソケットに接続し"
            "（UART側ではありません）、ホスティングタブで"
            "「ファームを書き込む」を押すだけです。ポートは"
            "自動検出され、同梱バイナリ（0.2.0-bedrop）が"
            "書き込まれます。失敗する場合は"
            "BOOTボタンを押しながら接続して再試行してください。\n"
            "exe版では、同じフォルダの"
            "bedrop-esptool-helper.exeが必要です（消すと書き込み"
            "できません。直接使うものではなく、GUIが自動で"
            "起動します）。\n"
        ),
        "guide_prod_keys_title": "3. prod.keysを用意する",
        "guide_prod_keys_body": (
            "prod.keysは自分のSwitch 1から自分で用意してください。"
            "この配布物には含めません。GUIではファイルの場所を指定"
            "するだけで、中身を画面・ログ・ファイルへ出しません。"
            "prod.keysの中身を他人やチャットへ貼らないでください。"
        ),
        "guide_world_title": "4. ワールド（saveフォルダ）を入手する",
        "guide_world_body": (
            "BelopodeさんのbedROPldnから取得し、その中のsaveフォルダを"
            "GUIの「ワールドフォルダ」に指定します。BedROPのSwitch"
            "セーブ用リリースフォルダをそのまま指定しないでください。"
            "ワールド／パックはこの配布物に同梱しません。\n"
            "入手先: https://github.com/Belopode/bedROPldn"
        ),
        "guide_nsa_title": "5. フレンドのNSA IDを取得する",
        "guide_nsa_body": (
            "NSA IDはnxapiで取得します。Node.js（npm）が入った"
            "PCで、下のコマンドをPowerShellに1行ずつ貼って"
            "実行してください。\n"
            "1. 1行目でnxapiをインストールします。\n"
            "2. 2行目で認証します。本体でMinecraftを使うユーザーと"
            "同じNintendo Accountでログインし、画面の案内に従って"
            "ください。認証用リンクが表示されたら、そのリンクを"
            "ブラウザで開いてログインし、案内通りに戻ります。"
            "認証リンクやトークンは他人やチャットへ貼らないで"
            "ください。\n"
            "3. 3行目でフレンド一覧が表で表示されます。本体に"
            "キャッシュ済みのフレンドを1人選び、その行の"
            "「NSA ID」列にある16桁hexを控えて、ホスティング"
            "タブの「フレンドNSA ID」へ入力してください。"
            "自分のNSA IDではなく、フレンドのものです。\n"
            "NSA IDを他人やチャットへ貼らないでください。"
            "入力したNSA IDは下のCLIコマンド例に反映されるので、"
            "画面共有・スクリーンショットに注意してください。"
            "このアプリはNSA IDを保存せず、ログにも出しません。"
        ),
        "guide_hosting_title": "6. ホスティングからパック確認まで",
        "guide_hosting_body": (
            "1. 先にMinecraftのワールドをバックアップします。"
            "表示言語を英語にしておきます（日本語表示では"
            "Payload runnerパックが読み込めません。"
            "クラッシュ警告もあります）。\n"
            "2. GUIでポート（自動検出。違う場合は再検出／手動選択）、"
            "prod.keys、saveフォルダ、NSA ID、"
            "チャンネルを設定し、「ホスティング開始」を押します。\n"
            "3. Switch 2のMinecraftでYボタンからLocal Wirelessを"
            "選び、Play→フレンド欄を開きます。\n"
            "4. BedrockLDNのワールドが表示されたら参加します。"
            "リソースパックのダウンロードを求められたら受け入れます。\n"
            "5. ワールドに入ったら、＋ボタン→セーブして終了で抜け、"
            "インストールが終わるまで待ちます。\n"
            "6. 設定→グローバルリソースパックで、ペイロードパックが"
            "入っているか確認します。消すとき、設定に入ると"
            "エラーで落ちる場合があります。その場合は本体の"
            "設定→データ管理→セーブデータの管理からMinecraftの"
            "セーブデータを削除してください（ワールドも消える"
            "ので注意）。\n"
            "7. 終わったらGUIの「停止」を押します。\n"
            "※参加〜パック配信は実機確認済みです（FW 23.6.0）。"
            "うまくいかない場合は"
            "下のトラブルシュートとログのLDN statsを確認してください。"
        ),
        "guide_cli_title": "7. CLI版でホスティングする（コピペ用）",
        "guide_cli_body": (
            "GUIを使わずPowerShellから実行する場合のコマンドです。"
            "ホスティングタブで選択したポート、prod.keysパス、"
            "ワールドフォルダパス、チャンネル、NSA IDが自動で"
            "反映されます。NSA IDはコマンド例に反映されます。"
            "画面共有・スクリーンショット・コピーの取り扱いに"
            "注意してください。NSA IDはファイル保存されず、ログにも"
            "出ません。未入力の項目はプレースホルダのまま表示"
            "されます。"
        ),
        "guide_persist_title": "8. 常駐化（bedropFS-kaihen）",
        "guide_persist_body": (
            "パック導入の先、FS権限昇格→kaiHEN起動と常駐化は"
            "kayvzXDさんのbedropFS-kaihenが担います。このツールは"
            "同梱せず、ユーザーが自分で取得したフォルダの"
            "dist/persist成果物をrunnerへ送るだけです。\n"
            "取得先: https://github.com/kayvzXD/bedropFS-kaihen\n"
            "1. ホスティングを停止します。送信方法は2つあります。"
            "推奨はESP32オフラインです: 新しいファームウェア"
            "（0.2.0-bedrop）を書き込んだESP32で「オフラインAP"
            "開始」を押し、本体のWi-Fi設定でSSID「bedrop-offline」"
            "（パスワード「bedrop1234」）に接続します。このAPは"
            "インターネットに繋がらないので、本体はネットに"
            "触れません（LDNホスティングとは排他です）。通常LAN"
            "の場合はSwitch 2とPCを同じLANにつなぎます"
            "（常駐化送信はLDNではなくポート9026へのTCPです）。\n"
            "2. Minecraftを開いてPlayを押し、「Awaiting payload "
            "at <IP>:9026」表示にします。SDカードにはkaiHENの"
            "ファイルが入っている必要があります（詳細は"
            "bedropFS-kaihenのREADME）。\n"
            "3. ホスティングタブの常駐化セクションで送信方法を"
            "選び、表示されたコンソールIP（オフライン時はDHCP"
            "割当IPが自動入力されます）と、取得した"
            "bedropFS-kaihenフォルダを指定し、「常駐化を"
            "インストール」を押します。ブリックリスク確認"
            "ダイアログは毎回出ます。終わったら「オフラインAP"
            "停止」を押してください。\n"
            "4. ログに「persist install: OK」が出たら、Minecraftを"
            "通常終了して開き直し、Playを押します。次回からは"
            "PCもESP32も不要で、PlayだけでkaiHENまで進みます"
            "（電源を切るとkaiHENは消えるので、起動のたびにPlayが"
            "必要です）。「=== HEN IS RUNNING ===」の後はMinecraftを"
            "通常終了し、Rを押しながらゲームを2回開きます。\n"
            "解除は「常駐化を解除」ボタンです（runnerが"
            "「Awaiting payload」表示のとき）。解除後はMinecraftを"
            "通常終了して開き直すと元のrunnerに戻ります。\n"
            "警告: ブリックの可能性があります。失敗したwaveは"
            "ヒープの未知のアドレスに書き込む場合があり、リスクは"
            "ゼロではありません。必ず読んでください: "
            "https://github.com/kayvzXD/bedropFS-kaihen/blob/main/BRICK_RISKS.md\n"
            "「STATE IS UNSAFE」「STATE IS UNKNOWN」が出たら通常"
            "再起動せず、電源ボタン15秒長押しでハードリブートして"
            "ください。\n"
            "未検証: かずまの本体では完走テストができていません。"
            "FW 23.0.1以下の3台はフレンドキャッシュがなく、"
            "フレンドキャッシュのある2台はFW 23.6.0で対象外です。"
            "参加→パック→runner→常駐化→kaiHENの完走は、"
            "23.0.1以下＋キャッシュ済みフレンド持ちのユーザーの"
            "確認待ちです。ESP32オフライン送信も実機未確認です。"
        ),
        "guide_trouble_title": "9. トラブルシュート",
        "guide_trouble_body": (
            "・ワールドが見えない：本体にキャッシュ済みフレンドが"
            "いない可能性が高いです。広告内のNSA IDを本体のフレンド"
            "キャッシュと照合して表示判定するため、未連携・常時"
            "オフライン本体では表示されません。対象本体をオンラインに"
            "出して同期しないでください（FW更新の危険があります）。\n"
            "・バージョン不一致：Minecraftは26.62ちょうど、FWは"
            "23.0.1以下か確認します。オンライン更新は禁止です。\n"
            "・ESP32ポートが見つからない：ネイティブUSB側の"
            "ソケット（UART側ではない）、別ケーブル、再検出を"
            "試し、BOOTボタンを押しながら接続・"
            "書き込みを試してください。\n"
            "・nxapiのアカウント不一致：本体でMinecraftを使うユーザーと"
            "同じNintendo Accountで認証し、そのアカウントのフレンドの"
            "NSA IDを使います。\n"
            "・「リソースパックの読み込みに失敗しました」："
            "日本語表示だとPayload runnerパックが読み込めません。"
            "表示言語を英語にしてから参加し直してください。"
            "パックを消すとき、設定に入るとエラーで落ちる場合が"
            "あります。その場合は本体の設定→データ管理→"
            "セーブデータの管理からMinecraftのセーブデータを"
            "削除してください（ワールドも消えるので注意）。\n"
            "・参加できない／パックが来ない：参加〜パック配信は"
            "実機確認済み（FW 23.6.0）ですが、対象機（23.0.1以下）"
            "での完走は未確認です。"
            "LDN statsのadv_tx、sta_connected、auth_req等と、"
            "止まった段階を記録してください。NSA IDや鍵素材は"
            "共有しないでください。"
        ),
        "guide_credits_title": "クレジットと状態",
        "guide_credits_body": (
            "Gezine（元のexploit）/ falsidge（BedROP）/ safenut（UI）/ "
            "Belopode（bedROPldn LDNホスト方式）/ kinnay・Yannik"
            "（ldnパッケージ）/ kayvzXD（bedropFS-kaihen：FS＋"
            "kaiHEN移植・常駐化。上流クレジットは同リポジトリの"
            "README参照 https://github.com/kayvzXD/bedropFS-kaihen）\n"
            "試作です。参加〜パック配信は実機確認済みです（FW 23.6.0）。"
            "対象機（23.0.1以下）での完走は未確認です。"
        ),
        "guide_copy": "コピー",
        "dialog_prod_keys": "prod.keysを選択",
        "dialog_world_dir": "bedROPldnのsaveフォルダを選択",
        "dialog_error_title": "入力エラー",
        "err_port": "ESP32のシリアルポートを選択してください（例: COM5）。",
        "err_prod_keys_missing": "prod.keysファイルを選択してください。",
        "err_prod_keys_not_found": "prod.keysが見つかりません: {path}",
        "err_world_missing": "ワールドフォルダ（bedROPldnのsave）を選択してください。",
        "err_world_not_found": "ワールドフォルダが見つかりません: {path}",
        "err_nsa_id": "NSA IDは16桁の16進数で入力してください。",
        "err_channel": "チャンネルは1 / 6 / 11から選択してください。",
    },
    "en": {
        "title": "bedROP LDN Host (Windows + ESP32-S3) — prototype",
        "subtitle": "Host a Minecraft world from Windows + ESP32-S3",
        "language": "Language",
        "prerequisites_title": "Prerequisites (please check)",
        "prerequisites": (
            "• Minecraft on Switch 2 must be exactly v26.62 "
            "(neither higher nor lower)\n"
            "• Switch 2 firmware must be 23.0.1 or lower\n"
            "• At least 1 cached friend on the console is required "
            "(without one, the world will not appear)\n"
            "• Never update online (it overshoots and cannot be undone)\n"
            "• In this pre-release, only the multi-language model, which can switch "
            "the display language to English, is supported. "
            "The Japanese domestic model is not supported in this pre-release; instructions for it are planned for the stable release "
            "(its display language cannot be switched to "
            "English, so the Payload runner pack cannot load)\n"
            "• Supply your own prod.keys / world / packs "
            "(not bundled)"
        ),
        "settings_title": "Settings",
        "port": "ESP32 port",
        "port_hint": "Connect to the native USB socket (not the UART socket)",
        "refresh_ports": "Refresh",
        "port_autodetected": "Auto-detected ESP32 port: {port}",
        "port_candidates": (
            "Multiple ESP32-like ports found: {ports}. "
            "Please select one manually."
        ),
        "port_not_detected": (
            "No ESP32-like port found. Check the connection and "
            "refresh, or select a port manually."
        ),
        "prod_keys": "prod.keys",
        "world_dir": "World folder",
        "paths_saved_hint": "The prod.keys and world folder locations are saved and restored on next launch",
        "browse": "Browse",
        "nsa_id": "Friend NSA ID",
        "nsa_id_hint": "16 hex digits, never saved",
        "channel": "Channel",
        "flash_firmware": "Flash firmware",
        "flash_hint": (
            "If it fails, retry while holding BOOT"
        ),
        "flash_confirm_title": "Flash firmware",
        "flash_confirm_body": (
            "Flash the firmware (0.2.0-bedrop) to the selected "
            "port. Connect the board to the native USB socket "
            "(not the UART socket) and do not unplug it while "
            "flashing. If it "
            "fails, connect while holding BOOT and try again."
            "\n\nProceed?"
        ),
        "state_flashing": "Flashing",
        "persist_title": "Persistence (bedropFS-kaihen)",
        "persist_hint": (
            "Run this after pack installation, with Minecraft "
            "showing \"Awaiting payload\" after pressing Play. "
            "bedropFS-kaihen is not bundled; point this at the "
            "folder you obtained yourself. Once installed, later "
            "boots only need Play to reach kaiHEN (kaiHEN ends "
            "when the console powers off)."
        ),
        "persist_method": "Send method",
        "persist_method_offline": "ESP32 offline (recommended)",
        "persist_method_lan": "Normal LAN",
        "offline_ap_start": "Start offline AP",
        "offline_ap_stop": "Stop offline AP",
        "offline_hint": (
            "The ESP32 raises an isolated AP (SSID "
            "\"bedrop-offline\", password \"bedrop1234\"); "
            "the console never reaches the internet. Order: "
            "start the AP, join the console to that SSID, press "
            "Play in Minecraft, the IP fills in automatically, "
            "then install. Requires the new firmware "
            "(0.2.0-bedrop). Exclusive with LDN hosting."
        ),
        "console_ip": "Console IP",
        "console_ip_hint": "IP in the Awaiting payload line",
        "persist_dir": "bedropFS-kaihen folder",
        "persist_install": "Install persistence",
        "persist_uninstall": "Remove persistence",
        "persist_confirm_title": "Install persistence (brick risk)",
        "persist_confirm_body": (
            "Install bedropFS-kaihen persistence.\n\n"
            "- Target: firmware 23.0.1 or lower and Minecraft "
            "exactly 26.62 only\n"
            "- Bricking is possible. A failed wave may write to "
            "an unknown heap address and the risk is not zero "
            "(author's warning). Details: "
            "https://github.com/kayvzXD/bedropFS-kaihen/blob/main/BRICK_RISKS.md\n"
            "- Back up your worlds first\n"
            "- If \"STATE IS UNSAFE\" or \"STATE IS UNKNOWN\" "
            "appears, do not reboot normally; hard reboot by "
            "holding the power button for 15 seconds\n"
            "- A full run has not been tested on the author's "
            "consoles (the 23.0.1-or-lower units have no cached "
            "friend, and the units with a cached friend are on "
            "23.6.0, out of scope)\n\n"
            "Proceed with this understood?"
        ),
        "persist_uninstall_confirm_title": "Remove persistence",
        "persist_uninstall_confirm_body": (
            "Remove persistence and restore the original "
            "Payload runner. Make sure Minecraft shows "
            "\"Awaiting payload\". Afterwards, close Minecraft "
            "normally and reopen it.\n\nProceed?"
        ),
        "state_persisting": "Installing persistence",
        "dialog_persist_dir": "Select the bedropFS-kaihen folder",
        "start": "Start hosting",
        "stop": "Stop",
        "state_label": "Status",
        "state_stopped": "Stopped",
        "state_preparing": "Preparing",
        "state_hosting": "Hosting",
        "state_stopping": "Stopping",
        "state_error": "Error",
        "progress_idle": "Progress: idle",
        "progress_flashing": "Progress: flashing firmware",
        "progress_hosting": "Progress: preparing hosting",
        "progress_persist": "Progress: sending persistence",
        "progress_offline": "Progress: offline AP",
        "progress_done": "Progress: done",
        "progress_error": "Progress: error",
        "progress_done_flashing": "Progress: firmware flashing complete ✓",
        "progress_error_flashing": "Progress: firmware flashing failed ✗",
        "flash_done_title": "Flashing complete",
        "flash_done_body": "Firmware flashing completed successfully.",
        "flash_failed_title": "Flashing failed",
        "flash_failed_body": (
            "Firmware flashing failed. "
            "Please check the error in the log."),
        "stats_none": "LDN stats: (none yet)",
        "log_title": "Log",
        "credits": (
            "Credits: Gezine / falsidge / safenut / Belopode / "
            "kinnay & Yannik / kayvzXD (details in the Guide tab)"
        ),
        "status_notice": (
            "Prototype: joining through pack delivery is verified "
            "on real hardware (FW 23.6.0); a full run on a target "
            "console (23.0.1 or lower) is not yet confirmed."
        ),
        "tab_host": "Hosting",
        "tab_guide": "Guide",
        "guide_intro_title": "About this tool",
        "guide_intro_body": (
            "This is a prototype Windows + ESP32-S3 version of "
            "Belopode's bedROPldn LDN host method (originally for "
            "Linux). The ESP32-S3 replaces the injection-capable "
            "Wi-Fi adapter. Joining through pack delivery is verified "
            "on real hardware (FW 23.6.0, Minecraft 26.62: join, "
            "7.4 MB pack download, installation complete), but a "
            "full run on a target console (FW 23.0.1 or lower) is "
            "not yet confirmed, so do not treat this as a finished "
            "tool."
        ),
        "guide_prepare_title": "1. What you need",
        "guide_prepare_body": (
            "• A Windows PC (the exe form needs no Python)\n"
            "• An ESP32-S3 board (connect to the native USB socket, "
            "not the UART socket)\n"
            "• A Switch 2 on firmware 23.0.1 or lower, with "
            "Minecraft (Switch 1 edition) at exactly v26.62\n"
            "• At least 1 cached friend on the console\n"
            "• prod.keys from your own Switch 1\n"
            "• The bedROPldn save folder (world + packs)\n"
            "• The cached friend's NSA ID (16 hex digits)\n"
            "• In this pre-release, only the multi-language model, which can switch "
            "the display language to English, is supported. "
            "The Japanese domestic model is not supported in this pre-release; instructions for it are planned for the stable release "
            "(its display language cannot be switched to "
            "English, and with Japanese display language "
            "installation ends with \"Failed to load resource "
            "pack\" and the Payload runner pack cannot load)\n"
            "If Minecraft is below 26.62, raise it to exactly 26.62 "
            "with local version matching from another console. If "
            "the other console is newer than 26.62, it will overshoot "
            "and cannot be undone. Never update online."
        ),
        "guide_firmware_title": "2. Flash the ESP32 firmware",
        "guide_firmware_body": (
            "Connect the ESP32-S3 to the native USB socket "
            "(not the UART socket) and press \"Flash firmware\" "
            "on the Hosting tab. The port is auto-detected and "
            "the bundled binary (0.2.0-bedrop) is written. "
            "If flashing fails, connect "
            "while holding BOOT and retry.\n"
            "In the exe form, bedrop-esptool-helper.exe in the "
            "same folder is required (deleting it breaks "
            "flashing; you never run it yourself, the GUI "
            "launches it automatically).\n"
        ),
        "guide_prod_keys_title": "3. Prepare prod.keys",
        "guide_prod_keys_body": (
            "Prepare prod.keys yourself from your own Switch 1. It "
            "is not included in this distribution. The GUI only "
            "takes the file path and never shows its contents on "
            "screen, in logs, or in files. Do not paste prod.keys "
            "contents to anyone or into chat."
        ),
        "guide_world_title": "4. Get the world (save folder)",
        "guide_world_body": (
            "Get bedROPldn by Belopode and select its save folder as "
            "the GUI's World folder. Do not select the BedROP Switch "
            "save release folder directly. The world/packs are not "
            "bundled with this distribution.\n"
            "Source: https://github.com/Belopode/bedROPldn"
        ),
        "guide_nsa_title": "5. Get a friend's NSA ID",
        "guide_nsa_body": (
            "Get the NSA ID with nxapi. On a PC with Node.js "
            "(npm) installed, paste the commands below into "
            "PowerShell one line at a time.\n"
            "1. The first line installs nxapi.\n"
            "2. The second line authenticates. Log in with the "
            "same Nintendo Account as the user who plays "
            "Minecraft on the console and follow the on-screen "
            "instructions. If an authentication link is shown, "
            "open it in your browser, log in, and return as "
            "instructed. Do not paste auth links or tokens to "
            "anyone or into chat.\n"
            "3. The third line shows your friend list as a "
            "table. Pick a friend who is cached on the console "
            "and copy the 16 hex digits in that row's "
            "\"NSA ID\" column into the Friend NSA ID field "
            "on the Hosting tab. Use a friend's NSA ID, not "
            "your own.\n"
            "Do not paste the NSA ID to anyone or into chat. "
            "The entered NSA ID is reflected into the CLI "
            "command example below, so take care with screen "
            "sharing and screenshots. This app never saves "
            "the NSA ID or writes it to the log."
        ),
        "guide_hosting_title": "6. Host, join, and check the pack",
        "guide_hosting_body": (
            "1. Back up your Minecraft worlds first. Set the "
            "display language to English (the Payload runner pack "
            "cannot load with Japanese display language, and "
            "crashes have been warned about).\n"
            "2. In the GUI, check the port (auto-detected; "
            "refresh or pick manually if wrong), prod.keys, "
            "save folder, "
            "NSA ID, and channel, then press Start hosting.\n"
            "3. In Minecraft on Switch 2, press Y, choose Local "
            "Wireless, then open Play and the Friends tab.\n"
            "4. Join the BedrockLDN world when it appears. Accept "
            "the resource-pack download if prompted.\n"
            "5. After entering the world, press + and choose Save "
            "& Quit, then wait for installation to finish.\n"
            "6. Check Settings -> Global Resource Packs for the "
            "payload pack. To delete it: opening Settings may "
            "crash with an error. In that case, delete the "
            "Minecraft save data from the console's Settings -> "
            "Data Management -> Manage Save Data (note: your "
            "worlds will also be deleted).\n"
            "7. Press Stop in the GUI when finished.\n"
            "Note: joining through pack delivery is verified on "
            "real hardware (FW 23.6.0). If it fails, check the "
            "troubleshooting "
            "section and the LDN stats in the log."
        ),
        "guide_cli_title": "7. Host from the CLI (copy & paste)",
        "guide_cli_body": (
            "Use this command to run from PowerShell instead of the "
            "GUI. The port, prod.keys path, world folder path, and "
            "channel, and NSA ID entered on the Hosting tab are "
            "reflected automatically. The NSA ID is reflected into "
            "the command example, so take care with screen sharing, "
            "screenshots, and clipboard contents. The NSA ID is "
            "never saved to a file or written to the log. Fields "
            "you have not filled in yet stay as placeholders."
        ),
        "guide_persist_title": "8. Persistence (bedropFS-kaihen)",
        "guide_persist_body": (
            "Beyond pack delivery, FS privilege escalation, "
            "kaiHEN startup, and persistence are provided by "
            "kayvzXD's bedropFS-kaihen. This tool does not bundle "
            "it; it only sends the dist/persist artifacts from "
            "the folder you obtained yourself to the runner.\n"
            "Get it from: https://github.com/kayvzXD/bedropFS-kaihen\n"
            "1. Stop hosting. Two send methods: ESP32 offline "
            "(recommended) -- with the new firmware "
            "(0.2.0-bedrop) flashed, press \"Start offline AP\" "
            "and join the console to Wi-Fi SSID "
            "\"bedrop-offline\" (password \"bedrop1234\"). "
            "That AP has no internet connection, so the console "
            "never touches the internet (exclusive with LDN "
            "hosting). Or normal LAN: put the Switch 2 and PC on "
            "the same LAN (the persistence send is TCP to port "
            "9026, not LDN).\n"
            "2. Open Minecraft, press Play, and wait for the "
            "\"Awaiting payload at <IP>:9026\" line. The SD card "
            "must already contain the kaiHEN files (see the "
            "bedropFS-kaihen README).\n"
            "3. In the Hosting tab's persistence section, pick "
            "the send method, enter the console IP shown (the "
            "DHCP-assigned IP fills in automatically offline) "
            "and the bedropFS-kaihen folder you obtained, then "
            "press Install persistence. The brick-risk "
            "confirmation dialog appears every time. Press "
            "\"Stop offline AP\" when finished.\n"
            "4. When the log shows \"persist install: OK\", close "
            "Minecraft normally, reopen it, and press Play. From "
            "then on, no PC or ESP32 is needed: Play alone "
            "reaches kaiHEN (kaiHEN ends at power-off, so Play "
            "is needed after every boot). After \"=== HEN IS "
            "RUNNING ===\", close Minecraft normally and hold R "
            "while opening a game twice.\n"
            "To remove it, use the Remove persistence button "
            "while the runner shows \"Awaiting payload\"; then "
            "close and reopen Minecraft to return to the "
            "original runner.\n"
            "Warning: bricking is possible. A failed wave may "
            "write to an unknown heap address and the risk is "
            "not zero. Read this first: "
            "https://github.com/kayvzXD/bedropFS-kaihen/blob/main/BRICK_RISKS.md\n"
            "If \"STATE IS UNSAFE\" or \"STATE IS UNKNOWN\" "
            "appears, do not reboot normally; hard reboot by "
            "holding the power button for 15 seconds.\n"
            "Not yet verified: a full run has not been tested "
            "on the author's consoles. The three units on "
            "firmware 23.0.1 or lower have no cached friend, and "
            "the two units with a cached friend are on 23.6.0, "
            "out of scope. A full join -> pack -> runner -> "
            "persistence -> kaiHEN run awaits confirmation by a "
            "user with 23.0.1 or lower and a cached friend. The "
            "ESP32 offline send is also unverified on hardware."
        ),
        "guide_trouble_title": "9. Troubleshooting",
        "guide_trouble_body": (
            "• World does not appear: the console most likely has "
            "no cached friend. The NSA ID in the advertisement is "
            "checked against the console's friend cache, so an "
            "unlinked, always-offline console will not show it. Do "
            "not take the target console online to sync friends "
            "(firmware-update risk).\n"
            "• Version mismatch: check Minecraft is exactly 26.62 "
            "and firmware is 23.0.1 or lower. Never update online.\n"
            "• ESP32 port not found: use the native USB socket "
            "(not the UART socket), try another cable, refresh "
            "the port list, and try "
            "connecting/flashing while holding BOOT.\n"
            "• nxapi account mismatch: authenticate with the same "
            "Nintendo Account as the Minecraft user on the console "
            "and use that account's friend's NSA ID.\n"
            "• \"Failed to load resource pack\": the Payload "
            "runner pack cannot load with Japanese display "
            "language. Switch the display language to English, "
            "then join again. To delete the pack: opening "
            "Settings may crash with an error. In that case, "
            "delete the Minecraft save data from the console's "
            "Settings -> Data Management -> Manage Save Data "
            "(note: your worlds will also be deleted).\n"
            "• Cannot join / pack does not arrive: joining "
            "through pack delivery is verified on real hardware "
            "(FW 23.6.0), but a full run on a target console "
            "(23.0.1 or lower) is not yet confirmed. Record LDN stats "
            "such as adv_tx, sta_connected, and auth_req, plus the "
            "stage where it stopped. Do not share the NSA ID or "
            "key material."
        ),
        "guide_credits_title": "Credits and status",
        "guide_credits_body": (
            "Gezine (original exploit) / falsidge (BedROP) / "
            "safenut (UI) / Belopode (bedROPldn LDN host method) / "
            "kinnay & Yannik (ldn package) / kayvzXD "
            "(bedropFS-kaihen: FS + kaiHEN port and persistence; "
            "see its README for upstream credits: "
            "https://github.com/kayvzXD/bedropFS-kaihen)\n"
            "Prototype: joining through pack delivery is verified "
            "on real hardware (FW 23.6.0); a full run on a target "
            "console (23.0.1 or lower) is not yet confirmed."
        ),
        "guide_copy": "Copy",
        "dialog_prod_keys": "Select prod.keys",
        "dialog_world_dir": "Select the bedROPldn save folder",
        "dialog_error_title": "Input error",
        "err_port": "Select the ESP32 serial port (e.g. COM5).",
        "err_prod_keys_missing": "Select the prod.keys file.",
        "err_prod_keys_not_found": "prod.keys not found: {path}",
        "err_world_missing": "Select the world folder (bedROPldn save).",
        "err_world_not_found": "World folder not found: {path}",
        "err_nsa_id": "Enter the NSA ID as 16 hexadecimal digits.",
        "err_channel": "Select channel 1, 6, or 11.",
    },
}

# Backwards-compatible constants (Japanese defaults).
TITLE = STRINGS["ja"]["title"]
PREREQUISITES_TEXT = (
    STRINGS["ja"]["prerequisites_title"] + ":\n"
    + STRINGS["ja"]["prerequisites"]
)
CREDITS_TEXT = STRINGS["ja"]["credits"]

# Copyable command examples shown in the guide. Language-independent.
# The selected port / prod.keys path / world folder / channel are
# reflected so the commands can be pasted into PowerShell as-is.
# The NSA ID entered on the Hosting tab is reflected too, at the
# user's request; it is still never saved to a file or logged.
NSA_ID_PLACEHOLDER = "<NSA_ID>"


def _ps_quote(value: str) -> str:
    """Quote a value for PowerShell (single quotes, '' escapes ')."""
    return "'" + value.replace("'", "''") + "'"


def render_guide_commands(serial_port: str = "", prod_keys: str = "",
                          world_dir: str = "",
                          channel: int = 6,
                          nsa_id: str = "") -> dict[str, str]:
    """Guide commands with the current inputs reflected.

    Empty inputs stay as placeholders (COMx, <PROD_KEYS_PATH>,
    <WORLD_DIR>, <NSA_ID>) so copying never produces a broken
    command line. A non-empty NSA ID is reflected as entered
    (PowerShell-quoted); callers must not log or save it.
    """
    port = serial_port.strip() or "COMx"
    keys = prod_keys.strip() or "<PROD_KEYS_PATH>"
    world = world_dir.strip() or "<WORLD_DIR>"
    nsa = nsa_id.strip() or NSA_ID_PLACEHOLDER
    if channel not in CHANNELS:
        channel = 6
    return {
        "nxapi": (
            "npm install --global nxapi\n"
            "nxapi nso auth\n"
            "nxapi nso friends"
        ),
        "cli_host": (
            "cd host\n"
            f"python -m bedrop_host --nsa-id "
            f"{_ps_quote(nsa)} "
            f"--prod-keys {_ps_quote(keys)} `\n"
            f"    --world-dir {_ps_quote(world)} "
            f"--serial-port {port} --channel {channel}"
        ),
    }


# Default (placeholder) commands, kept for reuse/tests.
GUIDE_COMMANDS = render_guide_commands()

# (title key, body key, command key or None) in display order.
GUIDE_SECTIONS = (
    ("guide_intro_title", "guide_intro_body", None),
    ("guide_prepare_title", "guide_prepare_body", None),
    ("guide_firmware_title", "guide_firmware_body", None),
    ("guide_prod_keys_title", "guide_prod_keys_body", None),
    ("guide_world_title", "guide_world_body", None),
    ("guide_nsa_title", "guide_nsa_body", "nxapi"),
    ("guide_hosting_title", "guide_hosting_body", None),
    ("guide_cli_title", "guide_cli_body", "cli_host"),
    ("guide_persist_title", "guide_persist_body", None),
    ("guide_trouble_title", "guide_trouble_body", None),
    ("guide_credits_title", "guide_credits_body", None),
)


def guide_text(lang: str, serial_port: str = "", prod_keys: str = "",
               world_dir: str = "", channel: int = 6,
               nsa_id: str = "") -> str:
    """Full guide as plain text (for tests / reuse)."""
    table = strings(lang)
    commands = render_guide_commands(serial_port, prod_keys, world_dir,
                                     channel, nsa_id)
    parts = []
    for title_key, body_key, command_key in GUIDE_SECTIONS:
        parts.append(table[title_key])
        parts.append(table[body_key])
        if command_key is not None:
            parts.append(commands[command_key])
    return "\n\n".join(parts)

# References in the guide that become clickable links. URLs written
# out in the text link to themselves; the terms below link to the
# project page even where only the name is mentioned. Only https
# links are opened, always in the user's default browser.
GUIDE_TERM_LINKS = {
    "bedROPldn": "https://github.com/Belopode/bedROPldn",
    "Belopode": "https://github.com/Belopode/bedROPldn",
    "falsidge": "https://github.com/falsidge/bedROP",
    "kinnay": "https://github.com/kinnay/LDN",
    "nxapi": "https://gitlab.fancy.org.uk/samuel/nxapi",
    "ESP-IDF": "https://github.com/espressif/esp-idf",
    "kayvzXD": "https://github.com/kayvzXD/bedropFS-kaihen",
    "bedropFS-kaihen": "https://github.com/kayvzXD/bedropFS-kaihen",
}

_URL_RE = re.compile(r"https://[^\s）)]+")
_TERM_RE = re.compile(
    "|".join(re.escape(term) for term in
             sorted(GUIDE_TERM_LINKS, key=len, reverse=True)))


def guide_link_segments(text: str) -> list[tuple[str, str | None]]:
    """Split guide text into (segment, url-or-None) pieces.

    Joining the segments reproduces the original text exactly.
    URLs take priority so a term inside a URL is not linked twice.
    """
    segments: list[tuple[str, str | None]] = []
    pos = 0
    while pos < len(text):
        url_match = _URL_RE.search(text, pos)
        term_match = _TERM_RE.search(text, pos)
        candidates = [m for m in (url_match, term_match) if m]
        if not candidates:
            segments.append((text[pos:], None))
            break
        match = min(candidates, key=lambda m: (m.start(),
                                               -(m.end() - m.start())))
        if match.start() > pos:
            segments.append((text[pos:match.start()], None))
        if match is url_match:
            segments.append((match.group(), match.group()))
        else:
            segments.append((match.group(),
                             GUIDE_TERM_LINKS[match.group()]))
        pos = match.end()
    return [(seg, url) for seg, url in segments if seg]


def open_guide_link(url: str) -> bool:
    """Open an https guide link in the default browser."""
    if not url.startswith("https://"):
        return False
    return webbrowser.open(url)


def guide_body_height(text: str, width_chars: int = 92) -> int:
    """Estimate wrapped line count for a guide body Text widget.

    Used before the widget is mapped (the guide tab starts hidden,
    so displaylines would be meaningless then); the GUI refits the
    height from the real layout once the widget is visible.
    Full-width characters count roughly double, ASCII roughly half
    the width of a digit.
    """
    lines = 0
    for paragraph in text.split("\n"):
        units = 0.0
        for char in paragraph:
            if unicodedata.east_asian_width(char) in ("W", "F"):
                units += 1.9
            elif char == " ":
                units += 0.5
            elif ord(char) < 128:
                units += 0.55
            else:
                units += 1.0
        lines += max(1, int(units * 1.1 / width_chars) + 1)
    return max(1, lines)


# HostController reports canonical Japanese state names; the GUI maps
# them to the selected language for display.
STATE_KEYS = {
    "停止": "state_stopped",
    "準備中": "state_preparing",
    "ホスティング中": "state_hosting",
    "停止中": "state_stopping",
    "書き込み中": "state_flashing",
    "常駐化中": "state_persisting",
    "エラー": "state_error",
}


def strings(lang: str) -> dict[str, str]:
    """Return the string table for lang, falling back to Japanese."""
    return STRINGS.get(lang, STRINGS[DEFAULT_LANG])


def state_text(state: str, lang: str) -> str:
    """Localize a canonical HostController state name."""
    key = STATE_KEYS.get(state)
    if key is None:
        return state
    return strings(lang)[key]


def list_serial_ports() -> list[str]:
    """Enumerate serial ports via pyserial if available; [] otherwise."""
    return sorted(info["device"] for info in list_serial_port_infos())


def list_serial_port_infos() -> list[dict]:
    """Serial port details via pyserial; [] if unavailable.

    Each entry: device, description, manufacturer, product,
    vid, pid, hwid (values may be None/empty depending on OS).
    """
    try:
        from serial.tools import list_ports
    except Exception:
        return []
    try:
        ports = list_ports.comports()
    except Exception:
        return []
    infos = []
    for p in ports:
        infos.append({
            "device": p.device,
            "description": getattr(p, "description", "") or "",
            "manufacturer": getattr(p, "manufacturer", "") or "",
            "product": getattr(p, "product", "") or "",
            "vid": getattr(p, "vid", None),
            "pid": getattr(p, "pid", None),
            "hwid": getattr(p, "hwid", "") or "",
        })
    return infos


# USB IDs seen on ESP32-S3 boards: Espressif native USB
# Serial/JTAG (303A:1001), WCH CH343/CH340 (1A86:*), Silicon Labs
# CP210x (10C4:EA60). Native USB scores highest because this tool
# expects the native socket; UART bridges still count as candidates.
_ESP32_VID_SCORES = {0x303A: 100, 0x1A86: 60, 0x10C4: 60}
_ESP32_TEXT_HINTS = (
    "esp32", "espressif", "usb serial/jtag", "usb jtag",
    "ch343", "ch340", "cp210",
)


def esp32_port_score(info: dict) -> int:
    """How ESP32-S3-like a serial port looks (0 = no sign)."""
    score = _ESP32_VID_SCORES.get(info.get("vid"), 0)
    if info.get("vid") == 0x303A and info.get("pid") == 0x1001:
        score += 20  # native USB Serial/JTAG
    text = " ".join(str(info.get(key, "")) for key in
                    ("description", "manufacturer", "product",
                     "hwid")).lower()
    if any(hint in text for hint in _ESP32_TEXT_HINTS):
        score += 40
    return score


def pick_esp32_port(
        infos: list[dict]) -> tuple[str | None, list[str]]:
    """Pick the ESP32-like port.

    Returns (device, candidates): device is set only when one
    candidate clearly wins; with several equal candidates device
    is None and the user selects manually from candidates.
    """
    scored = [(esp32_port_score(info), info["device"])
              for info in infos]
    candidates = [device for score, device in
                  sorted(scored, reverse=True) if score > 0]
    if not candidates:
        return None, []
    top_score = max(score for score, _ in scored)
    winners = [device for score, device in scored
               if score == top_score]
    if len(winners) == 1:
        return winners[0], candidates
    return None, candidates


def validate_inputs(serial_port: str, prod_keys: str, world_dir: str,
                    nsa_id_text: str, channel: int,
                    lang: str = DEFAULT_LANG) -> list[str]:
    """Return user-facing validation errors ([] = OK).

    Error messages never echo the NSA ID value.
    """
    s = strings(lang)
    errors: list[str] = []
    if not serial_port.strip():
        errors.append(s["err_port"])
    if not prod_keys.strip():
        errors.append(s["err_prod_keys_missing"])
    elif not Path(prod_keys).is_file():
        errors.append(s["err_prod_keys_not_found"].format(path=prod_keys))
    if not world_dir.strip():
        errors.append(s["err_world_missing"])
    elif not Path(world_dir).is_dir():
        errors.append(s["err_world_not_found"].format(path=world_dir))
    try:
        parse_nsa_id(nsa_id_text)
    except ValueError:
        errors.append(s["err_nsa_id"])
    if channel not in CHANNELS:
        errors.append(s["err_channel"])
    return errors


def build_args(serial_port: str, prod_keys: str, world_dir: str,
               nsa_id_text: str, channel: int,
               server_dir: str | None = None) -> argparse.Namespace:
    """Build the same Namespace shape cli.run_host expects.

    Default BDS folder: ./server from source; in exe form the
    per-user app-data folder, because the exe may live somewhere
    unwritable (e.g. Program Files) and its cwd is not reliable.
    """
    if server_dir is None:
        server_dir = str(app_data_dir() / "server") if is_frozen() \
            else "server"
    return argparse.Namespace(
        nsa_id=nsa_id_text.strip(),
        prod_keys=Path(prod_keys),
        world_dir=Path(world_dir),
        server_dir=Path(server_dir),
        world_name="BedrockLDN World",
        host_name="BedrockLDN",
        port=DEFAULT_PORT,
        bds_version=DEFAULT_BDS_VERSION,
        download_bds=False,
        start_bds=False,
        dry_run=False,
        serial_port=serial_port.strip(),
        channel=channel,
    )


SETTINGS_FILENAME = "settings.json"


def settings_path() -> Path:
    """Per-user settings file (writable in exe form too).

    On Windows this is
    ``%LOCALAPPDATA%\\bedropldn-windows-esp32\\settings.json``.
    """
    return app_data_dir() / SETTINGS_FILENAME


def load_gui_settings(path: Path | None = None) -> dict:
    """Load persisted GUI settings, sanitised.

    Returns ``{"prod_keys": str, "world_dir": str, "channel": int,
    "persist_dir": str}``.
    A saved path that no longer exists (prod.keys must be a file,
    the world folder a directory) comes back as "" so the field
    starts empty instead of pointing at something stale. A missing
    or corrupt file, or unexpected value types, fall back to
    defaults. Any other keys in the file (including an ``nsa_id``
    someone may have put there) are ignored: the NSA ID is never
    persisted or restored.
    """
    result = {"prod_keys": "", "world_dir": "", "channel": 6,
              "persist_dir": "", "persist_method": "offline",
              "lang": ""}
    try:
        raw = json.loads(
            (path or settings_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return result
    if not isinstance(raw, dict):
        return result
    prod_keys = raw.get("prod_keys")
    if isinstance(prod_keys, str) and prod_keys.strip() \
            and Path(prod_keys.strip()).is_file():
        result["prod_keys"] = prod_keys.strip()
    world_dir = raw.get("world_dir")
    if isinstance(world_dir, str) and world_dir.strip() \
            and Path(world_dir.strip()).is_dir():
        result["world_dir"] = world_dir.strip()
    channel = raw.get("channel")
    if channel in CHANNELS:
        result["channel"] = channel
    persist_dir = raw.get("persist_dir")
    if isinstance(persist_dir, str) and persist_dir.strip() \
            and Path(persist_dir.strip()).is_dir():
        result["persist_dir"] = persist_dir.strip()
    if raw.get("persist_method") in ("offline", "lan"):
        result["persist_method"] = raw["persist_method"]
    if raw.get("lang") in LANGUAGES:
        result["lang"] = raw["lang"]
    return result


def save_gui_settings(prod_keys: str, world_dir: str,
                      channel: int = 6,
                      path: Path | None = None,
                      persist_dir: str = "",
                      persist_method: str = "offline",
                      lang: str = "") -> bool:
    """Persist the prod.keys / world / persist folder paths.

    Only these paths (and channel) are written -- never the NSA ID
    or the console IP. The write is
    atomic (temp file + replace) and failures are swallowed
    (returns False) so a read-only profile cannot break the GUI.
    """
    data = {
        "prod_keys": (prod_keys or "").strip(),
        "world_dir": (world_dir or "").strip(),
        "channel": channel if channel in CHANNELS else 6,
        "persist_dir": (persist_dir or "").strip(),
        "persist_method": persist_method
        if persist_method in ("offline", "lan") else "offline",
        "lang": lang if lang in LANGUAGES else "",
    }
    target = path or settings_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        tmp.replace(target)
    except OSError:
        return False
    return True


class StopWait:
    """wait() for HostDeps: sleeps briefly, raises on stop request.

    KeyboardInterrupt is what run_host already handles as a clean
    shutdown, so the GUI stop path reuses the CLI cleanup exactly.
    """

    def __init__(self) -> None:
        self.stop_event = threading.Event()

    def request_stop(self) -> None:
        self.stop_event.set()

    def __call__(self) -> None:
        if self.stop_event.wait(0.2):
            raise KeyboardInterrupt


def parse_stats_line(text: str) -> str | None:
    """Extract the LDN stats payload from a log line, if present."""
    marker = "LDN stats:"
    idx = text.find(marker)
    if idx < 0:
        return None
    return text[idx + len(marker):].strip()


# --- progress reporting -------------------------------------------
# Controllers emit (op, fraction, status) events: op is one of
# "flashing" / "hosting" / "persist" / "offline", fraction is
# 0.0..1.0 for determinate progress or None when the remaining
# time is unknown (the GUI shows an indeterminate bar), and
# status is "running" / "done" / "error". On error the fraction
# is None and the GUI keeps the last determinate value.

_ESPTOOL_PERCENT_RE = re.compile(r"\((\d+(?:\.\d+)?)\s*%\)")
_HOST_STEP_RE = re.compile(r"\[(\d+)/(\d+)\]")


def parse_esptool_percent(text: str) -> float | None:
    """Percent from an esptool line like "Writing at 0x.. (42 %)".

    Returns 0.0..1.0, or None when the line carries no percent.
    """
    match = _ESPTOOL_PERCENT_RE.search(text)
    if match is None:
        return None
    return min(1.0, max(0.0, float(match.group(1)) / 100.0))


def parse_host_step(text: str) -> tuple[int, int] | None:
    """(step, total) from a "[n/5]" hosting log line, if present."""
    match = _HOST_STEP_RE.search(text)
    if match is None:
        return None
    step, total = int(match.group(1)), int(match.group(2))
    if total < 2 or not 1 <= step <= total:
        return None
    return step, total


def host_step_fraction(step: int, total: int) -> float | None:
    """Determinate fraction for a hosting step.

    Step 1 (BDS download / preparation) can take an unknown
    amount of time, so it stays indeterminate (None); the last
    step means hosting is up, i.e. preparation is complete.
    """
    if step <= 1:
        return None
    return (step - 1) / (total - 1)


class _QueueLogHandler(logging.Handler):
    def __init__(self, out_queue: "queue.Queue[str]") -> None:
        super().__init__(level=logging.INFO)
        self._queue = out_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._queue.put(self.format(record))
        except Exception:
            pass


class HostController:
    """Runs cli.run_host on a thread; GUI-agnostic and testable."""

    def __init__(self, on_log, on_state, run_host_fn=run_host,
                 on_progress=None) -> None:
        self._on_log = on_log
        self._on_state = on_state
        self._on_progress = on_progress
        self._run_host = run_host_fn
        self._thread: threading.Thread | None = None
        self._stop_wait: StopWait | None = None
        self.state = "停止"

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _set_state(self, state: str) -> None:
        self.state = state
        self._on_state(state)

    def _progress(self, fraction, status: str = "running") -> None:
        if self._on_progress is not None:
            self._on_progress(("hosting", fraction, status))

    def _log(self, text: str) -> None:
        if "[5/5]" in text and self.state == "準備中":
            self._set_state("ホスティング中")
        parsed = parse_host_step(text)
        if parsed is not None:
            step, total = parsed
            fraction = host_step_fraction(step, total)
            self._progress(
                fraction,
                "done" if step >= total else "running")
        self._on_log(text)

    def start(self, args: argparse.Namespace) -> None:
        if self.running:
            return
        self._stop_wait = StopWait()
        deps = HostDeps(wait=self._stop_wait, print_fn=self._log)
        self._set_state("準備中")
        self._progress(None)

        def worker() -> None:
            handler = _QueueLogHandler(_LogQueue(self._log))
            root = logging.getLogger()
            root.addHandler(handler)
            if root.level > logging.INFO or root.level == logging.NOTSET:
                root.setLevel(logging.INFO)
            try:
                self._run_host(args, deps)
                self._progress(1.0, "done")
                self._set_state("停止")
            except CliError as exc:
                self._log(f"error: {exc}")
                self._progress(None, "error")
                self._set_state("エラー")
            except Exception as exc:  # never leak args/NSA into the log
                self._log(f"error: {type(exc).__name__}: {exc}")
                self._progress(None, "error")
                self._set_state("エラー")
            finally:
                root.removeHandler(handler)

        self._thread = threading.Thread(
            target=worker, name="bedrop-host-gui", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self.running and self._stop_wait is not None:
            self._set_state("停止中")
            self._stop_wait.request_stop()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


class FlashController:
    """Runs firmware flashing on a thread; GUI-agnostic."""

    def __init__(self, on_log, on_state,
                 flash_fn=flash_firmware,
                 busy_state: str = "書き込み中",
                 on_progress=None) -> None:
        self._on_log = on_log
        self._on_state = on_state
        self._on_progress = on_progress
        self._flash = flash_fn
        self._max_fraction = 0.0
        self._busy_state = busy_state
        self._thread: threading.Thread | None = None
        self.state = "停止"

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _set_state(self, state: str) -> None:
        self.state = state
        self._on_state(state)

    def _progress(self, fraction, status: str = "running") -> None:
        if self._on_progress is not None:
            self._on_progress(("flashing", fraction, status))

    def _log(self, text: str) -> None:
        # esptool reports "(42 %)" while writing; until the first
        # percent appears (connecting / erasing) the bar stays
        # indeterminate. Percent restarts per image in trio form,
        # so keep the bar monotonic within one run.
        fraction = parse_esptool_percent(text)
        if fraction is not None:
            self._max_fraction = max(self._max_fraction, fraction)
            self._progress(self._max_fraction)
        self._on_log(text)

    def start(self, port: str) -> None:
        if self.running:
            return
        self._max_fraction = 0.0
        self._set_state(self._busy_state)
        self._progress(None)

        def worker() -> None:
            try:
                ok = self._flash(port, self._log)
            except Exception as exc:
                self._on_log(f"error: {type(exc).__name__}: {exc}")
                ok = False
            self._progress(1.0 if ok else None,
                           "done" if ok else "error")
            self._set_state("停止" if ok else "エラー")

        self._thread = threading.Thread(
            target=worker, name="bedrop-flash-gui", daemon=True)
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


class PersistController:
    """Runs run_persist on a thread; GUI-agnostic and testable."""

    def __init__(self, on_log, on_state,
                 persist_fn=run_persist, on_progress=None) -> None:
        self._on_log = on_log
        self._on_state = on_state
        self._on_progress = on_progress
        self._persist = persist_fn
        self._thread: threading.Thread | None = None
        self.state = "停止"

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _set_state(self, state: str) -> None:
        self.state = state
        self._on_state(state)

    def start(self, console_ip: str, folder: str,
              uninstall: bool = False, lang: str = DEFAULT_LANG,
              runner=None) -> None:
        if self.running:
            return
        self._set_state("常駐化中")
        if self._on_progress is not None:
            # The runner gives no percent; indeterminate until
            # the OK marker / failure comes back.
            self._on_progress(("persist", None, "running"))
        persist_fn = runner or self._persist

        def worker() -> None:
            try:
                ok = persist_fn(
                    console_ip, folder, uninstall=uninstall,
                    log=self._on_log, lang=lang)
            except PersistError as exc:
                self._on_log(f"error: {exc}")
                ok = False
            except Exception as exc:
                self._on_log(f"error: {type(exc).__name__}: {exc}")
                ok = False
            if self._on_progress is not None:
                self._on_progress(
                    ("persist", 1.0 if ok else None,
                     "done" if ok else "error"))
            self._set_state("停止" if ok else "エラー")

        self._thread = threading.Thread(
            target=worker, name="bedrop-persist-gui", daemon=True)
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


class _LogQueue:
    """Minimal queue shim so _QueueLogHandler can call the GUI log."""

    def __init__(self, on_log) -> None:
        self._on_log = on_log

    def put(self, text: str) -> None:
        self._on_log(text)


# Dark, calm palette with a blue accent. ttk "clam" is the only
# built-in theme that honours these colours on Windows too.
COLORS = {
    "bg": "#161a22",
    "card": "#202635",
    "card_border": "#2e3648",
    "field": "#141922",
    "text": "#e8edf5",
    "muted": "#9aa7bc",
    "accent": "#4da3ff",
    "accent_active": "#6db3ff",
    "accent_text": "#0b1220",
    "success": "#3ddc84",
    "warning": "#ffb454",
    "error": "#ff6b6b",
    "log_bg": "#10141c",
    "log_fg": "#c9d6e8",
}

STATE_COLORS = {
    "停止": COLORS["muted"],
    "準備中": COLORS["warning"],
    "ホスティング中": COLORS["success"],
    "停止中": COLORS["warning"],
    "書き込み中": COLORS["warning"],
    "常駐化中": COLORS["warning"],
    "エラー": COLORS["error"],
}


def _apply_theme(root) -> None:
    from tkinter import ttk

    c = COLORS
    root.configure(bg=c["bg"])
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    font = ("Segoe UI", 10)
    style.configure(".", background=c["bg"], foreground=c["text"],
                    font=font, bordercolor=c["card_border"],
                    focuscolor=c["accent"])
    style.configure("TFrame", background=c["bg"])
    style.configure("Card.TFrame", background=c["card"],
                    bordercolor=c["card_border"], relief="solid",
                    borderwidth=1)
    style.configure("CardInner.TFrame", background=c["card"])
    style.configure("TLabel", background=c["bg"], foreground=c["text"])
    style.configure("Card.TLabel", background=c["card"],
                    foreground=c["text"])
    style.configure("Muted.TLabel", background=c["bg"],
                    foreground=c["muted"], font=("Segoe UI", 9))
    style.configure("CardMuted.TLabel", background=c["card"],
                    foreground=c["muted"], font=("Segoe UI", 9))
    style.configure("Title.TLabel", background=c["bg"],
                    foreground=c["text"],
                    font=("Segoe UI", 17, "bold"))
    style.configure("Subtitle.TLabel", background=c["bg"],
                    foreground=c["muted"], font=("Segoe UI", 10))
    style.configure("CardTitle.TLabel", background=c["card"],
                    foreground=c["accent"],
                    font=("Segoe UI", 11, "bold"))
    style.configure("Status.TLabel", background=c["bg"],
                    foreground=c["text"],
                    font=("Segoe UI", 11, "bold"))
    style.configure("TButton", background=c["card"],
                    foreground=c["text"], bordercolor=c["card_border"],
                    padding=(14, 7), relief="flat")
    style.map("TButton",
              background=[("active", c["card_border"]),
                          ("disabled", c["bg"])],
              foreground=[("disabled", c["muted"])])
    style.configure("Accent.TButton", background=c["accent"],
                    foreground=c["accent_text"],
                    font=("Segoe UI", 11, "bold"),
                    padding=(20, 9), relief="flat")
    style.map("Accent.TButton",
              background=[("active", c["accent_active"]),
                          ("disabled", c["card_border"])],
              foreground=[("disabled", c["muted"])])
    style.configure("TEntry", fieldbackground=c["field"],
                    foreground=c["text"], insertcolor=c["text"],
                    bordercolor=c["card_border"], padding=(8, 6))
    style.map("TEntry", bordercolor=[("focus", c["accent"])])
    style.configure("TCombobox", fieldbackground=c["field"],
                    foreground=c["text"], background=c["card"],
                    arrowcolor=c["muted"],
                    bordercolor=c["card_border"], padding=(8, 5))
    style.map("TCombobox",
              fieldbackground=[("readonly", c["field"])],
              foreground=[("readonly", c["text"])],
              bordercolor=[("focus", c["accent"])])
    style.configure("TRadiobutton", background=c["card"],
                    foreground=c["text"], padding=(6, 4))
    style.configure("TNotebook", background=c["bg"],
                    bordercolor=c["card_border"])
    style.configure("TNotebook.Tab", background=c["card"],
                    foreground=c["muted"], padding=(18, 8),
                    font=("Segoe UI", 10, "bold"))
    style.map("TNotebook.Tab",
              background=[("selected", c["card_border"])],
              foreground=[("selected", c["text"])])
    style.configure("Horizontal.TProgressbar",
                    troughcolor=c["card"], background=c["accent"],
                    bordercolor=c["card_border"], thickness=14)
    style.configure("Error.Horizontal.TProgressbar",
                    troughcolor=c["card"], background=c["error"],
                    bordercolor=c["card_border"], thickness=14)
    style.configure("Vertical.TScrollbar", background=c["card"],
                    troughcolor=c["bg"], arrowcolor=c["muted"],
                    bordercolor=c["card_border"])
    style.map("TRadiobutton",
              background=[("active", c["card"])],
              indicatorcolor=[("selected", c["accent"]),
                              ("!selected", c["field"])],
              indicatorbackground=[("selected", c["accent"]),
                                   ("!selected", c["field"])])


def build_gui():  # pragma: no cover - exercised on Windows manually
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.geometry("900x1080")
    root.minsize(720, 760)
    _apply_theme(root)

    saved = load_gui_settings()  # prod.keys / world paths + channel
    initial_lang = saved.get("lang") or detect_startup_language()
    lang = {"current": initial_lang}
    log_queue: queue.Queue[str] = queue.Queue()
    current_state = {"value": "停止"}
    has_stats = {"value": False}
    state_var = tk.StringVar()
    stats_var = tk.StringVar()

    def s() -> dict[str, str]:
        return strings(lang["current"])

    def on_log(text: str) -> None:
        log_queue.put(text)

    def on_state(state: str) -> None:
        log_queue.put(f"\x00state:{state}")

    def on_progress(event) -> None:
        op, fraction, status = event
        value = "" if fraction is None else f"{fraction:.4f}"
        log_queue.put(f"\x00progress:{op}:{value}:{status}")

    controller = HostController(on_log=on_log, on_state=on_state,
                                on_progress=on_progress)
    flash_controller = FlashController(on_log=on_log,
                                       on_state=on_state,
                                       on_progress=on_progress)
    persist_controller = PersistController(on_log=on_log,
                                           on_state=on_state,
                                           on_progress=on_progress)
    # ESP32 offline persistence session: owns the serial link while
    # the isolated AP is up. DHCP leases arrive on the reader
    # thread, so they go through the log queue to the GUI thread.
    offline_session = OfflinePersistSession(
        on_log=on_log,
        on_sta_ip=lambda ip: log_queue.put(f"\x00sta_ip:{ip}"))
    offline_busy = {"value": False}

    # Widgets whose text follows the selected language:
    # (widget, string key)
    localized: list[tuple[object, str]] = []

    def loc(widget, key: str):
        localized.append((widget, key))
        return widget

    outer = ttk.Frame(root, padding=(22, 18))
    outer.pack(fill="both", expand=True)

    # --- header ---------------------------------------------------
    header = ttk.Frame(outer)
    header.pack(fill="x", pady=(0, 14))
    # Grid (not pack) so the long English title cannot squeeze the
    # language selector down to just its arrow button.
    header.columnconfigure(0, weight=1)
    header.columnconfigure(1, weight=0)
    title_box = ttk.Frame(header)
    title_box.grid(row=0, column=0, sticky="ew")
    loc(ttk.Label(title_box, style="Title.TLabel"), "title").pack(
        anchor="w")
    loc(ttk.Label(title_box, style="Subtitle.TLabel"),
        "subtitle").pack(anchor="w", pady=(2, 0))
    loc(ttk.Label(title_box, style="Muted.TLabel"),
        "status_notice").pack(anchor="w", pady=(2, 0))

    lang_box = ttk.Frame(header)
    lang_box.grid(row=0, column=1, sticky="ne", padx=(12, 0))
    loc(ttk.Label(lang_box, style="Muted.TLabel"), "language").pack(
        side="left", padx=(0, 6))
    lang_var = tk.StringVar(value=LANGUAGE_LABELS[initial_lang])
    lang_combo = ttk.Combobox(
        lang_box, textvariable=lang_var, state="readonly", width=12,
        values=[LANGUAGE_LABELS[code] for code in LANGUAGES])
    lang_combo.pack(side="left")

    notebook = ttk.Notebook(outer, height=730)
    notebook.pack(fill="both", expand=True)
    host_tab = ttk.Frame(notebook, padding=(2, 12))
    guide_tab = ttk.Frame(notebook, padding=(2, 12))
    notebook.add(host_tab, text="")
    notebook.add(guide_tab, text="")

    def make_scrollable(tab):
        """Canvas + scrollbar filling a notebook tab.

        Returns (inner frame to build content in, canvas, wheel
        handler). The wheel handler is bound on canvas enter/leave
        (bind_all) and can also be bound directly to descendant
        widgets, whose pointer area covers most of the canvas.
        """
        canvas = tk.Canvas(tab, bg=COLORS["bg"],
                           highlightthickness=0, borderwidth=0)
        scroll = ttk.Scrollbar(tab, orient="vertical",
                               command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        inner = ttk.Frame(canvas)
        window = canvas.create_window((0, 0), window=inner,
                                      anchor="nw")

        def _configure(_event=None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.itemconfigure(window,
                                 width=canvas.winfo_width())

        inner.bind("<Configure>", _configure)
        canvas.bind("<Configure>", _configure)

        def wheel(event) -> None:
            delta = getattr(event, "delta", 0)
            if delta:
                canvas.yview_scroll(-1 if delta > 0 else 1,
                                    "units")
            elif getattr(event, "num", None) == 4:
                canvas.yview_scroll(-1, "units")
            elif getattr(event, "num", None) == 5:
                canvas.yview_scroll(1, "units")

        canvas.bind(
            "<Enter>",
            lambda _e: canvas.bind_all("<MouseWheel>", wheel))
        canvas.bind(
            "<Leave>",
            lambda _e: canvas.unbind_all("<MouseWheel>"))
        canvas.bind("<Button-4>", wheel)
        canvas.bind("<Button-5>", wheel)
        return inner, canvas, wheel

    # The hosting content (prerequisites, settings, persistence,
    # controls, log) is taller than the window, so the whole tab
    # scrolls; otherwise the persistence buttons and log fall
    # below the visible area with no way to reach them.
    host_inner, host_canvas, host_wheel = make_scrollable(host_tab)

    def make_card(title_key: str):
        card = ttk.Frame(host_inner, style="Card.TFrame",
                         padding=(18, 14))
        card.pack(fill="x", pady=(0, 12), padx=(0, 8))
        loc(ttk.Label(card, style="CardTitle.TLabel"), title_key).pack(
            anchor="w", pady=(0, 8))
        return card

    # --- prerequisites card --------------------------------------
    pre_card = make_card("prerequisites_title")
    pre_label = loc(
        ttk.Label(pre_card, style="Card.TLabel", justify="left",
                  wraplength=780),
        "prerequisites")
    pre_label.pack(anchor="w")

    # --- settings card -------------------------------------------
    set_card = make_card("settings_title")
    rows = ttk.Frame(set_card, style="CardInner.TFrame")
    rows.pack(fill="x")
    rows.columnconfigure(1, weight=1)

    def add_row(label_key: str) -> int:
        row = add_row.row
        loc(ttk.Label(rows, style="Card.TLabel"), label_key).grid(
            row=row, column=0, sticky="w", padx=(0, 14), pady=5)
        add_row.row += 1
        return row
    add_row.row = 0

    r = add_row("port")
    port_var = tk.StringVar()
    port_box = ttk.Combobox(rows, textvariable=port_var)
    port_box["values"] = list_serial_ports()
    port_box.grid(row=r, column=1, sticky="ew", pady=5)

    def refresh_ports() -> None:
        infos = list_serial_port_infos()
        port_box["values"] = sorted(i["device"] for i in infos)
        picked, candidates = pick_esp32_port(infos)
        if picked is not None:
            port_var.set(picked)
            on_log(s()["port_autodetected"].format(port=picked))
        elif candidates:
            on_log(s()["port_candidates"].format(
                ports=", ".join(candidates)))
        else:
            on_log(s()["port_not_detected"])

    loc(ttk.Button(rows, command=refresh_ports), "refresh_ports").grid(
        row=r, column=2, padx=(10, 0), pady=5)

    # Which of the board's two USB sockets to use, right under the
    # port field so it is seen before selecting a port.
    hint_row = add_row.row
    add_row.row += 1
    port_hint_label = loc(
        ttk.Label(rows, style="CardMuted.TLabel"), "port_hint")
    port_hint_label.configure(foreground=COLORS["accent"])
    port_hint_label.grid(row=hint_row, column=1, sticky="w",
                         pady=(0, 5))

    r = add_row("prod_keys")
    prod_keys_var = tk.StringVar(value=saved["prod_keys"])
    ttk.Entry(rows, textvariable=prod_keys_var).grid(
        row=r, column=1, sticky="ew", pady=5)
    loc(ttk.Button(
        rows,
        command=lambda: prod_keys_var.set(
            filedialog.askopenfilename(title=s()["dialog_prod_keys"])
            or prod_keys_var.get()),
    ), "browse").grid(row=r, column=2, padx=(10, 0), pady=5)

    r = add_row("world_dir")
    world_var = tk.StringVar(value=saved["world_dir"])
    ttk.Entry(rows, textvariable=world_var).grid(
        row=r, column=1, sticky="ew", pady=5)
    loc(ttk.Button(
        rows,
        command=lambda: world_var.set(
            filedialog.askdirectory(title=s()["dialog_world_dir"])
            or world_var.get()),
    ), "browse").grid(row=r, column=2, padx=(10, 0), pady=5)

    hint_row = add_row.row
    add_row.row += 1
    loc(ttk.Label(rows, style="CardMuted.TLabel"),
        "paths_saved_hint").grid(row=hint_row, column=1, sticky="w",
                                 pady=(0, 5))

    r = add_row("nsa_id")
    nsa_var = tk.StringVar()
    ttk.Entry(rows, textvariable=nsa_var, show="•").grid(
        row=r, column=1, sticky="ew", pady=5)
    loc(ttk.Label(rows, style="CardMuted.TLabel"), "nsa_id_hint").grid(
        row=r, column=2, padx=(10, 0), pady=5, sticky="w")

    r = add_row("channel")
    channel_var = tk.IntVar(value=saved["channel"])
    channel_frame = ttk.Frame(rows, style="CardInner.TFrame")
    channel_frame.grid(row=r, column=1, sticky="w", pady=5)
    for ch in CHANNELS:
        ttk.Radiobutton(channel_frame, text=str(ch), value=ch,
                        variable=channel_var).pack(side="left", padx=4)

    r = add_row.row
    add_row.row += 1
    flash_btn_frame = ttk.Frame(rows, style="CardInner.TFrame")
    flash_btn_frame.grid(row=r, column=1, sticky="w", pady=5)
    flash_btn = loc(ttk.Button(flash_btn_frame), "flash_firmware")
    flash_btn.pack(side="left")

    # Shared progress bar directly under the flash button:
    # firmware flashing (esptool percent), hosting preparation
    # ([n/5] steps) and persistence sending (indeterminate) all
    # report here.
    r = add_row.row
    add_row.row += 1
    progress_frame = ttk.Frame(rows, style="CardInner.TFrame")
    progress_frame.grid(row=r, column=1, columnspan=2,
                        sticky="ew", pady=(0, 5))
    progress_var = tk.StringVar()
    ttk.Label(progress_frame, textvariable=progress_var,
              style="CardMuted.TLabel").pack(anchor="w", pady=(0, 4))
    progress_bar = ttk.Progressbar(
        progress_frame, mode="determinate", maximum=100, value=0)
    progress_bar.pack(fill="x")

    # --- persistence card (bedropFS-kaihen, user-supplied) -------
    persist_card = make_card("persist_title")
    loc(ttk.Label(persist_card, style="CardMuted.TLabel",
                  justify="left", wraplength=780),
        "persist_hint").pack(anchor="w", pady=(0, 8))
    prows = ttk.Frame(persist_card, style="CardInner.TFrame")
    prows.pack(fill="x")
    prows.columnconfigure(1, weight=1)
    loc(ttk.Label(prows, style="Card.TLabel"),
        "persist_method").grid(row=0, column=0, sticky="w",
                               padx=(0, 14), pady=5)
    persist_method_var = tk.StringVar(
        value=saved.get("persist_method", "offline"))
    method_frame = ttk.Frame(prows, style="CardInner.TFrame")
    method_frame.grid(row=0, column=1, columnspan=2,
                      sticky="w", pady=5)
    loc(ttk.Radiobutton(method_frame, value="offline",
                        variable=persist_method_var),
        "persist_method_offline").pack(side="left", padx=4)
    loc(ttk.Radiobutton(method_frame, value="lan",
                        variable=persist_method_var),
        "persist_method_lan").pack(side="left", padx=4)
    offline_btn_frame = ttk.Frame(prows, style="CardInner.TFrame")
    offline_btn_frame.grid(row=1, column=1, sticky="w", pady=5)
    offline_start_btn = loc(ttk.Button(offline_btn_frame),
                            "offline_ap_start")
    offline_start_btn.pack(side="left")
    offline_stop_btn = loc(
        ttk.Button(offline_btn_frame, state="disabled"),
        "offline_ap_stop")
    offline_stop_btn.pack(side="left", padx=(10, 0))
    # The offline hint spans the input columns on its own row;
    # putting it in column 2 squeezed column 1 (the radios and
    # the IP / folder entries) down to a sliver.
    loc(ttk.Label(prows, style="CardMuted.TLabel",
                  justify="left", wraplength=540),
        "offline_hint").grid(row=2, column=1, columnspan=2,
                             pady=(0, 5), sticky="ew")
    loc(ttk.Label(prows, style="Card.TLabel"),
        "console_ip").grid(row=3, column=0, sticky="w",
                           padx=(0, 14), pady=5)
    console_ip_var = tk.StringVar()
    ttk.Entry(prows, textvariable=console_ip_var).grid(
        row=3, column=1, sticky="ew", pady=5)
    loc(ttk.Label(prows, style="CardMuted.TLabel"),
        "console_ip_hint").grid(row=3, column=2, padx=(10, 0),
                                pady=5, sticky="w")
    loc(ttk.Label(prows, style="Card.TLabel"),
        "persist_dir").grid(row=4, column=0, sticky="w",
                            padx=(0, 14), pady=5)
    persist_dir_var = tk.StringVar(value=saved["persist_dir"])
    ttk.Entry(prows, textvariable=persist_dir_var).grid(
        row=4, column=1, sticky="ew", pady=5)
    loc(ttk.Button(
        prows,
        command=lambda: persist_dir_var.set(
            filedialog.askdirectory(title=s()["dialog_persist_dir"])
            or persist_dir_var.get()),
    ), "browse").grid(row=4, column=2, padx=(10, 0), pady=5)
    persist_btn_frame = ttk.Frame(persist_card,
                                  style="CardInner.TFrame")
    persist_btn_frame.pack(anchor="w", pady=(8, 0))
    persist_install_btn = loc(
        ttk.Button(persist_btn_frame, style="Accent.TButton"),
        "persist_install")
    persist_install_btn.pack(side="left")
    persist_uninstall_btn = loc(
        ttk.Button(persist_btn_frame), "persist_uninstall")
    persist_uninstall_btn.pack(side="left", padx=(10, 0))

    # --- controls -------------------------------------------------
    controls = ttk.Frame(host_inner)
    controls.pack(fill="x", pady=(2, 10), padx=(0, 8))
    start_btn = loc(
        ttk.Button(controls, style="Accent.TButton"), "start")
    stop_btn = loc(ttk.Button(controls, state="disabled"), "stop")
    start_btn.pack(side="left")
    stop_btn.pack(side="left", padx=(10, 0))
    loc(ttk.Label(controls, style="Muted.TLabel"),
        "state_label").pack(side="left", padx=(22, 6))
    dot_label = ttk.Label(controls, text="●",
                          foreground=COLORS["muted"])
    dot_label.pack(side="left")
    ttk.Label(controls, textvariable=state_var,
              style="Status.TLabel").pack(side="left", padx=(4, 0))

    progress_state = {"op": None, "fraction": None,
                      "status": "idle", "indeterminate": False}

    def refresh_progress_label() -> None:
        table = s()
        status = progress_state["status"]
        if status == "idle":
            progress_var.set(table["progress_idle"])
            return
        if status == "done":
            text = table.get(
                f"progress_done_{progress_state['op']}",
                table["progress_done"])
        elif status == "error":
            text = table.get(
                f"progress_error_{progress_state['op']}",
                table["progress_error"])
        else:
            text = table.get(
                f"progress_{progress_state['op']}",
                table["progress_idle"])
        fraction = progress_state["fraction"]
        if fraction is not None:
            text += f" {fraction * 100:.0f}%"
        progress_var.set(text)

    def apply_progress(op, fraction, status) -> None:
        progress_state["op"] = op
        progress_state["status"] = status
        if status == "error":
            if progress_state["indeterminate"]:
                progress_bar.stop()
                progress_state["indeterminate"] = False
                progress_bar.configure(mode="determinate")
                if progress_state["fraction"] is None:
                    progress_bar.configure(value=0)
            progress_bar.configure(
                style="Error.Horizontal.TProgressbar")
        elif fraction is None:
            progress_state["fraction"] = None
            progress_bar.configure(style="Horizontal.TProgressbar")
            if not progress_state["indeterminate"]:
                progress_bar.configure(mode="indeterminate")
                progress_bar.start(12)
                progress_state["indeterminate"] = True
        else:
            progress_state["fraction"] = fraction
            progress_bar.configure(style="Horizontal.TProgressbar")
            if progress_state["indeterminate"]:
                progress_bar.stop()
                progress_state["indeterminate"] = False
            progress_bar.configure(mode="determinate",
                                   value=fraction * 100)
        refresh_progress_label()

    ttk.Label(host_inner, textvariable=stats_var,
              style="Muted.TLabel", justify="left",
              wraplength=800).pack(anchor="w", pady=(0, 8),
                                   padx=(0, 8))

    # --- log card -------------------------------------------------
    log_card = ttk.Frame(host_inner, style="Card.TFrame",
                         padding=(18, 14))
    log_card.pack(fill="x", pady=(0, 12), padx=(0, 8))
    loc(ttk.Label(log_card, style="CardTitle.TLabel"),
        "log_title").pack(anchor="w", pady=(0, 8))
    log_text = tk.Text(
        log_card, height=8, state="disabled",
        bg=COLORS["log_bg"], fg=COLORS["log_fg"],
        font=("Consolas", 9), borderwidth=0, highlightthickness=1,
        highlightbackground=COLORS["card_border"],
        highlightcolor=COLORS["accent"], padx=10, pady=8,
        insertbackground=COLORS["text"])
    log_text.pack(fill="x")

    # Mouse wheel over the hosting content scrolls the tab. The
    # content widgets cover the canvas, so bind them directly
    # (except the log Text, which scrolls itself, and the port
    # combobox, whose wheel changes the selection).
    def _bind_host_wheel(widget) -> None:
        if widget.winfo_class() not in ("Text", "TCombobox"):
            widget.bind("<MouseWheel>", host_wheel)
            widget.bind("<Button-4>", host_wheel)
            widget.bind("<Button-5>", host_wheel)
        for child in widget.winfo_children():
            _bind_host_wheel(child)

    _bind_host_wheel(host_inner)

    credits_label = loc(
        ttk.Label(outer, style="Muted.TLabel", justify="left",
                  wraplength=800),
        "credits")
    credits_label.pack(side="bottom", anchor="w", fill="x",
                       pady=(10, 0))

    # --- guide tab (scrollable, localized, copyable commands) ----
    guide_inner, guide_canvas, _guide_wheel = make_scrollable(
        guide_tab)

    def copy_to_clipboard(text: str) -> None:
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update_idletasks()

    # Command boxes reflect the Hosting-tab inputs live, including
    # the NSA ID (masked in its entry). It is not logged or saved.
    cmd_boxes: dict[str, tk.Text] = {}
    current_commands = {"value": render_guide_commands()}

    def refresh_guide_commands(*_args) -> None:
        try:
            channel = channel_var.get()
        except Exception:
            channel = 6
        commands = render_guide_commands(
            port_var.get(), prod_keys_var.get(), world_var.get(),
            channel, nsa_var.get())
        current_commands["value"] = commands
        for key, box in cmd_boxes.items():
            box.configure(state="normal")
            box.delete("1.0", "end")
            box.insert("1.0", commands[key])
            box.configure(height=commands[key].count("\n") + 1,
                          state="disabled")

    # Guide bodies are read-only Text widgets so URLs and named
    # references (nxapi, ESP-IDF, bedROPldn, ...) can be clickable
    # links: accent colour + underline, hand cursor, click opens
    # the default browser. Re-rendered on language switch.
    guide_bodies: list[tuple[object, str]] = []

    def render_guide_body(widget, text: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        for index, (segment, url) in enumerate(
                guide_link_segments(text)):
            if url is None:
                widget.insert("end", segment)
                continue
            tag = f"link{index}"
            widget.insert("end", segment, tag)
            widget.tag_configure(
                tag, foreground=COLORS["accent"], underline=True)
            widget.tag_bind(
                tag, "<Button-1>",
                lambda _event, u=url: open_guide_link(u))
            widget.tag_bind(
                tag, "<Enter>",
                lambda _event: widget.configure(cursor="hand2"))
            widget.tag_bind(
                tag, "<Leave>",
                lambda _event: widget.configure(cursor=""))
        widget.configure(state="disabled",
                         height=guide_body_height(text))
        fit_guide_body(widget)

    def fit_guide_body(widget) -> None:
        # Once visible, refit height to the real wrapped layout.
        if widget.winfo_width() <= 100:
            return
        try:
            lines = widget.count("1.0", "end", "displaylines")
        except Exception:
            return
        if lines and widget.cget("height") != lines[0]:
            widget.configure(height=max(1, lines[0]))

    for title_key, body_key, command_key in GUIDE_SECTIONS:
        card = ttk.Frame(guide_inner, style="Card.TFrame",
                         padding=(18, 14))
        card.pack(fill="x", pady=(0, 12), padx=(0, 8))
        loc(ttk.Label(card, style="CardTitle.TLabel"),
            title_key).pack(anchor="w", pady=(0, 8))
        body_widget = tk.Text(
            card, height=3, width=92, wrap="word",
            bg=COLORS["card"], fg=COLORS["text"],
            font=("Segoe UI", 10), borderwidth=0,
            highlightthickness=0, padx=0, pady=0,
            insertbackground=COLORS["text"])
        body_widget.pack(anchor="w", fill="x")
        body_widget.bind(
            "<Configure>",
            lambda _event, w=body_widget: fit_guide_body(w))
        guide_bodies.append((body_widget, body_key))
        if command_key is not None:
            command = current_commands["value"][command_key]
            cmd_box = tk.Text(
                card, height=command.count("\n") + 1, width=76,
                bg=COLORS["log_bg"], fg=COLORS["log_fg"],
                font=("Consolas", 9), borderwidth=0,
                highlightthickness=1,
                highlightbackground=COLORS["card_border"],
                highlightcolor=COLORS["accent"], padx=10, pady=8,
                insertbackground=COLORS["text"], wrap="none")
            cmd_box.insert("1.0", command)
            cmd_box.configure(state="disabled")
            cmd_box.pack(anchor="w", pady=(10, 8), fill="x")
            cmd_boxes[command_key] = cmd_box
            loc(ttk.Button(
                card,
                command=lambda key=command_key: copy_to_clipboard(
                    current_commands["value"][key]),
            ), "guide_copy").pack(anchor="w")

    for var in (port_var, prod_keys_var, world_var, channel_var,
                nsa_var):
        var.trace_add("write", refresh_guide_commands)
    refresh_guide_commands()

    # Persist prod.keys / world folder paths (and channel) so the
    # next launch restores them. Debounced so typing a path does
    # not rewrite the file on every keystroke. The NSA ID is
    # deliberately not part of this.
    save_job = {"id": None}

    def persist_settings() -> None:
        save_job["id"] = None
        try:
            channel = channel_var.get()
        except Exception:
            channel = 6
        save_gui_settings(prod_keys_var.get(), world_var.get(),
                          channel,
                          persist_dir=persist_dir_var.get(),
                          persist_method=persist_method_var.get(),
                          lang=lang["current"])

    def schedule_persist(*_args) -> None:
        if save_job["id"] is not None:
            root.after_cancel(save_job["id"])
        save_job["id"] = root.after(500, persist_settings)

    for var in (prod_keys_var, world_var, channel_var,
                persist_dir_var, persist_method_var):
        var.trace_add("write", schedule_persist)

    def refresh_state_display() -> None:
        state_var.set(state_text(current_state["value"],
                                 lang["current"]))
        dot_label.configure(
            foreground=STATE_COLORS.get(current_state["value"],
                                        COLORS["muted"]))

    def apply_language(code: str) -> None:
        lang["current"] = code
        # Keep the selector showing the current language name.
        lang_var.set(LANGUAGE_LABELS[code])
        table = s()
        root.title(table["title"])
        notebook.tab(host_tab, text=table["tab_host"])
        notebook.tab(guide_tab, text=table["tab_guide"])
        for widget, key in localized:
            widget.configure(text=table[key])
        for widget, body_key in guide_bodies:
            render_guide_body(widget, table[body_key])
        if not has_stats["value"]:
            stats_var.set(table["stats_none"])
        refresh_progress_label()
        refresh_state_display()

    def on_language_selected(_event=None) -> None:
        label = lang_var.get()
        for code, text in LANGUAGE_LABELS.items():
            if text == label:
                apply_language(code)
                persist_settings()
                return

    lang_combo.bind("<<ComboboxSelected>>", on_language_selected)

    def set_running_ui(running: bool) -> None:
        start_btn.configure(state="disabled" if running else "normal")
        stop_btn.configure(state="normal" if running else "disabled")
        flash_btn.configure(state="disabled" if running else "normal")
        persist_install_btn.configure(
            state="disabled" if running else "normal")
        persist_uninstall_btn.configure(
            state="disabled" if running else "normal")
        refresh_offline_buttons()

    def refresh_offline_buttons() -> None:
        busy = (offline_busy["value"] or controller.running
                or flash_controller.running
                or persist_controller.running)
        offline_start_btn.configure(
            state="disabled" if busy or offline_session.ap_running
            else "normal")
        offline_stop_btn.configure(
            state="normal" if offline_session.ap_running
            and not persist_controller.running else "disabled")

    def _offline_worker(fn) -> None:
        offline_busy["value"] = True
        refresh_offline_buttons()
        on_progress(("offline", None, "running"))

        def worker() -> None:
            ok = True
            try:
                fn()
            except PersistError as exc:
                on_log(f"error: {exc}")
                ok = False
            except Exception as exc:
                on_log(f"error: {type(exc).__name__}: {exc}")
                ok = False
            finally:
                on_progress(("offline", 1.0 if ok else None,
                             "done" if ok else "error"))
                offline_busy["value"] = False
                log_queue.put("\x00offline_buttons")

        threading.Thread(target=worker, name="bedrop-offline-ap",
                         daemon=True).start()

    def on_offline_start() -> None:
        if offline_busy["value"] or controller.running:
            return
        try:
            channel = channel_var.get()
        except Exception:
            channel = 6
        _offline_worker(lambda: offline_session.start_ap(
            port_var.get(), channel=channel, lang=lang["current"]))

    def on_offline_stop() -> None:
        if offline_busy["value"]:
            return
        _offline_worker(
            lambda: offline_session.stop_ap(lang=lang["current"]))

    def on_start() -> None:
        errors = validate_inputs(
            port_var.get(), prod_keys_var.get(), world_var.get(),
            nsa_var.get(), channel_var.get(), lang=lang["current"])
        if errors:
            messagebox.showerror(s()["dialog_error_title"],
                                 "\n".join(errors))
            return
        persist_settings()
        args = build_args(
            port_var.get(), prod_keys_var.get(), world_var.get(),
            nsa_var.get(), channel_var.get())
        set_running_ui(True)
        controller.start(args)

    def on_stop() -> None:
        controller.stop()

    def on_flash() -> None:
        if (controller.running or flash_controller.running
                or persist_controller.running):
            return
        if not port_var.get().strip():
            messagebox.showerror(s()["dialog_error_title"],
                                 s()["err_port"])
            return
        if not messagebox.askokcancel(
                s()["flash_confirm_title"],
                s()["flash_confirm_body"]):
            return
        set_running_ui(True)
        stop_btn.configure(state="disabled")
        flash_controller.start(port_var.get())

    def on_persist(uninstall: bool) -> None:
        if (controller.running or flash_controller.running
                or persist_controller.running):
            return
        errors = validate_persist_inputs(
            console_ip_var.get(), persist_dir_var.get(),
            uninstall=uninstall, lang=lang["current"])
        if errors:
            messagebox.showerror(s()["dialog_error_title"],
                                 "\n".join(errors))
            return
        # Brick-risk confirmation every time, by design.
        if uninstall:
            confirmed = messagebox.askokcancel(
                s()["persist_uninstall_confirm_title"],
                s()["persist_uninstall_confirm_body"])
        else:
            confirmed = messagebox.askokcancel(
                s()["persist_confirm_title"],
                s()["persist_confirm_body"])
        if not confirmed:
            return
        persist_settings()
        set_running_ui(True)
        stop_btn.configure(state="disabled")
        runner = (offline_session.run
                  if persist_method_var.get() == "offline"
                  else None)
        persist_controller.start(
            console_ip_var.get(), persist_dir_var.get(),
            uninstall=uninstall, lang=lang["current"],
            runner=runner)

    start_btn.configure(command=on_start)
    stop_btn.configure(command=on_stop)
    flash_btn.configure(command=on_flash)
    offline_start_btn.configure(command=on_offline_start)
    offline_stop_btn.configure(command=on_offline_stop)
    persist_install_btn.configure(
        command=lambda: on_persist(False))
    persist_uninstall_btn.configure(
        command=lambda: on_persist(True))

    def poll() -> None:
        try:
            while True:
                text = log_queue.get_nowait()
                if text.startswith("\x00sta_ip:"):
                    console_ip_var.set(text.split(":", 1)[1])
                    continue
                if text.startswith("\x00progress:"):
                    _tag, op, value, status = text.split(":", 3)
                    apply_progress(
                        op, float(value) if value else None, status)
                    if op == "flashing" and status == "done":
                        messagebox.showinfo(
                            s()["flash_done_title"],
                            s()["flash_done_body"])
                    elif op == "flashing" and status == "error":
                        messagebox.showerror(
                            s()["flash_failed_title"],
                            s()["flash_failed_body"])
                    continue
                if text == "\x00offline_buttons":
                    refresh_offline_buttons()
                    continue
                if text.startswith("\x00state:"):
                    state = text.split(":", 1)[1]
                    current_state["value"] = state
                    refresh_state_display()
                    if state in ("停止", "エラー"):
                        set_running_ui(False)
                        refresh_offline_buttons()
                    continue
                stats = parse_stats_line(text)
                if stats is not None:
                    has_stats["value"] = True
                    stats_var.set(f"LDN stats: {stats}")
                log_text.configure(state="normal")
                log_text.insert("end", text + "\n")
                log_text.see("end")
                log_text.configure(state="disabled")
        except queue.Empty:
            pass
        root.after(100, poll)

    def on_close() -> None:
        persist_settings()
        offline_session.stop_ap()
        controller.stop()
        controller.join(timeout=5)
        root.destroy()

    apply_language(initial_lang)
    refresh_ports()  # auto-detect the ESP32 port at startup
    root.protocol("WM_DELETE_WINDOW", on_close)
    root.after(100, poll)
    return root


def main() -> int:  # pragma: no cover - manual on Windows
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    root = build_gui()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

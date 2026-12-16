import tempfile
import unittest
from pathlib import Path

from bedrop_host import gui
from bedrop_host.cli import CliError


class ValidateInputsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.prod_keys = base / "prod.keys"
        self.prod_keys.write_text("dummy", encoding="utf-8")
        self.world = base / "save"
        self.world.mkdir()

    def test_valid_inputs(self):
        errors = gui.validate_inputs(
            "COM5", str(self.prod_keys), str(self.world),
            "0123456789abcdef", 6)
        self.assertEqual(errors, [])

    def test_missing_everything(self):
        errors = gui.validate_inputs("", "", "", "", 6)
        self.assertEqual(len(errors), 4)

    def test_bad_nsa_id_not_echoed(self):
        bad = "zzzzzzzzzzzzzzzz"
        errors = gui.validate_inputs(
            "COM5", str(self.prod_keys), str(self.world), bad, 6)
        self.assertEqual(len(errors), 1)
        self.assertNotIn(bad, errors[0])

    def test_missing_files_and_bad_channel(self):
        errors = gui.validate_inputs(
            "COM5", str(self.prod_keys) + ".nope",
            str(self.world) + "-nope", "0123456789abcdef", 3)
        self.assertEqual(len(errors), 3)


class BuildArgsTest(unittest.TestCase):
    def test_namespace_shape(self):
        args = gui.build_args(
            " COM5 ", "C:/keys/prod.keys", "C:/world/save",
            " 0123456789abcdef ", 11)
        self.assertEqual(args.serial_port, "COM5")
        self.assertEqual(args.nsa_id, "0123456789abcdef")
        self.assertEqual(args.channel, 11)
        self.assertIsInstance(args.prod_keys, Path)
        self.assertIsInstance(args.world_dir, Path)
        self.assertFalse(args.dry_run)


class StopWaitTest(unittest.TestCase):
    def test_raises_after_stop(self):
        wait = gui.StopWait()
        wait()  # no stop yet: returns after short sleep
        wait.request_stop()
        with self.assertRaises(KeyboardInterrupt):
            wait()


class StatsParseTest(unittest.TestCase):
    def test_parse(self):
        line = "LDN stats: adv_set=5 adv_tx=103 sta_connected=0"
        self.assertEqual(
            gui.parse_stats_line(line),
            "adv_set=5 adv_tx=103 sta_connected=0")

    def test_non_stats(self):
        self.assertIsNone(gui.parse_stats_line("[5/5] hosting"))


class ControllerTest(unittest.TestCase):
    def test_start_hosting_stop_clean(self):
        logs, states = [], []

        def fake_run_host(args, deps):
            deps.print_fn("[1/5] BDS")
            deps.print_fn("[5/5] hosting")
            while True:
                try:
                    deps.wait()
                except KeyboardInterrupt:
                    deps.print_fn("stopping")
                    return 0

        controller = gui.HostController(
            on_log=logs.append, on_state=states.append,
            run_host_fn=fake_run_host)
        controller.start(gui.build_args(
            "COM5", "prod.keys", "save", "0123456789abcdef", 6))
        # wait until hosting state reached
        for _ in range(100):
            if controller.state == "ホスティング中":
                break
            controller.join(timeout=0.05)
        self.assertEqual(controller.state, "ホスティング中")
        controller.stop()
        controller.join(timeout=5)
        self.assertFalse(controller.running)
        self.assertEqual(controller.state, "停止")
        self.assertIn("停止中", states)
        self.assertTrue(any("stopping" in line for line in logs))
        # NSA ID must never reach the log
        self.assertFalse(any("0123456789abcdef" in line for line in logs))

    def test_cli_error_state(self):
        logs, states = [], []

        def fake_run_host(args, deps):
            raise CliError("prod.keys が見つかりません")

        controller = gui.HostController(
            on_log=logs.append, on_state=states.append,
            run_host_fn=fake_run_host)
        controller.start(gui.build_args(
            "COM5", "prod.keys", "save", "0123456789abcdef", 6))
        controller.join(timeout=5)
        self.assertEqual(controller.state, "エラー")
        self.assertTrue(any("prod.keys" in line for line in logs))


class TextContentTest(unittest.TestCase):
    def test_prerequisites_and_credits(self):
        for needle in ("26.62", "23.0.1", "キャッシュ済みのフレンド",
                       "オンライン更新は禁止", "表示言語を英語",
                       "多言語版のみ対応", "日本国内版は未対応", "正式リリースでは対応手順を記載予定"):
            self.assertIn(needle, gui.PREREQUISITES_TEXT)
        for needle in ("texts", "ja_JP", "languages.json"):
            self.assertNotIn(needle, gui.PREREQUISITES_TEXT)
        for name in ("Gezine", "falsidge", "safenut", "Belopode",
                     "kinnay", "Yannik", "kayvzXD"):
            self.assertIn(name, gui.CREDITS_TEXT)

    def test_hosting_tab_is_scrollable(self):
        # The hosting content is taller than the window; the
        # whole tab must scroll (canvas + scrollbar + wheel),
        # like the guide tab, or the persistence buttons and
        # log are unreachable below the visible area.
        source = Path(gui.__file__).read_text(encoding="utf-8")
        self.assertIn("make_scrollable(host_tab)", source)
        self.assertIn("make_scrollable(", source)
        self.assertIn("guide_tab)", source)
        self.assertIn("_bind_host_wheel(host_inner)", source)
        self.assertIn('"<MouseWheel>"', source)
        self.assertIn("ttk.Scrollbar", source)

    def test_language_selector_not_squeezed_by_title(self):
        # The long English title used to squeeze the language
        # combobox down to its arrow, hiding the current
        # language name. Header must grid the selector in its
        # own column and keep its value synced on switch.
        source = Path(gui.__file__).read_text(encoding="utf-8")
        self.assertIn('header.columnconfigure(1, weight=0)', source)
        self.assertIn('lang_box.grid(row=0, column=1', source)
        self.assertIn('lang_var.set(LANGUAGE_LABELS[code])', source)
        self.assertEqual(gui.LANGUAGE_LABELS,
                         {"ja": "日本語", "en": "English"})

    def test_port_enumeration_returns_list(self):
        self.assertIsInstance(gui.list_serial_ports(), list)


class I18nTest(unittest.TestCase):
    def test_languages_have_same_keys(self):
        self.assertEqual(set(gui.STRINGS), {"ja", "en"})
        self.assertEqual(set(gui.STRINGS["ja"]), set(gui.STRINGS["en"]))
        for table in gui.STRINGS.values():
            for value in table.values():
                self.assertTrue(value.strip())

    def test_default_language_is_japanese(self):
        self.assertEqual(gui.DEFAULT_LANG, "ja")
        self.assertEqual(gui.strings("ja")["start"], "ホスティング開始")
        self.assertEqual(gui.strings("xx"), gui.STRINGS["ja"])

    def test_english_prerequisites_and_credits(self):
        en = gui.strings("en")
        for needle in ("26.62", "23.0.1", "cached friend",
                       "Never update online",
                       "display language to English",
                       "only the multi-language model",
                       "Japanese domestic model is not supported in this pre-release"):
            self.assertIn(needle, en["prerequisites"])
        for needle in ("texts", "ja_JP", "languages.json"):
            self.assertNotIn(needle, en["prerequisites"])
        for name in ("Gezine", "falsidge", "safenut", "Belopode",
                     "kinnay", "Yannik", "kayvzXD"):
            self.assertIn(name, en["credits"])
        # Labels actually differ between languages.
        for key in ("start", "stop", "port", "channel", "log_title"):
            self.assertNotEqual(gui.STRINGS["ja"][key], en[key])

    def test_state_text_localized(self):
        self.assertEqual(gui.state_text("停止", "ja"), "停止")
        self.assertEqual(gui.state_text("停止", "en"), "Stopped")
        self.assertEqual(gui.state_text("ホスティング中", "en"),
                         "Hosting")
        self.assertEqual(gui.state_text("エラー", "en"), "Error")
        self.assertEqual(gui.state_text("unknown", "en"), "unknown")


class GuideContentTest(unittest.TestCase):
    def test_guide_sections_cover_required_topics_ja(self):
        text = gui.guide_text("ja")
        for needle in (
            "Windows PC", "ESP32-S3", "v26.62", "23.0.1",
            "キャッシュ済みのフレンド",
            "BOOT", "prod.keys", "自分のSwitch 1",
            "bedROPldnのsaveフォルダ",
            "https://github.com/Belopode/bedROPldn",
            "nxapi nso auth", "nxapi nso friends",
            "認証リンク", "チャットへ貼らない",
            "Local Wireless", "グローバルリソースパック",
            "ワールドが見えない", "バージョン不一致",
            "ポートが見つからない", "オンライン更新は",
            "試作", "参加〜パック配信は実機確認済み", "FW 23.6.0",
            "表示言語を英語", "多言語版のみ",
            "日本国内版は未対応",
            "Payload runner",
            "リソースパックの読み込みに失敗しました",
            "本体の設定→データ管理→セーブデータの管理",
            "ワールドも消える",
            "bedrop-esptool-helper.exeが必要です",
            "消すと書き込み",
        ):
            self.assertIn(needle, text)

    def test_guide_sections_cover_required_topics_en(self):
        text = gui.guide_text("en")
        for needle in (
            "Windows PC", "ESP32-S3", "v26.62", "23.0.1",
            "cached friend", "holding BOOT",
            "prod.keys", "your own Switch 1", "save folder",
            "https://github.com/Belopode/bedROPldn",
            "nxapi nso auth", "nxapi nso friends",
            "auth links", "into chat", "Local Wireless",
            "Global Resource Packs", "World does not appear",
            "Version mismatch", "port not found",
            "Never update online", "Prototype",
            "joining through pack delivery is verified",
            "FW 23.6.0", "display language to English",
            "only the multi-language model",
            "Japanese domestic model is not supported in this pre-release",
            "Payload runner", "Failed to load resource pack",
            "Data Management -> Manage Save Data",
            "worlds will also be deleted",
            "bedrop-esptool-helper.exe in the",
            "deleting it breaks",
        ):
            self.assertIn(needle, text)

    def test_guide_credits_and_status_both_languages(self):
        for lang in ("ja", "en"):
            table = gui.strings(lang)
            for name in ("Gezine", "falsidge", "safenut",
                         "Belopode", "kinnay", "Yannik", "kayvzXD"):
                self.assertIn(name, table["guide_credits_body"])
            self.assertTrue(table["status_notice"].strip())
            self.assertNotEqual(table["tab_host"], table["tab_guide"])

    def test_language_warning_and_verified_status(self):
        ja = gui.guide_text("ja")
        en = gui.guide_text("en")
        # Japanese display language breaks the Payload runner
        # pack; only the multi-language model (which can switch
        # to English) is supported and the Japanese domestic
        # model is explicitly not supported. The texts-folder
        # workaround is not documented for now.
        # Deletion: Settings may crash; delete Minecraft save data
        # via console Data Management (worlds are deleted too).
        self.assertIn("表示言語を英語", ja)
        self.assertIn("多言語版のみ", ja)
        self.assertIn("日本国内版は未対応", ja)
        for needle in ("texts", "ja_JP", "languages.json",
                       "manifest.json"):
            self.assertNotIn(needle, ja)
        self.assertIn("設定に入るとエラーで落ちる場合があります", ja)
        self.assertIn("本体の設定→データ管理→セーブデータの管理", ja)
        self.assertIn("ワールドも消えるので注意", ja)
        self.assertNotIn("設定→ストレージ", ja)
        self.assertIn("display language to English", en)
        self.assertIn("only the multi-language model", en)
        self.assertIn("Japanese domestic model is not supported in this pre-release", en)
        for needle in ("texts", "ja_JP", "languages.json",
                       "manifest.json"):
            self.assertNotIn(needle, en)
        self.assertIn("opening Settings may crash", en)
        self.assertIn("Data Management -> Manage Save Data", en)
        self.assertIn("worlds will also be deleted", en)
        self.assertNotIn("Settings -> Storage", en)
        for lang in ("ja", "en"):
            notice = gui.strings(lang)["status_notice"]
            self.assertIn("23.6.0", notice)
            self.assertIn("23.0.1", notice)

    def test_guide_commands_exact_and_placeholder_only(self):
        self.assertNotIn("firmware", gui.GUIDE_COMMANDS)
        for lang in ("ja", "en"):
            self.assertNotIn("idf.py", gui.guide_text(lang))
        self.assertNotIn("dependencies", gui.GUIDE_COMMANDS)
        for lang in ("ja", "en"):
            self.assertNotIn("start-gui.bat", gui.guide_text(lang))
            self.assertNotIn("python.org", gui.guide_text(lang))
        ja = gui.guide_text("ja")
        en = gui.guide_text("en")
        # NSA ID steps: install, auth with the same account,
        # read the NSA ID column, keep links/IDs private.
        self.assertIn("nxapiをインストール", ja)
        self.assertIn("同じNintendo Account", ja)
        self.assertIn("「NSA ID」列", ja)
        self.assertIn("認証リンクやトークンは他人やチャットへ", ja)
        self.assertIn("installs nxapi", en)
        self.assertIn("same Nintendo Account", en)
        self.assertIn('"NSA ID" column', en)
        self.assertIn("Do not paste auth links", en)
        self.assertEqual(
            gui.GUIDE_COMMANDS["nxapi"],
            "npm install --global nxapi\nnxapi nso auth\n"
            "nxapi nso friends")
        # Command examples must not embed a real-looking NSA ID.
        import re
        for command in gui.GUIDE_COMMANDS.values():
            self.assertIsNone(
                re.search(r"\b[0-9a-fA-F]{16}\b", command))

    def test_guide_section_keys_exist_in_both_languages(self):
        for title_key, body_key, command_key in gui.GUIDE_SECTIONS:
            for lang in ("ja", "en"):
                self.assertIn(title_key, gui.STRINGS[lang])
                self.assertIn(body_key, gui.STRINGS[lang])
            if command_key is not None:
                self.assertIn(command_key, gui.GUIDE_COMMANDS)


class ValidateInputsEnglishTest(unittest.TestCase):
    def test_english_errors_and_nsa_not_echoed(self):
        bad = "zzzzzzzzzzzzzzzz"
        errors = gui.validate_inputs("", "", "", bad, 3, lang="en")
        self.assertEqual(len(errors), 5)
        joined = "\n".join(errors)
        self.assertIn("serial port", joined)
        self.assertIn("16 hexadecimal digits", joined)
        self.assertNotIn(bad, joined)


if __name__ == "__main__":
    unittest.main()


class RenderGuideCommandsTest(unittest.TestCase):
    def test_inputs_reflected_and_quoted(self):
        cmds = gui.render_guide_commands(
            "COM5", r"D:\my keys\prod.keys", r"D:\world save", 11)
        cli = cmds["cli_host"]
        self.assertIn("--prod-keys 'D:\\my keys\\prod.keys'", cli)
        self.assertIn("--world-dir 'D:\\world save'", cli)
        self.assertIn("--serial-port COM5", cli)
        self.assertIn("--channel 11", cli)
        # PowerShell line continuation, paste-ready.
        self.assertIn(" `\n", cli)

    def test_nsa_id_reflected_when_entered(self):
        # Clearly-dummy sequential value, not a real NSA ID.
        dummy = "0123456789abcdef"
        cmds = gui.render_guide_commands(
            "COM5", "prod.keys", "save", 6, dummy)
        self.assertIn(f"--nsa-id '{dummy}'", cmds["cli_host"])
        self.assertNotIn("<NSA_ID>", cmds["cli_host"])
        # Surrounding whitespace is trimmed before reflecting.
        cmds = gui.render_guide_commands(
            "COM5", "prod.keys", "save", 6, f"  {dummy}  ")
        self.assertIn(f"--nsa-id '{dummy}'", cmds["cli_host"])
        for lang in ("ja", "en"):
            text = gui.guide_text(
                lang, "COM5", "prod.keys", "save", 6, dummy)
            self.assertIn(f"--nsa-id '{dummy}'", text)

    def test_nsa_id_placeholder_when_empty(self):
        for empty in ("", "   "):
            cmds = gui.render_guide_commands(
                "COM5", "prod.keys", "save", 6, empty)
            self.assertIn("'<NSA_ID>'", cmds["cli_host"])
        # Default call (no NSA ID) also stays a placeholder, so the
        # bundled default commands embed no real-looking NSA ID.
        self.assertIn("'<NSA_ID>'", gui.GUIDE_COMMANDS["cli_host"])

    def test_reflecting_nsa_id_writes_no_file(self):
        import os
        dummy = "0123456789abcdef"
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                gui.render_guide_commands(
                    "COM5", "prod.keys", "save", 6, dummy)
                gui.guide_text("ja", "COM5", "prod.keys", "save",
                               6, dummy)
                self.assertEqual(os.listdir(tmp), [])
            finally:
                os.chdir(cwd)

    def test_empty_inputs_stay_placeholders(self):
        cmds = gui.render_guide_commands()
        self.assertNotIn("firmware", cmds)
        self.assertIn("--prod-keys '<PROD_KEYS_PATH>'",
                      cmds["cli_host"])
        self.assertIn("--world-dir '<WORLD_DIR>'", cmds["cli_host"])
        self.assertIn("--serial-port COMx", cmds["cli_host"])
        self.assertIn("--channel 6", cmds["cli_host"])
        self.assertIn("--nsa-id '<NSA_ID>'", cmds["cli_host"])
        self.assertEqual(cmds, gui.GUIDE_COMMANDS)

    def test_quote_escaping_and_bad_channel(self):
        cmds = gui.render_guide_commands(
            "COM3", r"C:\o'brien\prod.keys", "save", 3)
        self.assertIn(r"'C:\o''brien\prod.keys'", cmds["cli_host"])
        self.assertIn("--channel 6", cmds["cli_host"])

    def test_cli_guide_strings_both_languages(self):
        ja = gui.strings("ja")["guide_cli_body"]
        en = gui.strings("en")["guide_cli_body"]
        self.assertIn("NSA IDはコマンド例に反映されます", ja)
        self.assertIn("画面共有・スクリーンショット・コピー", ja)
        self.assertIn("ファイル保存されず", ja)
        self.assertIn("ログにも", ja)
        self.assertIn("reflected into the command example", en)
        self.assertIn("screen sharing, screenshots, and clipboard", en)
        self.assertIn("never saved to a file", en)
        self.assertIn("written to the log", en)


class RefreshLabelTest(unittest.TestCase):
    def test_japanese_label_is_saikenchutsu(self):
        self.assertEqual(gui.STRINGS["ja"]["refresh_ports"], "再検出")
        self.assertEqual(gui.STRINGS["en"]["refresh_ports"], "Refresh")
        for table in gui.STRINGS.values():
            for value in table.values():
                self.assertNotIn("再列挙", value)


def _info(device, vid=None, pid=None, description="",
          manufacturer="", product=""):
    return {"device": device, "vid": vid, "pid": pid,
            "description": description,
            "manufacturer": manufacturer, "product": product,
            "hwid": ""}


class AutoDetectPortTest(unittest.TestCase):
    def test_native_usb_wins(self):
        infos = [
            _info("COM3", 0x1A86, 0x55D3, "USB Serial Port"),
            _info("COM9", 0x303A, 0x1001, "USB Serial/JTAG"),
            _info("COM1"),
        ]
        picked, candidates = gui.pick_esp32_port(infos)
        self.assertEqual(picked, "COM9")
        self.assertEqual(candidates[0], "COM9")

    def test_single_uart_bridge_candidate(self):
        infos = [_info("COM4", 0x10C4, 0xEA60,
                       "CP210x USB to UART Bridge"),
                 _info("COM1")]
        picked, _ = gui.pick_esp32_port(infos)
        self.assertEqual(picked, "COM4")

    def test_description_hint_only(self):
        infos = [_info("COM7", description="ESP32-S3 DevKit")]
        picked, _ = gui.pick_esp32_port(infos)
        self.assertEqual(picked, "COM7")

    def test_tie_means_manual_selection(self):
        infos = [
            _info("COM3", 0x303A, 0x1001, "USB Serial/JTAG"),
            _info("COM9", 0x303A, 0x1001, "USB Serial/JTAG"),
        ]
        picked, candidates = gui.pick_esp32_port(infos)
        self.assertIsNone(picked)
        self.assertEqual(sorted(candidates), ["COM3", "COM9"])

    def test_no_candidate(self):
        picked, candidates = gui.pick_esp32_port(
            [_info("COM1"), _info("COM2", 0x046D, 0xC52B, "Mouse")])
        self.assertIsNone(picked)
        self.assertEqual(candidates, [])

    def test_autodetect_strings_both_languages(self):
        for lang in ("ja", "en"):
            table = gui.strings(lang)
            self.assertIn("{port}", table["port_autodetected"])
            self.assertIn("{ports}", table["port_candidates"])
            self.assertTrue(table["port_not_detected"].strip())


class FlashControllerTest(unittest.TestCase):
    def test_flash_success_states(self):
        logs, states = [], []
        controller = gui.FlashController(
            on_log=logs.append, on_state=states.append,
            flash_fn=lambda port, on_log: on_log(f"flash {port}")
            or True)
        controller.start("COM9")
        controller.join(timeout=5)
        self.assertFalse(controller.running)
        self.assertEqual(states, ["書き込み中", "停止"])
        self.assertEqual(gui.state_text("書き込み中", "en"),
                         "Flashing")

    def test_flash_failure_state(self):
        states = []
        controller = gui.FlashController(
            on_log=lambda text: None, on_state=states.append,
            flash_fn=lambda port, on_log: False)
        controller.start("COM9")
        controller.join(timeout=5)
        self.assertEqual(states, ["書き込み中", "エラー"])

    def test_flash_strings_both_languages(self):
        ja, en = gui.strings("ja"), gui.strings("en")
        self.assertEqual(ja["flash_firmware"], "ファームを書き込む")
        self.assertEqual(en["flash_firmware"], "Flash firmware")
        self.assertIn("BOOT", ja["flash_confirm_body"])
        self.assertIn("BOOT", en["flash_confirm_body"])
        self.assertNotIn("ESP-IDF", ja["flash_hint"])
        self.assertNotIn("ESP-IDF", en["flash_hint"])

    def test_guide_firmware_mentions_button_no_developer_idf(self):
        ja = gui.guide_text("ja")
        en = gui.guide_text("en")
        self.assertIn("ファームを書き込む", ja)
        self.assertNotIn("ESP-IDF不要", ja)
        self.assertNotIn("開発者向け", ja)
        self.assertNotIn("idf.py", ja)
        self.assertIn("Flash firmware", en)
        self.assertNotIn("no ESP-IDF", en)
        self.assertNotIn("For developers", en)
        self.assertNotIn("idf.py", en)

    def test_no_extract_firmware_ui(self):
        ja, en = gui.strings("ja"), gui.strings("en")
        for table in (ja, en):
            self.assertNotIn("extract_firmware", table)
            self.assertNotIn("extract_hint", table)
        self.assertNotIn("ボードからファームを保存", gui.guide_text("ja"))
        self.assertNotIn("Save firmware from board", gui.guide_text("en"))


class PortHintTest(unittest.TestCase):
    def test_port_hint_both_languages(self):
        ja = gui.strings("ja")["port_hint"]
        en = gui.strings("en")["port_hint"]
        self.assertIn("ネイティブUSB側のソケットに接続", ja)
        self.assertIn("UART側ではありません", ja)
        self.assertIn("native USB socket", en)
        self.assertIn("not the UART socket", en)

    def test_guide_wording_matches_port_hint(self):
        ja = gui.guide_text("ja")
        en = gui.guide_text("en")
        self.assertIn("ネイティブUSB側のソケットに接続", ja)
        self.assertIn("UART側ではありません", ja)
        self.assertIn("native USB socket (not the UART socket)", en)
        # Never suggest plugging into the other socket.
        self.assertNotIn("別のUSBソケット", ja)
        self.assertNotIn("other USB socket", en)


class GuideLinkTest(unittest.TestCase):
    def test_segments_reconstruct_all_guide_bodies(self):
        for lang in ("ja", "en"):
            for _title, body_key, _cmd in gui.GUIDE_SECTIONS:
                text = gui.STRINGS[lang][body_key]
                segments = gui.guide_link_segments(text)
                self.assertEqual(
                    "".join(seg for seg, _url in segments), text)
                for _seg, url in segments:
                    if url is not None:
                        self.assertTrue(url.startswith("https://"))

    def test_url_and_term_links(self):
        segments = gui.guide_link_segments(
            "Python: https://www.python.org/downloads/ / "
            "repo https://github.com/Belopode/bedROPldn / "
            "nxapi / ESP-IDF")
        links = dict((seg, url) for seg, url in segments if url)
        self.assertEqual(
            links["https://www.python.org/downloads/"],
            "https://www.python.org/downloads/")
        self.assertEqual(
            links["https://github.com/Belopode/bedROPldn"],
            "https://github.com/Belopode/bedROPldn")
        self.assertEqual(
            links["nxapi"],
            "https://gitlab.fancy.org.uk/samuel/nxapi")
        self.assertEqual(
            links["ESP-IDF"],
            "https://github.com/espressif/esp-idf")
        # A term inside a URL is not linked a second time.
        self.assertNotIn("bedROPldn", links)

    def test_guide_bodies_have_expected_links_both_languages(self):
        for lang in ("ja", "en"):
            urls = set()
            for _title, body_key, _cmd in gui.GUIDE_SECTIONS:
                for _seg, url in gui.guide_link_segments(
                        gui.STRINGS[lang][body_key]):
                    if url:
                        urls.add(url)
            for expected in (
                    "https://github.com/Belopode/bedROPldn",
                    "https://gitlab.fancy.org.uk/samuel/nxapi",
                    "https://github.com/falsidge/bedROP",
                    "https://github.com/kinnay/LDN"):
                self.assertIn(expected, urls)

    def test_open_guide_link_only_https(self):
        opened = []
        original = gui.webbrowser.open
        gui.webbrowser.open = lambda url: opened.append(url) or True
        try:
            self.assertTrue(gui.open_guide_link("https://example.com/"))
            self.assertFalse(gui.open_guide_link("file:///etc/passwd"))
            self.assertFalse(gui.open_guide_link("javascript:alert(1)"))
        finally:
            gui.webbrowser.open = original
        self.assertEqual(opened, ["https://example.com/"])


class GuideBodyHeightTest(unittest.TestCase):
    def test_height_estimate_sane_for_all_bodies(self):
        for lang in ("ja", "en"):
            for _title, body_key, _cmd in gui.GUIDE_SECTIONS:
                height = gui.guide_body_height(
                    gui.STRINGS[lang][body_key])
                self.assertGreaterEqual(height, 1)
                self.assertLessEqual(height, 32)
        self.assertEqual(gui.guide_body_height(""), 1)
        self.assertGreater(
            gui.guide_body_height("あ" * 500),
            gui.guide_body_height("あ" * 50))


class SettingsPersistenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.settings = base / "appdata" / "settings.json"
        self.prod_keys = base / "prod.keys"
        self.prod_keys.write_text("dummy", encoding="utf-8")
        self.world = base / "save"
        self.world.mkdir()

    def test_round_trip_restores_paths_and_channel(self):
        self.assertTrue(gui.save_gui_settings(
            str(self.prod_keys), str(self.world), 11,
            path=self.settings))
        loaded = gui.load_gui_settings(path=self.settings)
        self.assertEqual(loaded["prod_keys"], str(self.prod_keys))
        self.assertEqual(loaded["world_dir"], str(self.world))
        self.assertEqual(loaded["channel"], 11)

    def test_nsa_id_never_saved_or_restored(self):
        dummy = "0123456789abcdef"
        gui.save_gui_settings(str(self.prod_keys), str(self.world),
                              6, path=self.settings)
        text = self.settings.read_text(encoding="utf-8")
        self.assertNotIn(dummy, text)
        self.assertNotIn("nsa", text.lower())
        # Even a hand-edited file cannot smuggle an NSA ID back in.
        import json
        data = json.loads(text)
        data["nsa_id"] = dummy
        self.settings.write_text(json.dumps(data), encoding="utf-8")
        loaded = gui.load_gui_settings(path=self.settings)
        self.assertNotIn("nsa_id", loaded)
        self.assertNotIn(dummy, str(loaded.values()))

    def test_missing_paths_come_back_empty(self):
        gui.save_gui_settings(
            str(self.prod_keys) + ".gone",
            str(self.world) + "-gone", 6, path=self.settings)
        loaded = gui.load_gui_settings(path=self.settings)
        self.assertEqual(loaded["prod_keys"], "")
        self.assertEqual(loaded["world_dir"], "")
        # A directory is not a prod.keys file and vice versa.
        gui.save_gui_settings(str(self.world), str(self.prod_keys),
                              6, path=self.settings)
        loaded = gui.load_gui_settings(path=self.settings)
        self.assertEqual(loaded["prod_keys"], "")
        self.assertEqual(loaded["world_dir"], "")

    def test_missing_or_corrupt_file_defaults(self):
        defaults = {"prod_keys": "", "world_dir": "", "channel": 6,
                    "persist_dir": "", "persist_method": "offline",
                    "lang": ""}
        self.assertEqual(
            gui.load_gui_settings(path=self.settings), defaults)
        self.settings.parent.mkdir(parents=True)
        for bad in ("not json", "[1, 2]", '{"channel": 3}',
                    '{"prod_keys": 42, "world_dir": null}'):
            self.settings.write_text(bad, encoding="utf-8")
            self.assertEqual(
                gui.load_gui_settings(path=self.settings), defaults)

    def test_settings_path_under_app_data(self):
        from bedrop_host.resources import app_data_dir
        self.assertEqual(gui.settings_path(),
                         app_data_dir() / "settings.json")

    def test_hint_strings_both_languages(self):
        self.assertIn("次回起動時", gui.strings("ja")["paths_saved_hint"])
        self.assertIn("next launch",
                      gui.strings("en")["paths_saved_hint"])


class PersistGuiTest(unittest.TestCase):
    def test_persist_strings_and_guide_both_languages(self):
        ja = gui.guide_text("ja")
        en = gui.guide_text("en")
        for needle in ("常駐化", "kayvzXD", "bedropFS-kaihen",
                       "Awaiting payload", "9026",
                       "persist install: OK", "ブリック",
                       "BRICK_RISKS.md", "STATE IS UNSAFE",
                       "電源ボタン15秒長押し", "完走テストができていません",
                       "フレンドキャッシュ", "同梱しません",
                       "bedrop-offline", "bedrop1234",
                       "インターネットに繋がらない",
                       "0.2.0-bedrop", "オフラインAP開始",
                       "https://github.com/kayvzXD/bedropFS-kaihen"):
            self.assertIn(needle, ja)
        for needle in ("Persistence", "kayvzXD", "bedropFS-kaihen",
                       "Awaiting payload", "9026",
                       "persist install: OK", "bricking is possible",
                       "BRICK_RISKS.md", "STATE IS UNSAFE",
                       "holding the power button for 15 seconds",
                       "not been tested", "no cached friend",
                       "does not bundle", "bedrop-offline",
                       "bedrop1234", "no internet connection",
                       "0.2.0-bedrop", "Start offline AP",
                       "https://github.com/kayvzXD/bedropFS-kaihen"):
            self.assertIn(needle, en)
        for lang in ("ja", "en"):
            table = gui.strings(lang)
            for key in ("persist_title", "console_ip",
                        "persist_dir", "persist_install",
                        "persist_uninstall", "persist_method",
                        "persist_method_offline", "persist_method_lan",
                        "offline_ap_start", "offline_ap_stop",
                        "offline_hint",
                        "persist_confirm_body",
                        "persist_uninstall_confirm_body"):
                self.assertTrue(table[key].strip())
        self.assertIn("BRICK_RISKS.md",
                      gui.strings("ja")["persist_confirm_body"])
        self.assertIn("BRICK_RISKS.md",
                      gui.strings("en")["persist_confirm_body"])
        self.assertEqual(gui.state_text("常駐化中", "en"),
                         "Installing persistence")
        segments = gui.guide_link_segments("kayvzXD bedropFS-kaihen")
        self.assertEqual("".join(s for s, _ in segments),
                         "kayvzXD bedropFS-kaihen")
        self.assertTrue(all(
            url == "https://github.com/kayvzXD/bedropFS-kaihen"
            for _s, url in segments if url))

    def test_persist_controller_mock(self):
        logs, states = [], []

        def fake_persist(ip, folder, uninstall=False, log=None,
                         lang="ja"):
            log(f"sent to {ip} uninstall={uninstall} lang={lang}")
            return True

        controller = gui.PersistController(
            on_log=logs.append, on_state=states.append,
            persist_fn=fake_persist)
        controller.start("192.168.1.10", "folder", lang="en")
        controller.join(timeout=5)
        self.assertEqual(controller.state, "停止")
        self.assertEqual(states, ["常駐化中", "停止"])
        self.assertIn("192.168.1.10", logs[0])

    def test_persist_controller_error(self):
        from bedrop_host.persist import PersistError
        logs = []

        def failing(ip, folder, uninstall=False, log=None,
                    lang="ja"):
            raise PersistError("no runner")

        controller = gui.PersistController(
            on_log=logs.append, on_state=lambda s: None,
            persist_fn=failing)
        controller.start("192.168.1.10", "folder")
        controller.join(timeout=5)
        self.assertEqual(controller.state, "エラー")
        self.assertTrue(any("no runner" in line for line in logs))

    def test_persist_dir_settings_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            settings = base / "settings.json"
            persist_dir = base / "bedropFS-kaihen"
            persist_dir.mkdir()
            gui.save_gui_settings("", "", 6, path=settings,
                                  persist_dir=str(persist_dir),
                                  persist_method="lan")
            loaded = gui.load_gui_settings(path=settings)
            self.assertEqual(loaded["persist_dir"],
                             str(persist_dir))
            self.assertEqual(loaded["persist_method"], "lan")
            text = settings.read_text(encoding="utf-8")
            self.assertNotIn("console_ip", text)
            self.assertNotIn("nsa", text.lower())


class ProgressBarTest(unittest.TestCase):
    def test_parse_esptool_percent(self):
        self.assertEqual(
            gui.parse_esptool_percent(
                "Writing at 0x00010000... (42 %)"), 0.42)
        self.assertEqual(
            gui.parse_esptool_percent("Reading at 0x0... (100 %)"),
            1.0)
        self.assertIsNone(
            gui.parse_esptool_percent("Connecting........"))
        self.assertIsNone(gui.parse_esptool_percent("42% done"))

    def test_parse_host_step_and_fraction(self):
        self.assertEqual(gui.parse_host_step("[3/5] LDN"), (3, 5))
        self.assertIsNone(gui.parse_host_step("no step here"))
        self.assertIsNone(gui.host_step_fraction(1, 5))
        self.assertEqual(gui.host_step_fraction(2, 5), 0.25)
        self.assertEqual(gui.host_step_fraction(5, 5), 1.0)

    def test_flash_progress_events(self):
        events = []

        def fake_flash(port, on_log):
            on_log("Connecting........")
            on_log("Writing at 0x00000000... (10 %)")
            on_log("Writing at 0x00010000... (5 %)")  # trio restart
            on_log("Writing at 0x00080000... (80 %)")
            return True

        controller = gui.FlashController(
            on_log=lambda text: None, on_state=lambda s: None,
            flash_fn=fake_flash, on_progress=events.append)
        controller.start("COM9")
        controller.join(timeout=5)
        self.assertEqual(events[0], ("flashing", None, "running"))
        self.assertIn(("flashing", 0.10, "running"), events)
        # monotonic: the 5% restart does not move the bar back
        fractions = [f for _op, f, _st in events if f is not None]
        self.assertEqual(fractions, sorted(fractions))
        self.assertEqual(events[-1], ("flashing", 1.0, "done"))

    def test_flash_progress_error(self):
        events = []
        controller = gui.FlashController(
            on_log=lambda text: None, on_state=lambda s: None,
            flash_fn=lambda port, on_log: False,
            on_progress=events.append)
        controller.start("COM9")
        controller.join(timeout=5)
        self.assertEqual(events[-1], ("flashing", None, "error"))

    def test_host_progress_events(self):
        events = []

        def fake_run_host(args, deps):
            deps.print_fn("[1/5] BDS")
            deps.print_fn("[3/5] LDN")
            deps.print_fn("[5/5] hosting")
            return 0

        controller = gui.HostController(
            on_log=lambda text: None, on_state=lambda s: None,
            run_host_fn=fake_run_host, on_progress=events.append)
        controller.start(gui.build_args(
            "COM5", "prod.keys", "save", "0123456789abcdef", 6))
        controller.join(timeout=5)
        self.assertIn(("hosting", None, "running"), events)
        self.assertIn(("hosting", 0.5, "running"), events)
        self.assertEqual(events[-1], ("hosting", 1.0, "done"))

    def test_persist_progress_events(self):
        events = []
        controller = gui.PersistController(
            on_log=lambda text: None, on_state=lambda s: None,
            persist_fn=lambda *a, **k: True,
            on_progress=events.append)
        controller.start("192.168.1.10", "folder")
        controller.join(timeout=5)
        self.assertEqual(
            events,
            [("persist", None, "running"),
             ("persist", 1.0, "done")])

    def test_progress_strings_both_languages(self):
        for lang in ("ja", "en"):
            table = gui.strings(lang)
            for key in ("progress_idle", "progress_flashing",
                        "progress_hosting", "progress_persist",
                        "progress_offline", "progress_done",
                        "progress_error"):
                self.assertTrue(table[key].strip(), (lang, key))


class StartupLanguageTest(unittest.TestCase):
    def test_japanese_locale_starts_japanese(self):
        for name in ("ja_JP.UTF-8", "ja-JP", "Japanese_Japan.932",
                     "ja"):
            self.assertEqual(
                gui.detect_startup_language(name), "ja", name)

    def test_other_locale_starts_english(self):
        for name in ("en_US.UTF-8", "fr_FR", "C", "", None):
            self.assertEqual(
                gui.detect_startup_language(name), "en", name)

    def test_saved_language_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            gui.save_gui_settings("", "", 6, path=settings,
                                  lang="en")
            self.assertEqual(
                gui.load_gui_settings(path=settings)["lang"], "en")
            gui.save_gui_settings("", "", 6, path=settings,
                                  lang="xx")
            self.assertEqual(
                gui.load_gui_settings(path=settings)["lang"], "")

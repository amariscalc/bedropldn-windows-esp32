"""bedropFS-kaihen persistence (persist) install / uninstall sender.

The bedropFS-kaihen code itself is NOT bundled with this tool. The
user obtains it themselves (https://github.com/kayvzXD/bedropFS-kaihen)
and points the GUI at that folder; this module only validates the
prebuilt ``dist/persist/`` artifacts inside it and sends the
install / uninstall payload to the bedROP payload runner.

Protocol, as documented in the upstream ``tools/persist.mjs`` and
``PERSISTENCE.md`` (read as text; nothing upstream is executed or
copied here):

- The runner listens on TCP port 9026 while Minecraft shows
  "Awaiting payload".
- One connection: the PC sends the ASCII payload bytes
  (``dist/persist/install-payload.js`` or ``uninstall-payload.js``),
  half-closes its write side, then reads the console's output until
  the runner closes the connection.
- Success is the completion marker ``persist install: OK`` /
  ``persist uninstall: OK`` in that output. Lines starting with
  ``persist install failed: ``, ``persist uninstall failed: ``,
  ``Installation failed: `` or ``Error in payload: `` are failures.
- Upstream waits up to 180 s for the response; so do we.
- ``dist/persist/manifest.json`` must carry profile
  ``bedropfs-minecraft-1.26.62`` and the payload must be non-empty,
  ASCII, and below the runner limit of 500,000 bytes.

Anything beyond this (how the payload works on-console) is upstream's
domain and is not reimplemented or guessed at here.

Send methods: normal LAN (direct TCP to the runner) or ESP32
offline (firmware 0.2.0-bedrop): the ESP32 raises an isolated AP
(SSID ``bedrop-offline``, WPA2, DHCP, no NAT / no internet), the
console joins that SSID, and the payload is relayed PC -> USB ->
ESP32 -> console:9026, so the console never touches the internet
for the persistence send. LDN hosting and the offline AP are
mutually exclusive radio modes.
"""

from __future__ import annotations

import ipaddress
import json
import socket
from pathlib import Path

RUNNER_PORT = 9026
PERSIST_PROFILE = "bedropfs-minecraft-1.26.62"
MAX_LOADER_BYTES = 500_000
RESPONSE_TIMEOUT = 180.0
UPSTREAM_URL = "https://github.com/kayvzXD/bedropFS-kaihen"
BRICK_RISKS_URL = UPSTREAM_URL + "/blob/main/BRICK_RISKS.md"

INSTALL_PAYLOAD = "install-payload.js"
UNINSTALL_PAYLOAD = "uninstall-payload.js"
FAILURE_PREFIXES = (
    "persist install failed: ",
    "persist uninstall failed: ",
    "Installation failed: ",
    "Error in payload: ",
)

_MESSAGES = {
    "ja": {
        "err_ip": "コンソールIPアドレスを正しく入力してください"
                  "（例: 192.168.1.10）。Minecraft画面の"
                  "「Awaiting payload at <IP>:9026」のIPです。",
        "err_dir_missing": "bedropFS-kaihenフォルダを選択してください"
                           "（同梱しません。自分で取得したフォルダを"
                           "指定します）。取得先: " + UPSTREAM_URL,
        "err_dir_not_found": "bedropFS-kaihenフォルダが見つかりません: {path}",
        "err_artifacts": "指定フォルダにdist/persistの成果物"
                         "（manifest.jsonと{file}）が見つかりません。"
                         "bedropFS-kaihenを取得し直すか、フォルダの"
                         "指定を確認してください。取得先: "
                         + UPSTREAM_URL,
        "err_manifest": "dist/persist/manifest.jsonが読めないか、"
                        "profileが{profile}ではありません。"
                        "対応していない成果物の可能性があります。",
        "err_payload": "ペイロードが空・上限（500,000バイト）以上・"
                       "ASCIIでないのいずれかです。成果物を"
                       "取得し直してください。",
        "sending": "{label}ペイロードを{host}:{port}へ送信します"
                   "（{size}バイト）。Minecraftが「Awaiting payload」"
                   "表示であることを確認してください。",
        "install_label": "常駐化インストール",
        "uninstall_label": "常駐化解除",
        "err_connect": "runner（{host}:{port}）に接続できません。"
                       "Minecraftが「Awaiting payload」表示か、"
                       "IPアドレスと同一LANかを確認してください"
                       "（{detail}）。",
        "err_timeout": "runnerからの応答が時間内に終わりませんでした。"
                       "再試行する前にMinecraft画面の表示を確認"
                       "してください。",
        "err_no_marker": "完了マーカー（{marker}）がPCへ届きません"
                         "でした。再試行する前にMinecraft画面の表示を"
                         "確認してください。",
        "err_failed_line": "コンソール側で失敗が報告されました: {line}",
        "done_install": "常駐化をインストールしました。Minecraftを"
                        "通常終了して開き直し、Playを押すと"
                        "bedropfs + kaiHENが自動で進みます。"
                        "「=== HEN IS RUNNING ===」の後はMinecraftを"
                        "通常終了し、Rを押しながらゲームを2回開いて"
                        "ください。",
        "done_uninstall": "常駐化を解除しました。Minecraftを通常終了"
                          "して開き直すと、元の「Awaiting payload」"
                          "runnerに戻ります。",
        "offline_ap_started": "オフラインAPを開始しました。"
                              "Switch 2のWi-Fi設定でSSID「{ssid}」"
                              "（パスワード「{password}」）に接続"
                              "してください。このAPはインターネット"
                              "に繋がりません。接続後、Minecraftを"
                              "開いてPlayを押し、「Awaiting payload」"
                              "表示のIPを確認してください"
                              "（DHCP割当IPは自動入力されます）。",
        "offline_ap_stopped": "オフラインAPを停止しました。",
        "offline_sta_ip": "本体がオフラインAPに接続しました"
                          "（IP: {ip}）。コンソールIP欄へ自動"
                          "入力しました。",
        "err_offline_port": "ESP32のシリアルポートを選択して"
                            "ください（ネイティブUSB側）。",
        "err_offline_ap_not_running": "オフラインAPが開始されて"
                                      "いません。先に「オフラインAP"
                                      "開始」を押して、本体をSSID"
                                      "「{ssid}」に接続してください。",
        "err_offline_fw_old": "ESP32ファームウェアが古いため"
                              "オフライン送信に対応していません。"
                              "新しいファームウェア（0.2.0-bedrop）"
                              "を書き込み直してください。",
        "err_offline_status": "ESP32がエラーを返しました"
                              "（status={status}）。ポートと"
                              "ファームウェアを確認してください。",
        "err_offline_no_response": "ESP32から応答がありません。"
                                   "ポート（ネイティブUSB側）と"
                                   "ファームウェア（0.2.0-bedrop）"
                                   "を確認してください。",
        "err_offline_connect": "オフラインAP経由でrunner"
                               "（{host}:{port}）に接続できません。"
                               "本体がSSID「{ssid}」に接続済みか、"
                               "Minecraftが「Awaiting payload」表示"
                               "か、IPアドレスを確認してください。",
    },
    "en": {
        "err_ip": "Enter a valid console IP address "
                  "(e.g. 192.168.1.10) — the IP in Minecraft's "
                  "\"Awaiting payload at <IP>:9026\" line.",
        "err_dir_missing": "Select the bedropFS-kaihen folder "
                           "(not bundled; point this at the folder "
                           "you obtained yourself). Get it from: "
                           + UPSTREAM_URL,
        "err_dir_not_found": "bedropFS-kaihen folder not found: {path}",
        "err_artifacts": "No dist/persist artifacts (manifest.json "
                         "and {file}) in the selected folder. "
                         "Re-obtain bedropFS-kaihen or check the "
                         "folder selection. Get it from: "
                         + UPSTREAM_URL,
        "err_manifest": "dist/persist/manifest.json is unreadable "
                        "or its profile is not {profile}; the "
                        "artifacts may not be supported.",
        "err_payload": "The payload is empty, at/over the "
                       "500,000-byte runner limit, or not ASCII. "
                       "Re-obtain the artifacts.",
        "sending": "Sending the {label} payload to {host}:{port} "
                   "({size} bytes). Make sure Minecraft shows "
                   "\"Awaiting payload\".",
        "install_label": "persistence install",
        "uninstall_label": "persistence uninstall",
        "err_connect": "Could not reach the runner at "
                       "{host}:{port}. Check that Minecraft shows "
                       "\"Awaiting payload\", the IP address, and "
                       "that both are on the same LAN ({detail}).",
        "err_timeout": "The runner did not finish in time. Check "
                       "the Minecraft screen before retrying.",
        "err_no_marker": "No completion marker ({marker}) reached "
                         "the PC. Check the Minecraft screen "
                         "before retrying.",
        "err_failed_line": "The console reported a failure: {line}",
        "done_install": "Persistence installed. Close Minecraft "
                        "normally, reopen it and press Play: "
                        "bedropfs + kaiHEN now run automatically. "
                        "After \"=== HEN IS RUNNING ===\", close "
                        "Minecraft normally and hold R while "
                        "opening a game twice.",
        "done_uninstall": "Persistence removed. Close Minecraft "
                          "normally and reopen it; the original "
                          "\"Awaiting payload\" runner is restored.",
        "offline_ap_started": "Offline AP started. On the "
                              "Switch 2, join Wi-Fi SSID "
                              "\"{ssid}\" (password "
                              "\"{password}\"). This AP has no "
                              "internet connection. Then open "
                              "Minecraft, press Play, and check "
                              "the IP in the \"Awaiting payload\" "
                              "line (the DHCP-assigned IP is "
                              "filled in automatically).",
        "offline_ap_stopped": "Offline AP stopped.",
        "offline_sta_ip": "The console joined the offline AP "
                          "(IP: {ip}); filled into the Console "
                          "IP field.",
        "err_offline_port": "Select the ESP32 serial port "
                            "(native USB socket).",
        "err_offline_ap_not_running": "The offline AP is not "
                                      "running. Press \"Start "
                                      "offline AP\" first and join "
                                      "the console to SSID "
                                      "\"{ssid}\".",
        "err_offline_fw_old": "The ESP32 firmware is too old "
                              "for the offline send. Reflash the "
                              "new firmware (0.2.0-bedrop).",
        "err_offline_status": "The ESP32 returned an error "
                              "(status={status}). Check the port "
                              "and firmware.",
        "err_offline_no_response": "No response from the "
                                   "ESP32. Check the port (native "
                                   "USB socket) and firmware "
                                   "(0.2.0-bedrop).",
        "err_offline_connect": "Could not reach the runner at "
                               "{host}:{port} via the offline AP. "
                               "Check that the console joined "
                               "SSID \"{ssid}\", Minecraft shows "
                               "\"Awaiting payload\", and the IP "
                               "address.",
    },
}


def _msg(lang: str, key: str, **kwargs) -> str:
    table = _MESSAGES.get(lang, _MESSAGES["ja"])
    return table[key].format(**kwargs)


class PersistError(Exception):
    """User-facing persistence error (already localized)."""


def validate_console_ip(text: str, lang: str = "ja") -> str:
    """Return the normalized IP string or raise PersistError."""
    value = (text or "").strip()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        raise PersistError(_msg(lang, "err_ip")) from None


def find_artifact_dir(folder: str | Path) -> Path | None:
    """Locate dist/persist under folder (or folder itself).

    Accepts either the bedropFS-kaihen repository root (artifacts in
    ``dist/persist/``) or the ``dist/persist`` folder directly.
    Returns None when neither contains a manifest.json.
    """
    base = Path(folder)
    for candidate in (base / "dist" / "persist", base):
        if (candidate / "manifest.json").is_file():
            return candidate
    return None


def load_payload(folder: str | Path, uninstall: bool = False,
                 lang: str = "ja") -> bytes:
    """Validate the user-supplied artifacts and return payload bytes.

    Mirrors the upstream checks: manifest profile must match, the
    payload must be non-empty, ASCII, and below the runner limit.
    Raises PersistError with a remedy; never executes anything.
    """
    text = str(folder or "").strip()
    if not text:
        raise PersistError(_msg(lang, "err_dir_missing"))
    base = Path(text)
    if not base.is_dir():
        raise PersistError(
            _msg(lang, "err_dir_not_found", path=text))
    filename = UNINSTALL_PAYLOAD if uninstall else INSTALL_PAYLOAD
    artifact_dir = find_artifact_dir(base)
    if artifact_dir is None \
            or not (artifact_dir / filename).is_file():
        raise PersistError(
            _msg(lang, "err_artifacts", file=filename))
    try:
        manifest = json.loads(
            (artifact_dir / "manifest.json").read_text(
                encoding="utf-8"))
    except (OSError, ValueError):
        manifest = None
    if not isinstance(manifest, dict) \
            or manifest.get("profile") != PERSIST_PROFILE:
        raise PersistError(
            _msg(lang, "err_manifest", profile=PERSIST_PROFILE))
    try:
        payload = (artifact_dir / filename).read_bytes()
    except OSError:
        raise PersistError(
            _msg(lang, "err_artifacts", file=filename)) from None
    if not payload or len(payload) >= MAX_LOADER_BYTES \
            or any(byte > 0x7F for byte in payload):
        raise PersistError(_msg(lang, "err_payload"))
    return payload


def validate_persist_inputs(console_ip: str, folder: str,
                            uninstall: bool = False,
                            lang: str = "ja") -> list[str]:
    """Return user-facing validation errors ([] = OK)."""
    errors: list[str] = []
    try:
        validate_console_ip(console_ip, lang)
    except PersistError as exc:
        errors.append(str(exc))
    try:
        load_payload(folder, uninstall=uninstall, lang=lang)
    except PersistError as exc:
        errors.append(str(exc))
    return errors


def send_payload(host: str, payload: bytes, log,
                 port: int = RUNNER_PORT,
                 timeout: float = RESPONSE_TIMEOUT,
                 socket_factory=socket.create_connection,
                 lang: str = "ja") -> str:
    """Send payload to the runner; stream its output to log().

    Returns the full console output as text. Raises PersistError on
    connection failure or timeout (partial output is logged first).
    """
    try:
        sock = socket_factory((host, port), timeout=timeout)
    except OSError as exc:
        raise PersistError(_msg(
            lang, "err_connect", host=host, port=port,
            detail=exc)) from None
    chunks: list[bytes] = []
    pending = ""
    try:
        sock.settimeout(timeout)
        sock.sendall(payload)
        sock.shutdown(socket.SHUT_WR)
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
            pending += data.decode("utf-8", errors="replace")
            while "\n" in pending:
                line, pending = pending.split("\n", 1)
                if line.strip():
                    log(line.rstrip("\r"))
    except socket.timeout:
        if pending.strip():
            log(pending.rstrip("\r"))
        raise PersistError(_msg(lang, "err_timeout")) from None
    except OSError as exc:
        if pending.strip():
            log(pending.rstrip("\r"))
        raise PersistError(_msg(
            lang, "err_connect", host=host, port=port,
            detail=exc)) from None
    finally:
        try:
            sock.close()
        except Exception:
            pass
    if pending.strip():
        log(pending.rstrip("\r"))
    return b"".join(chunks).decode("utf-8", errors="replace")


def run_persist(console_ip: str, folder: str,
                uninstall: bool = False, log=print,
                port: int = RUNNER_PORT,
                timeout: float = RESPONSE_TIMEOUT,
                socket_factory=socket.create_connection,
                lang: str = "ja") -> bool:
    """Install or uninstall persistence; True on confirmed success.

    Raises PersistError with a localized, remedy-bearing message.
    """
    host = validate_console_ip(console_ip, lang)
    payload = load_payload(folder, uninstall=uninstall, lang=lang)
    label = _msg(lang, "uninstall_label" if uninstall
                 else "install_label")
    log(_msg(lang, "sending", label=label, host=host, port=port,
             size=len(payload)))
    output = send_payload(host, payload, log, port=port,
                          timeout=timeout,
                          socket_factory=socket_factory, lang=lang)
    for line in output.splitlines():
        if line.startswith(FAILURE_PREFIXES):
            raise PersistError(
                _msg(lang, "err_failed_line", line=line.strip()))
    marker = ("persist uninstall: OK" if uninstall
              else "persist install: OK")
    if marker not in output:
        raise PersistError(_msg(lang, "err_no_marker", marker=marker))
    log(_msg(lang, "done_uninstall" if uninstall else "done_install"))
    return True


# -- ESP32 offline send (firmware 0.2.0-bedrop) ---------------------

OFFLINE_SSID = "bedrop-offline"
OFFLINE_PASSWORD = "bedrop1234"
OFFLINE_AP_IP = "192.168.4.1"


class _EspTcpSocket:
    """Socket-shaped adapter over the ESP32 TCP relay.

    Lets send_payload() reuse the exact LAN flow (sendall,
    half-close, read to EOF) with the bytes travelling
    PC -> USB -> ESP32 -> offline AP -> console:9026.
    """

    def __init__(self, link, host: str, port: int, lang: str):
        self._link = link
        self._timeout = RESPONSE_TIMEOUT
        import ipaddress as _ip
        status = link.tcp_connect(
            _ip.ip_address(host).packed, port)
        if status != 0:
            raise PersistError(_msg(
                lang, "err_offline_connect", host=host, port=port,
                ssid=OFFLINE_SSID))

    def settimeout(self, timeout):
        self._timeout = timeout

    def sendall(self, data):
        self._link.tcp_send(data)

    def shutdown(self, how):
        status = self._link.tcp_shutdown_wr()
        if status != 0:
            raise OSError(f"tcp shutdown status={status}")

    def recv(self, size):
        chunk = self._link.recv_tcp(timeout=self._timeout)
        if chunk is None:
            raise socket.timeout()
        return chunk

    def close(self):
        try:
            self._link.tcp_close()
        except Exception:
            pass


class OfflinePersistSession:
    """Owns the ESP32 link while the offline AP is up.

    GUI-agnostic and testable: ``link_factory(port, on_log,
    on_sta_ip)`` must return an Esp32Link-shaped object. The AP
    stays up across install/uninstall sends until stop_ap().
    """

    def __init__(self, on_log=print, on_sta_ip=None,
                 link_factory=None):
        self._on_log = on_log
        self._on_sta_ip = on_sta_ip
        self._link_factory = link_factory or _default_link_factory
        self._link = None
        self.lang = "ja"

    @property
    def ap_running(self) -> bool:
        return self._link is not None

    def _handle_sta_ip(self, mac: bytes, ip: bytes) -> None:
        text = ".".join(str(b) for b in ip)
        self._on_log(_msg(self.lang, "offline_sta_ip", ip=text))
        if self._on_sta_ip is not None:
            self._on_sta_ip(text)

    def start_ap(self, serial_port: str, channel: int = 6,
                 lang: str = "ja") -> None:
        """Start the isolated AP; raises PersistError on failure."""
        self.lang = lang
        if self._link is not None:
            return
        port = (serial_port or "").strip()
        if not port:
            raise PersistError(_msg(lang, "err_offline_port"))
        from .esp_link import ESP_ERR_NOT_SUPPORTED
        link = self._link_factory(port, self._on_log,
                                  self._handle_sta_ip)
        try:
            import ipaddress as _ip
            status = link.offline_ap_start(
                channel, OFFLINE_SSID.encode(),
                OFFLINE_PASSWORD.encode(),
                _ip.ip_address(OFFLINE_AP_IP).packed)
        except TimeoutError:
            link.close()
            raise PersistError(
                _msg(lang, "err_offline_no_response")) from None
        except Exception as exc:
            link.close()
            raise PersistError(_msg(
                lang, "err_offline_status",
                status=f"{type(exc).__name__}: {exc}")) from None
        if status == ESP_ERR_NOT_SUPPORTED:
            link.close()
            raise PersistError(_msg(lang, "err_offline_fw_old"))
        if status != 0:
            link.close()
            raise PersistError(_msg(
                lang, "err_offline_status", status=status))
        self._link = link
        self._on_log(_msg(lang, "offline_ap_started",
                          ssid=OFFLINE_SSID,
                          password=OFFLINE_PASSWORD))

    def stop_ap(self, lang: str | None = None) -> None:
        if self._link is None:
            return
        lang = lang or self.lang
        try:
            self._link.offline_ap_stop()
        except Exception:
            pass
        try:
            self._link.close()
        except Exception:
            pass
        self._link = None
        self._on_log(_msg(lang, "offline_ap_stopped"))

    def run(self, console_ip: str, folder: str,
            uninstall: bool = False, log=None,
            lang: str = "ja") -> bool:
        """Install/uninstall via the offline AP (AP must be up)."""
        if self._link is None:
            raise PersistError(_msg(
                lang, "err_offline_ap_not_running",
                ssid=OFFLINE_SSID))
        link = self._link

        def factory(addr, timeout=None):
            host, port = addr
            return _EspTcpSocket(link, host, port, lang)

        return run_persist(
            console_ip, folder, uninstall=uninstall,
            log=log or self._on_log, socket_factory=factory,
            lang=lang)


def _default_link_factory(port, on_log, on_sta_ip):
    from .esp_link import Esp32Link, SerialTransport
    return Esp32Link(SerialTransport(port), on_log=on_log,
                     on_sta_ip=on_sta_ip)

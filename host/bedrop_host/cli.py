"""Command-line entry point.

Modes:
- --dry-run: validate inputs and print advertiseData only.
- --start-bds: start BDS, query its pong, print advertiseData, stop.
- --serial-port COMx (hosting): full flow -- prerequisite checks,
  BDS download/configure/start, RakNet pong, advertiseData, ESP32
  link, LDN session (advertisement + join auth), UDP relay to the
  local BDS, status display, and cleanup on Ctrl+C.

prod.keys contents and secret material are never logged. Secrets are
assembled in memory only (see secrets.py).
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .advertise import AdvertiseParams, build_advertise_data, parse_nsa_id
from .bds import BedrockServer, configure_bds, ensure_bds
from .constants import DEFAULT_BDS_VERSION, DEFAULT_PORT, format_mac
from .esp_link import Esp32Link, SerialTransport
from .raknet import ServerInfo, query_server_info
from .relay import UdpRelay
from .secrets import SecretsError, assemble_secrets
from .session import LdnSession


class CliError(RuntimeError):
    """User-facing error with a remedy hint."""


@dataclass
class HostDeps:
    """Injectable dependencies (tests substitute mocks)."""

    ensure_bds: Callable = ensure_bds
    configure_bds: Callable = configure_bds
    server_factory: Callable = BedrockServer
    query_info: Callable = query_server_info
    assemble_secrets: Callable = assemble_secrets
    transport_factory: Callable = SerialTransport
    link_factory: Callable = Esp32Link
    session_factory: Callable = LdnSession
    relay_factory: Callable = UdpRelay
    wait: Callable[[], None] = field(
        default_factory=lambda: (lambda: time.sleep(0.5)))
    print_fn: Callable[..., None] = print


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bedrop-host",
        description="Windows host for the ESP32-S3 bedROP LDN host (prototype)",
    )
    parser.add_argument("--nsa-id", required=True,
                        help="friend's NSA ID, 16 hex digits (user-supplied)")
    parser.add_argument("--prod-keys", required=True, type=Path,
                        help="path to your own Switch 1 prod.keys (never logged)")
    parser.add_argument("--world-dir", type=Path,
                        help="user-supplied world folder to install into BDS")
    parser.add_argument("--server-dir", type=Path, default=Path("server"),
                        help="BDS install directory (default: ./server)")
    parser.add_argument("--world-name", default="BedrockLDN World")
    parser.add_argument("--host-name", default="BedrockLDN")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--bds-version", default=DEFAULT_BDS_VERSION)
    parser.add_argument("--download-bds", action="store_true",
                        help="download the official Windows BDS zip if missing")
    parser.add_argument("--start-bds", action="store_true",
                        help="start BDS, query its pong, print advertiseData, stop")
    parser.add_argument("--dry-run", action="store_true",
                        help="validate inputs and print advertiseData only")
    parser.add_argument("--serial-port",
                        help="ESP32-S3 serial port (e.g. COM5); enables hosting")
    parser.add_argument("--channel", type=int, default=6, choices=(1, 6, 11),
                        help="2.4GHz Wi-Fi channel for the LDN AP (default: 6)")
    return parser


def _advertise(args, nsa_id: int, info: ServerInfo | None) -> bytes:
    version = info.version if info else "1.26.62"
    protocol = info.protocol if info else 2225
    guid = info.guid if info else "0"
    return build_advertise_data(AdvertiseParams(
        host_nsa_id=nsa_id,
        host_name=args.host_name,
        world_name=args.world_name,
        game_version=version,
        raknet_guid=guid,
        port=args.port,
        protocol_version=protocol,
    ))


def _check_prerequisites(args) -> int:
    """Validate NSA ID / prod.keys / world folder. Returns NSA ID."""
    try:
        nsa_id = parse_nsa_id(args.nsa_id)
    except ValueError:
        raise CliError(
            "NSA ID は16桁の16進数で指定してください"
            "（例: --nsa-id 0123456789abcdef）。取得方法は README 参照。"
        ) from None
    if not args.prod_keys.is_file():
        raise CliError(
            f"prod.keys が見つかりません: {args.prod_keys}\n"
            "自分の Switch 1 から用意した prod.keys のパスを指定してください。"
        )
    if args.world_dir is not None and not args.world_dir.is_dir():
        raise CliError(
            f"ワールドフォルダが見つかりません: {args.world_dir}\n"
            "bedROP / bedROPldn リリースから取得したワールドフォルダを"
            "指定してください。"
        )
    return nsa_id


def run_host(args, deps: HostDeps | None = None) -> int:
    """Full hosting flow. Returns process exit code."""
    deps = deps or HostDeps()
    out = deps.print_fn
    nsa_id = _check_prerequisites(args)
    if args.world_dir is None:
        raise CliError(
            "ホスティングには --world-dir が必要です"
            "（bedROP / bedROPldn リリースのワールドフォルダ）。")
    if not args.serial_port:
        raise CliError(
            "ホスティングには --serial-port が必要です"
            "（例: --serial-port COM5）。")

    # Secrets first: fail fast on missing prod.keys fields / ldn package
    # before downloading or starting anything.
    try:
        secrets_obj = deps.assemble_secrets(args.prod_keys)
    except SecretsError as exc:
        raise CliError(str(exc)) from None

    server = None
    link = None
    session = None
    relay = None
    try:
        out("[1/5] BDS を準備しています…")
        deps.ensure_bds(args.server_dir, version=args.bds_version)
        deps.configure_bds(args.server_dir, args.world_dir,
                           world_name=args.world_name, port=args.port)
        server = deps.server_factory(args.server_dir)
        server.start()
        _pump_bds_logs(server, out)
        try:
            info = deps.query_info(port=args.port,
                                   fallback_name=args.world_name)
        except TimeoutError:
            raise CliError(
                "BDS が応答しません（30秒待ちました）。"
                "BDS のログで「Server started.」まで進んでいるか、"
                f"ポート {args.port} が他のプロセスに使われていないか"
                "確認してください。なお TRANSPORT TYPE ERROR の"
                "表示は transport=raknet 時の既知の警告で、"
                "それ自体は異常ではありません。") from None
        out(f"      BDS ready: version={info.version} "
            f"protocol={info.protocol}")
        advertise = _advertise(args, nsa_id, info)

        out(f"[2/5] ESP32 に接続しています（{args.serial_port}）…")
        try:
            transport = deps.transport_factory(args.serial_port)
        except ImportError:
            raise CliError(
                "pyserial が未インストールです。"
                "`pip install pyserial` を実行してください。") from None
        except Exception as exc:
            raise CliError(
                f"シリアルポート {args.serial_port} を開けません: {exc}\n"
                "ESP32-S3 がネイティブUSB側で接続されているか、"
                "ポート番号が正しいか確認してください。") from None
        link = deps.link_factory(
            transport, on_log=lambda text: out(f"      [ESP32] {text}"))

        def on_joined(peer_ip: str, mac: bytes, name: str) -> None:
            out(f"      参加: {name or '(no name)'} "
                f"({format_mac(mac)}, {peer_ip})")

        def on_left(mac: bytes) -> None:
            out(f"      離脱: {format_mac(mac)}")

        out("[3/5] LDN セッションを開始しています…")
        session = deps.session_factory(
            link, secrets_obj, advertise,
            channel=args.channel,
            host_name=args.host_name.encode("utf-8")[:31],
            on_station_authenticated=on_joined,
            on_station_left=on_left,
        )
        session.attach()
        try:
            session.start()
        except TimeoutError:
            raise CliError(
                "ESP32 から応答がありません。ファームウェア "
                "(0.2.0-bedrop) が書き込まれているか確認してください。"
            ) from None

        out("[4/5] UDP 中継を開始しています…")
        status = link.udp_bind(args.port)
        if status != 0:
            raise CliError(f"ESP32 の UDP bind に失敗しました (status {status})")
        relay = deps.relay_factory(link, bds_port=args.port)
        relay.start()

        out("[5/5] ホスティング中。Switch 2 の Minecraft で "
            "Local Wireless を開き、ワールドに参加してください。")
        out("      終了は Ctrl+C。")
        while True:
            deps.wait()
    except KeyboardInterrupt:
        out("終了しています…")
        return 0
    finally:
        _cleanup(session, link, relay, server)


def _cleanup(session, link, relay, server) -> None:
    if relay is not None:
        try:
            relay.stop(close_link=False)
        except TypeError:
            relay.stop()
        except Exception:
            pass
    if session is not None and link is not None:
        for mac in list(getattr(session, "authed_macs", ())):
            try:
                link.deauth(mac)
            except Exception:
                pass
    if session is not None:
        try:
            session.stop()
        except Exception:
            pass
    if link is not None:
        try:
            link.udp_stop()
        except Exception:
            pass
        try:
            link.close()
        except Exception:
            pass
    if server is not None:
        try:
            server.stop()
        except Exception:
            pass


def _pump_bds_logs(server, out) -> None:
    proc = getattr(server, "_process", None)
    stream = getattr(proc, "stdout", None)
    if stream is None:
        return

    def pump() -> None:
        try:
            for line in stream:
                out(f"      [BDS] {line.rstrip()}")
        except Exception:
            pass

    threading.Thread(target=pump, name="bds-logs", daemon=True).start()


def main(argv: list[str] | None = None,
         deps: HostDeps | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    deps = deps or HostDeps()
    try:
        if args.serial_port and not args.dry_run and not args.start_bds:
            return run_host(args, deps)
        nsa_id = _check_prerequisites(args)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    server: BedrockServer | None = None
    try:
        if args.download_bds:
            deps.ensure_bds(args.server_dir, version=args.bds_version)
        if args.world_dir is not None:
            deps.configure_bds(
                args.server_dir, args.world_dir,
                world_name=args.world_name, port=args.port)
        info = None
        if args.start_bds:
            server = deps.server_factory(args.server_dir)
            server.start()
            info = deps.query_info(port=args.port,
                                   fallback_name=args.world_name)
            print(f"BDS ready: version={info.version} "
                  f"protocol={info.protocol} guid={info.guid}")
        advertise = _advertise(args, nsa_id, info)
        print(f"advertiseData: {len(advertise)} bytes")
        print(advertise.hex())
        if not args.start_bds and not args.dry_run:
            print("note: hosting needs --serial-port (see README).")
        return 0
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        if server is not None:
            server.stop()


if __name__ == "__main__":
    raise SystemExit(main())

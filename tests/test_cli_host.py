import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))

from bedrop_host.cli import CliError, HostDeps, main, run_host
from bedrop_host.raknet import ServerInfo
from bedrop_host.secrets import SecretsError


class FakeServer:
    def __init__(self, calls):
        self.calls = calls
        self._process = None

    def start(self):
        self.calls.append("bds_start")

    def stop(self):
        self.calls.append("bds_stop")


class FakeLink:
    def __init__(self, calls):
        self.calls = calls

    def udp_bind(self, port):
        self.calls.append(("udp_bind", port))
        return 0

    def udp_stop(self):
        self.calls.append("udp_stop")
        return 0

    def deauth(self, mac):
        self.calls.append(("deauth", mac))
        return 0

    def close(self):
        self.calls.append("link_close")


class FakeSession:
    def __init__(self, calls, link, secrets_obj, advertise, **kw):
        self.calls = calls
        self.kw = kw
        self.authed_macs = {bytes.fromhex("112233445566")}
        calls.append(("session_new", len(advertise), kw["channel"]))

    def attach(self):
        self.calls.append("attach")

    def start(self):
        self.calls.append("session_start")
        self.kw["on_station_authenticated"](
            "169.254.1.2", bytes.fromhex("112233445566"), "Kazuma")
        self.kw["on_station_left"](bytes.fromhex("112233445566"))

    def stop(self):
        self.calls.append("session_stop")


class FakeRelay:
    def __init__(self, calls, link, *, bds_port):
        self.calls = calls
        calls.append(("relay_new", bds_port))

    def start(self):
        self.calls.append("relay_start")

    def stop(self, *, close_link=True):
        self.calls.append(("relay_stop", close_link))


def make_deps(calls, *, wait=None, **overrides):
    deps = HostDeps(
        ensure_bds=lambda d, version: calls.append("ensure_bds"),
        configure_bds=lambda d, w, **kw: calls.append("configure_bds"),
        server_factory=lambda d: FakeServer(calls),
        query_info=lambda **kw: ServerInfo(
            guid="12345", protocol=2225, version="1.26.62", name="W"),
        assemble_secrets=lambda p: object(),
        transport_factory=lambda port: calls.append(("transport", port)),
        link_factory=lambda transport, on_log=None: FakeLink(calls),
        session_factory=lambda *a, **kw: FakeSession(calls, *a, **kw),
        relay_factory=lambda link, *, bds_port: FakeRelay(
            calls, link, bds_port=bds_port),
        wait=wait or (lambda: (_ for _ in ()).throw(KeyboardInterrupt)),
        print_fn=lambda *a: calls.append(("print", " ".join(map(str, a)))),
    )
    for key, value in overrides.items():
        setattr(deps, key, value)
    return deps


def make_args(tmp, **overrides):
    keys = Path(tmp) / "prod.keys"
    keys.write_text("dummy", encoding="utf-8")
    world = Path(tmp) / "world"
    world.mkdir(exist_ok=True)
    args = SimpleNamespace(
        nsa_id="0123456789abcdef", prod_keys=keys, world_dir=world,
        server_dir=Path(tmp) / "server", world_name="BedrockLDN World",
        host_name="BedrockLDN", port=19132, bds_version="1.26.62.1",
        download_bds=False, start_bds=False, dry_run=False,
        serial_port="COM5", channel=6,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


class HostFlowTest(unittest.TestCase):
    def test_full_flow_and_cleanup_order(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            code = run_host(make_args(tmp), make_deps(calls))
        self.assertEqual(code, 0)
        names = [c if isinstance(c, str) else c[0] for c in calls]
        for expected in ("ensure_bds", "configure_bds", "bds_start",
                         "transport", "session_new", "attach",
                         "session_start", "udp_bind", "relay_new",
                         "relay_start"):
            self.assertIn(expected, names)
        # Cleanup: relay -> deauth -> session -> udp_stop -> close -> BDS
        tail = [n for n in names if n in (
            "relay_stop", "deauth", "session_stop", "udp_stop",
            "link_close", "bds_stop")]
        self.assertEqual(tail, ["relay_stop", "deauth", "session_stop",
                                "udp_stop", "link_close", "bds_stop"])
        self.assertIn(("session_new", 240, 6), calls)
        printed = " ".join(c[1] for c in calls if c[0] == "print"
                           and isinstance(c, tuple))
        self.assertIn("参加: Kazuma", printed)
        self.assertIn("離脱:", printed)

    def test_missing_world_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(CliError):
                run_host(make_args(tmp, world_dir=None), make_deps([]))

    def test_missing_serial_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(CliError):
                run_host(make_args(tmp, serial_port=None), make_deps([]))

    def test_ldn_package_missing_fails_fast(self):
        calls = []

        def boom(path):
            raise SecretsError("the `ldn` package is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(CliError) as ctx:
                run_host(make_args(tmp),
                         make_deps(calls, assemble_secrets=boom))
        self.assertIn("ldn", str(ctx.exception))
        self.assertNotIn("ensure_bds", calls)  # nothing started

    def test_serial_open_failure(self):
        calls = []

        def boom(port):
            raise OSError("port busy")

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(CliError) as ctx:
                run_host(make_args(tmp),
                         make_deps(calls, transport_factory=boom))
        self.assertIn("COM5", str(ctx.exception))
        self.assertIn("bds_stop", calls)  # BDS cleaned up

    def test_bds_no_pong(self):
        calls = []

        def boom(**kw):
            raise TimeoutError

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(CliError):
                run_host(make_args(tmp), make_deps(calls, query_info=boom))
        self.assertIn("bds_stop", calls)

    def test_main_hosting_via_serial_port(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            args = make_args(tmp)
            code = main([
                "--nsa-id", args.nsa_id,
                "--prod-keys", str(args.prod_keys),
                "--world-dir", str(args.world_dir),
                "--server-dir", str(args.server_dir),
                "--serial-port", "COM5",
            ], deps=make_deps(calls))
        self.assertEqual(code, 0)
        self.assertIn("session_start", calls)

    def test_main_bad_nsa_id_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = make_args(tmp)
            code = main(["--nsa-id", "xyz",
                         "--prod-keys", str(args.prod_keys),
                         "--serial-port", "COM5"], deps=make_deps([]))
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()

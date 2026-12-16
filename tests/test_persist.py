"""Mock tests for the bedropFS-kaihen persistence sender.

No upstream code or payload is bundled or executed: artifacts are
synthetic files in a temp folder and the runner is a fake socket.
"""

import json
import socket
import tempfile
import unittest
from pathlib import Path

from bedrop_host.persist import (
    OFFLINE_PASSWORD, OFFLINE_SSID, PERSIST_PROFILE,
    OfflinePersistSession, PersistError, find_artifact_dir,
    load_payload, run_persist, validate_console_ip,
    validate_persist_inputs,
)


def make_artifacts(root: Path, profile=PERSIST_PROFILE,
                   install=b"// install\n", uninstall=b"// un\n"):
    artifact_dir = root / "dist" / "persist"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "manifest.json").write_text(
        json.dumps({"profile": profile}), encoding="utf-8")
    (artifact_dir / "install-payload.js").write_bytes(install)
    (artifact_dir / "uninstall-payload.js").write_bytes(uninstall)
    return artifact_dir


class FakeSocket:
    def __init__(self, response=b"persist install: OK\n"):
        self.response = response
        self.sent = b""
        self.shutdown_how = None
        self.closed = False

    def settimeout(self, timeout):
        self.timeout = timeout

    def sendall(self, data):
        self.sent += data

    def shutdown(self, how):
        self.shutdown_how = how

    def recv(self, size):
        data, self.response = self.response, b""
        return data

    def close(self):
        self.closed = True


class ValidateTests(unittest.TestCase):
    def test_ip_ok_and_bad(self):
        self.assertEqual(validate_console_ip(" 192.168.1.10 "),
                         "192.168.1.10")
        for bad in ("", "999.1.1.1", "switch.local", "192.168.1"):
            with self.assertRaises(PersistError):
                validate_console_ip(bad)

    def test_find_artifact_dir_root_and_direct(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifact_dir = make_artifacts(root)
            self.assertEqual(find_artifact_dir(root), artifact_dir)
            self.assertEqual(find_artifact_dir(artifact_dir),
                             artifact_dir)
            self.assertIsNone(find_artifact_dir(root / "nope"))

    def test_load_payload_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_artifacts(root)
            self.assertEqual(load_payload(root), b"// install\n")
            self.assertEqual(
                load_payload(root, uninstall=True), b"// un\n")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(PersistError):
                load_payload(tmp)  # no artifacts
            with self.assertRaises(PersistError):
                load_payload("")  # not selected
            with self.assertRaises(PersistError):
                load_payload(str(Path(tmp) / "missing"))
        with tempfile.TemporaryDirectory() as tmp:
            make_artifacts(Path(tmp), profile="other")
            with self.assertRaises(PersistError):
                load_payload(tmp)
        with tempfile.TemporaryDirectory() as tmp:
            make_artifacts(Path(tmp), install="日本語".encode())
            with self.assertRaises(PersistError):
                load_payload(tmp)  # non-ASCII
        with tempfile.TemporaryDirectory() as tmp:
            make_artifacts(Path(tmp), install=b"")
            with self.assertRaises(PersistError):
                load_payload(tmp)  # empty

    def test_validate_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_artifacts(Path(tmp))
            self.assertEqual(
                validate_persist_inputs("192.168.1.10", tmp), [])
            errors = validate_persist_inputs("bad", tmp, lang="en")
            self.assertEqual(len(errors), 1)
            self.assertIn("IP", errors[0])


class RunPersistTests(unittest.TestCase):
    def run_with(self, response, uninstall=False, lang="ja"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        make_artifacts(Path(tmp.name))
        fake = FakeSocket(response)
        logs = []
        result = run_persist(
            "192.168.1.10", tmp.name, uninstall=uninstall,
            log=logs.append,
            socket_factory=lambda addr, timeout=None: fake,
            lang=lang)
        return result, fake, logs

    def test_install_success(self):
        result, fake, logs = self.run_with(
            b"writing...\npersist install: OK\n")
        self.assertTrue(result)
        self.assertEqual(fake.sent, b"// install\n")
        self.assertEqual(fake.shutdown_how, socket.SHUT_WR)
        self.assertTrue(fake.closed)
        self.assertTrue(any("persist install: OK" in line
                            for line in logs))

    def test_uninstall_success_en(self):
        result, fake, logs = self.run_with(
            b"persist uninstall: OK\n", uninstall=True, lang="en")
        self.assertTrue(result)
        self.assertEqual(fake.sent, b"// un\n")
        self.assertTrue(any("Persistence removed" in line
                            for line in logs))

    def test_failure_line(self):
        with self.assertRaises(PersistError):
            self.run_with(b"persist install failed: boom\n")

    def test_no_marker(self):
        with self.assertRaises(PersistError):
            self.run_with(b"hello\n")

    def test_connect_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_artifacts(Path(tmp))

            def refuse(addr, timeout=None):
                raise ConnectionRefusedError("refused")

            with self.assertRaises(PersistError) as ctx:
                run_persist("192.168.1.10", tmp, log=lambda *_: None,
                            socket_factory=refuse)
            self.assertIn("Awaiting payload", str(ctx.exception))

    def test_timeout(self):
        class SlowSocket(FakeSocket):
            def recv(self, size):
                raise socket.timeout()

        with tempfile.TemporaryDirectory() as tmp:
            make_artifacts(Path(tmp))
            with self.assertRaises(PersistError):
                run_persist(
                    "192.168.1.10", tmp, log=lambda *_: None,
                    socket_factory=lambda addr, timeout=None:
                    SlowSocket())


class FakeLink:
    """Esp32Link-shaped fake for the offline session."""

    def __init__(self, ap_status=0, connect_status=0,
                 response=b"persist install: OK\n"):
        self.ap_status = ap_status
        self.connect_status = connect_status
        self.response = response
        self.calls = []
        self.sent = b""
        self.closed = False

    def offline_ap_start(self, channel, ssid, password, ap_ip):
        self.calls.append(("ap_start", channel, ssid, password,
                           ap_ip))
        return self.ap_status

    def offline_ap_stop(self):
        self.calls.append(("ap_stop",))
        return 0

    def tcp_connect(self, ip, port):
        self.calls.append(("connect", ip, port))
        return self.connect_status

    def tcp_send(self, data):
        self.sent += data

    def tcp_shutdown_wr(self):
        self.calls.append(("shutdown_wr",))
        return 0

    def recv_tcp(self, timeout=None):
        data, self.response = self.response, b""
        return data

    def tcp_close(self):
        self.calls.append(("tcp_close",))
        return 0

    def close(self):
        self.closed = True


class OfflineSessionTests(unittest.TestCase):
    def make_session(self, link, logs=None, sta_ips=None):
        return OfflinePersistSession(
            on_log=(logs.append if logs is not None
                    else lambda *_: None),
            on_sta_ip=(sta_ips.append if sta_ips is not None
                       else None),
            link_factory=lambda port, on_log, on_sta_ip: link)

    def test_start_send_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_artifacts(Path(tmp))
            link = FakeLink()
            logs = []
            session = self.make_session(link, logs)
            session.start_ap("COM9", channel=6)
            self.assertTrue(session.ap_running)
            self.assertEqual(
                link.calls[0],
                ("ap_start", 6, OFFLINE_SSID.encode(),
                 OFFLINE_PASSWORD.encode(),
                 bytes((192, 168, 4, 1))))
            self.assertTrue(any(OFFLINE_SSID in line
                                for line in logs))
            self.assertTrue(session.run("192.168.4.2", tmp))
            self.assertEqual(link.sent, b"// install\n")
            self.assertIn(("connect", bytes((192, 168, 4, 2)), 9026),
                          link.calls)
            session.stop_ap()
            self.assertFalse(session.ap_running)
            self.assertTrue(link.closed)

    def test_run_without_ap_errors(self):
        session = self.make_session(FakeLink())
        with self.assertRaises(PersistError):
            session.run("192.168.4.2", "/nonexistent")

    def test_old_firmware_rejected(self):
        from bedrop_host.esp_link import ESP_ERR_NOT_SUPPORTED
        link = FakeLink(ap_status=ESP_ERR_NOT_SUPPORTED)
        session = self.make_session(link)
        with self.assertRaises(PersistError) as ctx:
            session.start_ap("COM9")
        self.assertIn("0.2.0-bedrop", str(ctx.exception))
        self.assertTrue(link.closed)
        self.assertFalse(session.ap_running)

    def test_connect_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_artifacts(Path(tmp))
            session = self.make_session(
                FakeLink(connect_status=0x107))
            session.start_ap("COM9")
            with self.assertRaises(PersistError) as ctx:
                session.run("192.168.4.2", tmp)
            self.assertIn(OFFLINE_SSID, str(ctx.exception))

    def test_sta_ip_callback(self):
        sta_ips = []
        logs = []
        link = FakeLink()
        captured = {}

        def factory(port, on_log, on_sta_ip):
            captured["on_sta_ip"] = on_sta_ip
            return link

        session = OfflinePersistSession(
            on_log=logs.append, on_sta_ip=sta_ips.append,
            link_factory=factory)
        session.start_ap("COM9")
        captured["on_sta_ip"](bytes(6), bytes((192, 168, 4, 2)))
        self.assertEqual(sta_ips, ["192.168.4.2"])


if __name__ == "__main__":
    unittest.main()

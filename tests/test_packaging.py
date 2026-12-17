"""Exe (PyInstaller) form: resources, esptool dispatch, ldn fetch.

No real exe can be built in this environment; these tests pin the
frozen-mode behaviour by simulating sys.frozen / sys._MEIPASS /
sys.executable, plus the packaging files' key properties (ldn
excluded from the bundle, firmware datas, CI workflow shape).
"""

import hashlib
import io
import json
import sys
import tarfile
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from bedrop_host import entry, flash, resources, secrets

ROOT = Path(__file__).resolve().parents[1]

# Synthetic ldn package source (dummy constants, correct shapes).
FAKE_LDN_INIT = (
    'CHALLENGE_KEY = bytes.fromhex("' + "11" * 32 + '")\n'
    "class KeyDerivation:\n"
    "    def derive_advertise_key(self):\n"
    '        source = bytes.fromhex("' + "22" * 16 + '")\n'
    "    def derive_data_key(self):\n"
    '        source = bytes.fromhex("' + "33" * 16 + '")\n'
)


def _frozen(exe_path: Path, meipass: Path | None = None):
    """Context manager simulating a PyInstaller-frozen process."""
    patches = [
        mock.patch.object(sys, "frozen", True, create=True),
        mock.patch.object(sys, "executable", str(exe_path)),
    ]
    if meipass is not None:
        patches.append(
            mock.patch.object(sys, "_MEIPASS", str(meipass),
                              create=True))
    return _Stack(patches)


class _Stack:
    def __init__(self, patches):
        self.patches = patches

    def __enter__(self):
        for patch in self.patches:
            patch.start()
        return self

    def __exit__(self, *exc):
        for patch in reversed(self.patches):
            patch.stop()
        return False


class ResourcesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # resolve(): Windows runners hand out 8.3 short paths
        # (RUNNER~1) while exe_dir() resolves to the long form
        # (runneradmin); normalise so comparisons match.
        self.base = Path(self.tmp.name).resolve()
        self.exe_dir = self.base / "dist"
        self.meipass = self.base / "meipass"
        self.exe_dir.mkdir()
        self.meipass.mkdir()

    def test_not_frozen_from_source(self):
        self.assertFalse(resources.is_frozen())
        self.assertIsNone(resources.exe_dir())
        self.assertEqual(resources.firmware_bin_dirs(),
                         [ROOT / "firmware" / "bin"])

    def test_frozen_candidates_order(self):
        with _frozen(self.exe_dir / "bedrop-ldn-host.exe",
                     self.meipass):
            self.assertTrue(resources.is_frozen())
            self.assertEqual(resources.firmware_bin_dirs(), [
                self.exe_dir / "firmware" / "bin",
                self.meipass / "firmware" / "bin",
                ROOT / "firmware" / "bin",
            ])
            self.assertEqual(
                resources.writable_firmware_bin_dir(),
                self.exe_dir / "firmware" / "bin")

    def test_find_resource_prefers_exe_adjacent(self):
        for base in (self.exe_dir, self.meipass):
            target = base / "firmware" / "bin"
            target.mkdir(parents=True)
            (target / "fw.bin").write_bytes(b"x")
        with _frozen(self.exe_dir / "bedrop-ldn-host.exe",
                     self.meipass):
            found = resources.find_resource(
                "firmware", "bin", "fw.bin")
        self.assertEqual(found, self.exe_dir / "firmware" / "bin"
                         / "fw.bin")

    def test_app_data_dir_uses_localappdata(self):
        with mock.patch.dict(
                "os.environ",
                {"LOCALAPPDATA": str(self.base / "Local")}):
            self.assertEqual(
                resources.app_data_dir(),
                self.base / "Local" / resources.APP_NAME)


class FlashFrozenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # resolve(): see ResourcesTest (Windows 8.3 short paths).
        self.base = Path(self.tmp.name).resolve()
        self.exe_dir = self.base / "dist"
        self.meipass = self.base / "meipass"
        self.exe_dir.mkdir()
        self.meipass.mkdir()
        self.exe = self.exe_dir / "bedrop-ldn-host.exe"

    def test_images_found_in_meipass(self):
        bin_dir = self.meipass / "firmware" / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / flash.MERGED_IMAGE_NAME).write_bytes(
            flash.FIRMWARE_VERSION.encode())
        with _frozen(self.exe, self.meipass):
            images = flash.find_firmware_images()
        self.assertEqual([i.path for i in images],
                         [bin_dir / flash.MERGED_IMAGE_NAME])

    def test_exe_adjacent_images_win_over_bundle(self):
        for base in (self.exe_dir, self.meipass):
            bin_dir = base / "firmware" / "bin"
            bin_dir.mkdir(parents=True)
            (bin_dir / flash.MERGED_IMAGE_NAME).write_bytes(
            flash.FIRMWARE_VERSION.encode())
        with _frozen(self.exe, self.meipass):
            images = flash.find_firmware_images()
        self.assertEqual(
            images[0].path,
            self.exe_dir / "firmware" / "bin"
            / flash.MERGED_IMAGE_NAME)

    def test_esptool_prefix_uses_helper_exe(self):
        helper = self.exe_dir / resources.ESPTOOL_HELPER_NAME
        helper.write_bytes(b"")
        with _frozen(self.exe, self.meipass):
            self.assertEqual(
                flash.esptool_command_prefix(),
                [str(helper), resources.ESPTOOL_FLAG])
            cmd = flash.build_esptool_command(
                "COM9", [flash.FlashImage(Path("fw.bin"), 0x0)])
            self.assertEqual(cmd[:2], [str(helper),
                                       resources.ESPTOOL_FLAG])
            self.assertIn("write_flash", cmd)

    def test_esptool_prefix_falls_back_to_gui_exe(self):
        with _frozen(self.exe, self.meipass):
            self.assertEqual(
                flash.esptool_command_prefix(),
                [str(self.exe), resources.ESPTOOL_FLAG])

    def test_esptool_prefix_source_form(self):
        self.assertEqual(flash.esptool_command_prefix("python"),
                         ["python", "-m", "esptool"])
        self.assertEqual(flash.esptool_command_prefix()[1:],
                         ["-m", "esptool"])

    def test_install_esptool_refused_when_frozen(self):
        logs = []
        with _frozen(self.exe, self.meipass):
            ok = flash.install_esptool(
                logs.append,
                runner=lambda *a, **k: self.fail("pip must not run"))
        self.assertFalse(ok)
        self.assertTrue(any("同梱esptool" in line for line in logs))

    def test_extract_saves_next_to_exe(self):
        # firmware_bin_dir() is the save target: exe-adjacent, so a
        # saved image persists (never into _MEIPASS).
        with _frozen(self.exe, self.meipass):
            self.assertEqual(
                flash.firmware_bin_dir(),
                self.exe_dir / "firmware" / "bin")


class EntryTest(unittest.TestCase):
    def test_esptool_dispatch(self):
        calls = []
        fake = types.ModuleType("esptool")
        fake.main = lambda argv: calls.append(argv) or 0
        with mock.patch.dict(sys.modules, {"esptool": fake}):
            code = entry.main(
                [resources.ESPTOOL_FLAG, "--chip", "esp32s3",
                 "version"])
        self.assertEqual(code, 0)
        self.assertEqual(calls, [["--chip", "esp32s3", "version"]])

    def test_esptool_dispatch_system_exit(self):
        fake = types.ModuleType("esptool")

        def boom(argv):
            raise SystemExit(2)

        fake.main = boom
        with mock.patch.dict(sys.modules, {"esptool": fake}):
            self.assertEqual(
                entry.main([resources.ESPTOOL_FLAG, "version"]), 2)

    def test_self_test_needs_deps_and_firmware(self):
        # No serial/esptool in this environment: must fail (1),
        # not crash.
        with mock.patch.dict(sys.modules,
                             {"serial": None, "esptool": None}):
            self.assertEqual(entry.main(["--self-test"]), 1)


def _fake_wheel(init_source: str = FAKE_LDN_INIT) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("ldn/__init__.py", init_source)
        archive.writestr(
            "ldn-0.0.22.dist-info/licenses/LICENSE",
            "GNU GENERAL PUBLIC LICENSE (fake for tests)")
        archive.writestr("ldn-0.0.22.dist-info/METADATA",
                         "Name: ldn\n")
    return buffer.getvalue()


class _FakeResponse:
    def __init__(self, payload: bytes):
        self.payload = payload

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class LdnDownloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = Path(self.tmp.name) / "ldn" / "__init__.py"

    def _opener(self, wheel: bytes, sha256: str | None = None):
        metadata = {"urls": [{
            "packagetype": "bdist_wheel",
            "filename": "ldn-0.0.22-py3-none-any.whl",
            "url": "https://files.pythonhosted.org/fake/ldn.whl",
            "digests": {"sha256": sha256
                        or hashlib.sha256(wheel).hexdigest()},
        }]}

        def opener(request, timeout=None):
            url = request.full_url
            if url == secrets.LDN_PYPI_JSON_URL:
                return _FakeResponse(
                    json.dumps(metadata).encode("utf-8"))
            return _FakeResponse(wheel)

        return opener

    def test_download_caches_init_and_license(self):
        path = secrets.download_ldn_package_init(
            self.dest, opener=self._opener(_fake_wheel()))
        self.assertEqual(path, self.dest)
        self.assertEqual(self.dest.read_text(encoding="utf-8"),
                         FAKE_LDN_INIT)
        self.assertTrue(
            (self.dest.parent / "LICENSE.ldn").is_file())
        fields = secrets.extract_ldn_fields(ldn_init_path=path)
        self.assertEqual(fields["ldn_challenge_key"],
                         bytes.fromhex("11" * 32))

    def test_download_sdist_only_package(self):
        # Real ldn 0.0.22 on PyPI is sdist-only (no wheel).
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for name, data in (
                    ("ldn-0.0.22/ldn/__init__.py",
                     FAKE_LDN_INIT.encode("utf-8")),
                    ("ldn-0.0.22/LICENSE", b"GPL (fake)")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        payload = buffer.getvalue()
        metadata = {"urls": [{
            "packagetype": "sdist",
            "filename": "ldn-0.0.22.tar.gz",
            "url": "https://files.pythonhosted.org/fake/ldn.tar.gz",
            "digests": {
                "sha256": hashlib.sha256(payload).hexdigest()},
        }]}

        def opener(request, timeout=None):
            if request.full_url == secrets.LDN_PYPI_JSON_URL:
                return _FakeResponse(
                    json.dumps(metadata).encode("utf-8"))
            return _FakeResponse(payload)

        path = secrets.download_ldn_package_init(self.dest,
                                                 opener=opener)
        self.assertEqual(path.read_text(encoding="utf-8"),
                         FAKE_LDN_INIT)
        self.assertTrue((path.parent / "LICENSE.ldn").is_file())

    def test_download_sha_mismatch_caches_nothing(self):
        with self.assertRaises(secrets.SecretsError):
            secrets.download_ldn_package_init(
                self.dest,
                opener=self._opener(_fake_wheel(),
                                    sha256="00" * 32))
        self.assertFalse(self.dest.exists())

    def test_download_network_failure_guidance(self):
        def opener(request, timeout=None):
            raise OSError("no network")

        with self.assertRaises(secrets.SecretsError) as ctx:
            secrets.download_ldn_package_init(self.dest,
                                              opener=opener)
        self.assertIn("PyPI", str(ctx.exception))
        self.assertFalse(self.dest.exists())

    def test_extract_downloads_only_when_allowed(self):
        cached = Path(self.tmp.name) / "cached" / "__init__.py"
        cached.parent.mkdir(parents=True)
        cached.write_text(FAKE_LDN_INIT, encoding="utf-8")
        with mock.patch.object(secrets, "_find_ldn_package_init",
                               return_value=None), \
                mock.patch.object(
                    secrets, "download_ldn_package_init",
                    return_value=cached) as download:
            # Source form default: no download, clear error.
            with self.assertRaises(secrets.SecretsError):
                secrets.extract_ldn_fields()
            download.assert_not_called()
            # Exe form (allow_download): fetches, then parses.
            fields = secrets.extract_ldn_fields(
                allow_download=True)
            download.assert_called_once()
        self.assertEqual(fields["ldn_advertise_source"],
                         bytes.fromhex("22" * 16))

    def test_env_override_wins(self):
        init = Path(self.tmp.name) / "__init__.py"
        init.write_text(FAKE_LDN_INIT, encoding="utf-8")
        with mock.patch.dict(
                "os.environ",
                {secrets.LDN_INIT_ENV_VAR: str(init)}):
            self.assertEqual(secrets._find_ldn_package_init(), init)


class PackagingFilesTest(unittest.TestCase):
    def _read(self, *parts):
        return ROOT.joinpath(*parts).read_text(encoding="utf-8")

    def test_spec_excludes_ldn_and_bundles_rest(self):
        spec = self._read("packaging", "bedrop-ldn-host.spec")
        self.assertIn('excludes=["ldn"]', spec)
        self.assertIn("collect_all", spec)
        self.assertIn("esptool", spec)
        self.assertIn("firmware", spec)  # firmware/bin datas
        self.assertIn("console=False", spec)  # windowed GUI
        self.assertIn("bedrop-esptool-helper", spec)
        self.assertIn("console=True", spec)  # helper console

    def test_build_requirements_have_no_ldn(self):
        reqs = self._read("packaging", "requirements-build.txt")
        lines = [line.strip() for line in reqs.splitlines()
                 if line.strip() and not line.startswith("#")]
        self.assertTrue(any(l.startswith("PyInstaller")
                            for l in lines))
        self.assertTrue(any(l.startswith("pyserial")
                            for l in lines))
        self.assertTrue(any(l.startswith("esptool")
                            for l in lines))
        self.assertFalse(any(l.lower().startswith("ldn")
                             for l in lines))

    def test_build_bat_and_workflow(self):
        bat = self._read("packaging", "build-exe.bat")
        self.assertIn("PyInstaller", bat)
        self.assertIn("bedrop-ldn-host-windows.zip", bat)
        # Smoke tests must wait for the windowed exe to exit, or it
        # locks its own file during zipping (real-device failure).
        self.assertIn('start "" /wait', bat)
        self.assertIn("taskkill /im bedrop-ldn-host.exe", bat)
        self.assertIn(":wait_unlocked", bat)
        # Compress-Archive must surface failures as a real exit
        # code, retry, and never print Done on zip failure.
        self.assertIn("$ErrorActionPreference='Stop'", bat)
        self.assertIn("ZIP_OK", bat)
        self.assertLess(bat.index("if not defined ZIP_OK"),
                        bat.index("echo Done:"))
        workflow = self._read(".github", "workflows",
                              "build-exe.yml")
        self.assertIn("espressif/idf:v6.1.1", workflow)
        self.assertIn("merge_bin", workflow)
        self.assertIn("windows-latest", workflow)
        self.assertIn("bedrop-ldn-host.spec", workflow)
        self.assertIn("--self-test", workflow)
        self.assertIn("bedrop-ldn-host-windows.zip", workflow)


    def test_readmes_split_en_ja_with_helper_note(self):
        en = self._read("README.md")
        ja = self._read("README.ja.md")
        # Cross-links at the top of each file.
        self.assertIn("[日本語](README.ja.md)", en)
        self.assertIn("[English](README.md)", ja)
        # Helper exe necessity stated in both languages.
        self.assertIn("bedrop-esptool-helper.exe", en)
        self.assertIn("do not delete", en)
        self.assertIn("delete it and flashing no longer works", en)
        self.assertIn("bedrop-esptool-helper.exe", ja)
        self.assertIn("消さないでください", ja)
        self.assertIn("消すと書き込みができない", ja)
        # Distribution-form facts kept in both.
        for needle in ("display language to **English**",
                       "only the multi-language model",
                       "Japanese domestic model is",
                       "**not supported in this pre-release**",
                       "Japanese display language",
                       "Data Management -> Manage Save Data",
                       "worlds will also be deleted",
                       "bedrop-ldn-host.exe"):
            self.assertIn(needle, en)
        for needle in ("texts", "ja_JP", "languages.json"):
            self.assertNotIn(needle, en)
        for needle in ("表示言語を**英語**",
                       "多言語版のみ", "日本国内版は",
                       "**未対応**",
                       "データ管理→セーブデータの管理",
                       "ワールドも消える", "bedrop-ldn-host.exe"):
            self.assertIn(needle, ja)
        for needle in ("texts", "ja_JP", "languages.json"):
            self.assertNotIn(needle, ja)
        # Both READMEs ship in the exe distribution.
        spec = self._read("packaging", "bedrop-ldn-host.spec")
        self.assertIn('"README.ja.md"', spec)
        bat = self._read("packaging", "build-exe.bat")
        self.assertIn("README.ja.md", bat)
        workflow = self._read(".github", "workflows",
                              "build-exe.yml")
        self.assertIn("README.ja.md", workflow)

if __name__ == "__main__":
    unittest.main()

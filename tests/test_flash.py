import struct
import tempfile
import unittest
from pathlib import Path

from bedrop_host import flash


class FindImagesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin_dir = Path(self.tmp.name)

    def _touch(self, name):
        (self.bin_dir / name).write_bytes(
            flash.FIRMWARE_VERSION.encode())

    def test_empty_dir_no_images(self):
        self.assertEqual(flash.find_firmware_images(self.bin_dir), [])

    def test_merged_image_preferred(self):
        self._touch(flash.MERGED_IMAGE_NAME)
        self._touch("bootloader.bin")
        images = flash.find_firmware_images(self.bin_dir)
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0].offset, 0x0)
        self.assertEqual(images[0].path.name, flash.MERGED_IMAGE_NAME)

    def test_trio_images(self):
        for name in ("bootloader.bin", "partition-table.bin",
                     "bedrop_esp32_radio.bin"):
            self._touch(name)
        images = flash.find_firmware_images(self.bin_dir)
        self.assertEqual([i.offset for i in images],
                         [0x0, 0x8000, 0x10000])

    def test_stale_version_image_rejected(self):
        (self.bin_dir / flash.MERGED_IMAGE_NAME).write_bytes(
            b"0.1.0-bedrop")
        self.assertEqual(flash.find_firmware_images(self.bin_dir), [])

    def test_incomplete_trio_no_images(self):
        self._touch("bootloader.bin")
        self._touch("bedrop_esp32_radio.bin")
        self.assertEqual(flash.find_firmware_images(self.bin_dir), [])


class CommandTest(unittest.TestCase):
    def test_esptool_command(self):
        images = [flash.FlashImage(Path("fw.bin"), 0x0)]
        cmd = flash.build_esptool_command(" COM9 ", images,
                                          python="python")
        self.assertEqual(cmd[:6], ["python", "-m", "esptool",
                                   "--chip", "esp32s3", "--port"])
        self.assertIn("COM9", cmd)
        self.assertIn("write_flash", cmd)
        self.assertEqual(cmd[-2:], ["0x0", "fw.bin"])


class _FakeProc:
    def __init__(self, lines, returncode):
        self.stdout = iter(lines)
        self._returncode = returncode

    def wait(self):
        return self._returncode


class _Result:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FlashFirmwareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin_dir = Path(self.tmp.name)
        (self.bin_dir / flash.MERGED_IMAGE_NAME).write_bytes(
            flash.FIRMWARE_VERSION.encode())
        self.logs = []

    def test_no_port(self):
        self.assertFalse(flash.flash_firmware(
            "", self.logs.append, bin_dir=self.bin_dir))

    def test_no_binary_guidance(self):
        empty = self.bin_dir / "empty"
        empty.mkdir()
        self.assertFalse(flash.flash_firmware(
            "COM9", self.logs.append, bin_dir=empty))
        self.assertTrue(any(flash.MERGED_IMAGE_NAME in line
                            for line in self.logs))
        self.assertTrue(any("firmware/bin/README.md" in line
                            for line in self.logs))

    def test_flash_success_streams_log(self):
        calls = []

        def fake_popen(cmd, **kwargs):
            calls.append(cmd)
            return _FakeProc(["Writing at 0x00000000...",
                               "Hash of data verified."], 0)

        ok = flash.flash_firmware(
            "COM9", self.logs.append, bin_dir=self.bin_dir,
            popen=fake_popen,
            runner=lambda *a, **k: _Result(0))
        self.assertTrue(ok)
        self.assertIn("COM9", calls[0])
        self.assertTrue(any("書き込み完了" in line
                            for line in self.logs))
        self.assertTrue(any("BOOT" in line for line in self.logs))

    def test_flash_failure_boot_guidance(self):
        ok = flash.flash_firmware(
            "COM9", self.logs.append, bin_dir=self.bin_dir,
            popen=lambda cmd, **k: _FakeProc(["error"], 2),
            runner=lambda *a, **k: _Result(0))
        self.assertFalse(ok)
        self.assertTrue(any("BOOT" in line and "失敗" in line
                            for line in self.logs))

    def test_esptool_auto_install(self):
        runs = []

        def fake_runner(cmd, **kwargs):
            runs.append(cmd)
            if "version" in cmd:
                # missing until pip install has run
                installed = any("pip" in c for c in runs[:-1])
                return _Result(0 if installed else 1)
            return _Result(0)

        ok = flash.flash_firmware(
            "COM9", self.logs.append, bin_dir=self.bin_dir,
            popen=lambda cmd, **k: _FakeProc([], 0),
            runner=fake_runner)
        self.assertTrue(ok)
        self.assertTrue(any("pip" in cmd and "esptool" in cmd
                            for cmd in runs))
        self.assertTrue(any("インストール" in line
                            for line in self.logs))


def _partition_entry(ptype, subtype, offset, size, label):
    return struct.pack("<HBBII16sI", 0x50AA, ptype, subtype,
                       offset, size, label.encode(), 0)


def _partition_table(app_subtype=0x00, app_label="factory"):
    entries = b"".join([
        _partition_entry(0x01, 0x02, 0x9000, 0x6000, "nvs"),
        _partition_entry(0x01, 0x01, 0xF000, 0x1000, "phy_init"),
        _partition_entry(0x00, app_subtype, 0x10000, 0x100000,
                         app_label),
        # MD5 checksum entry, then erased-flash padding.
        struct.pack("<H", 0xEBEB) + b"\x00" * 30,
    ])
    return entries + b"\xff" * (0x1000 - len(entries))


def _flash_image(version=b"0.2.0-bedrop"):
    """Synthetic full readback: bootloader + table + NVS junk + app."""
    total = 0x10000 + 0x100000
    image = bytearray(b"\xff" * total)
    image[0] = 0xE9  # bootloader magic
    image[0x8000:0x9000] = _partition_table()
    # Board-specific NVS/phy_init content that must be scrubbed.
    image[0x9000:0x10000] = (b"WIFI-SECRET" * 0x1000)[:0x7000]
    image[0x10000] = 0xE9  # app magic
    image[0x10100:0x10100 + len(version)] = version
    image[0x11000:0x11234] = b"\x42" * 0x234  # app data tail
    return bytes(image)


class PartitionTableTest(unittest.TestCase):
    def test_factory_found(self):
        entries = flash.parse_partition_table(_partition_table())
        self.assertEqual([e.label for e in entries],
                         ["nvs", "phy_init", "factory"])
        app = flash.find_app_partition(entries)
        self.assertEqual((app.offset, app.size), (0x10000, 0x100000))

    def test_fallback_first_app_partition(self):
        entries = flash.parse_partition_table(
            _partition_table(app_subtype=0x10, app_label="ota_0"))
        app = flash.find_app_partition(entries)
        self.assertEqual(app.label, "ota_0")

    def test_garbage_refused(self):
        with self.assertRaises(ValueError):
            flash.parse_partition_table(b"\x00" * 0x1000)
        with self.assertRaises(ValueError):
            flash.parse_partition_table(b"\xff" * 0x1000)
        with self.assertRaises(ValueError):
            flash.parse_partition_table(b"short")

    def test_no_app_partition_refused(self):
        table = _partition_entry(0x01, 0x02, 0x9000, 0x6000, "nvs")
        table += b"\xff" * (0x1000 - len(table))
        entries = flash.parse_partition_table(table)
        with self.assertRaises(ValueError):
            flash.find_app_partition(entries)


class ReadCommandTest(unittest.TestCase):
    def test_esptool_read_command(self):
        cmd = flash.build_esptool_read_command(
            " COM9 ", 0x8000, 0x1000, Path("pt.bin"), python="python")
        self.assertEqual(cmd, ["python", "-m", "esptool",
                               "--chip", "esp32s3",
                               "--port", "COM9",
                               "--baud", "460800",
                               "read_flash",
                               "0x8000", "0x1000", "pt.bin"])


class ScrubTrimValidateTest(unittest.TestCase):
    def test_scrub_and_trim(self):
        image = flash.scrub_and_trim(_flash_image(), 0x10000)
        # NVS/phy_init region erased, partition table kept.
        self.assertEqual(image[0x9000:0x10000],
                         b"\xff" * 0x7000)
        self.assertNotIn(b"WIFI-SECRET", image)
        self.assertEqual(image[0x8000:0x9000], _partition_table())
        # App data ends at 0x11234 -> trimmed to 0x1000 boundary.
        self.assertEqual(len(image), 0x12000)
        self.assertGreaterEqual(len(image), 0x10000 + 0x1000)

    def test_validate_good_image(self):
        image = flash.scrub_and_trim(_flash_image(), 0x10000)
        self.assertEqual(
            flash.validate_extracted_image(image, 0x10000), [])

    def test_validate_bad_magic_and_missing_version(self):
        image = bytearray(flash.scrub_and_trim(_flash_image(),
                                               0x10000))
        image[0] = 0x00
        problems = flash.validate_extracted_image(bytes(image),
                                                  0x10000)
        self.assertTrue(any("bootloader" in p for p in problems))

        image = bytearray(flash.scrub_and_trim(_flash_image(),
                                               0x10000))
        image[0x10000] = 0x00
        problems = flash.validate_extracted_image(bytes(image),
                                                  0x10000)
        self.assertTrue(any("app magic" in p for p in problems))

        other = flash.scrub_and_trim(
            _flash_image(version=b"nx2-firmware"), 0x10000)
        problems = flash.validate_extracted_image(other, 0x10000)
        self.assertTrue(any("0.2.0-bedrop" in p for p in problems))


class ExtractFirmwareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin_dir = Path(self.tmp.name) / "bin"
        self.logs = []

    def _fake_popen(self, full_image, calls):
        def fake_popen(cmd, **kwargs):
            calls.append(cmd)
            offset, size, out = cmd[-3], cmd[-2], cmd[-1]
            start, length = int(offset, 16), int(size, 16)
            Path(out).write_bytes(full_image[start:start + length])
            return _FakeProc(["Reading..."], 0)
        return fake_popen

    def test_extract_success_saves_scrubbed_image(self):
        calls = []
        ok = flash.extract_firmware(
            "COM9", self.logs.append, bin_dir=self.bin_dir,
            popen=self._fake_popen(_flash_image(), calls),
            runner=lambda *a, **k: _Result(0))
        self.assertTrue(ok)
        # Partition table first, then the whole image from 0x0.
        self.assertEqual([c[-3] for c in calls], ["0x8000", "0x0"])
        saved = self.bin_dir / flash.MERGED_IMAGE_NAME
        self.assertTrue(saved.is_file())
        data = saved.read_bytes()
        self.assertEqual(len(data), 0x12000)
        self.assertNotIn(b"WIFI-SECRET", data)
        self.assertIn(b"0.2.0-bedrop", data)
        self.assertTrue(any("保存しました" in line
                            and str(len(data)) in line
                            for line in self.logs))
        # The flash button can now find it.
        images = flash.find_firmware_images(self.bin_dir)
        self.assertEqual([i.path for i in images], [saved])

    def test_extract_refuses_other_firmware(self):
        calls = []
        ok = flash.extract_firmware(
            "COM9", self.logs.append, bin_dir=self.bin_dir,
            popen=self._fake_popen(
                _flash_image(version=b"nx2-firmware"), calls),
            runner=lambda *a, **k: _Result(0))
        self.assertFalse(ok)
        self.assertFalse(
            (self.bin_dir / flash.MERGED_IMAGE_NAME).exists())
        self.assertTrue(any("保存はしませんでした" in line
                            and "refused" in line
                            for line in self.logs))

    def test_extract_refuses_garbage_partition_table(self):
        calls = []
        ok = flash.extract_firmware(
            "COM9", self.logs.append, bin_dir=self.bin_dir,
            popen=self._fake_popen(b"\x00" * 0x110000, calls),
            runner=lambda *a, **k: _Result(0))
        self.assertFalse(ok)
        self.assertEqual(len(calls), 1)  # stopped after table read
        self.assertFalse(
            (self.bin_dir / flash.MERGED_IMAGE_NAME).exists())

    def test_extract_no_port(self):
        self.assertFalse(flash.extract_firmware(
            "", self.logs.append, bin_dir=self.bin_dir))


if __name__ == "__main__":
    unittest.main()


class BundledFirmwareTest(unittest.TestCase):
    """Bundled image detection, version-checked.

    The 0.2.0-bedrop binary is not regenerated yet (no ESP-IDF in
    this environment), so the shipped 0.1.0 image must be rejected
    rather than flashed silently. Once the merged image is rebuilt
    it must be detected as before.
    """

    def test_bundled_merged_image_version_checked(self):
        bin_dir = (Path(__file__).resolve().parent.parent
                   / "firmware" / "bin")
        images = flash.find_firmware_images(bin_dir)
        merged = bin_dir / flash.MERGED_IMAGE_NAME
        if merged.is_file() and \
                flash.FIRMWARE_VERSION.encode() in \
                merged.read_bytes():
            self.assertEqual(len(images), 1)
            self.assertEqual(images[0].offset, 0x0)
            self.assertEqual(images[0].path.name,
                             flash.MERGED_IMAGE_NAME)
            data = merged.read_bytes()
            # bootloader ESP image magic at 0x0
            self.assertEqual(data[0], 0xE9)
            # partition table magic at 0x8000
            self.assertEqual(data[0x8000:0x8002], b"\xaa\x50")
            # app ESP image magic at 0x10000
            self.assertEqual(data[0x10000], 0xE9)
            self.assertIn(flash.FIRMWARE_VERSION.encode(), data)
            # NVS region (0x9000-0xf000) erased: no board secrets
            self.assertEqual(set(data[0x9000:0xF000]), {0xFF})
        else:
            self.assertEqual(images, [])

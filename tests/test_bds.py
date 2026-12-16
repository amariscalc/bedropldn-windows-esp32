import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))

from bedrop_host.bds import bds_download_url, configure_bds, render_server_properties


class DownloadUrlTest(unittest.TestCase):
    def test_windows_url(self):
        self.assertEqual(
            bds_download_url("1.26.62.1"),
            "https://www.minecraft.net/bedrockdedicatedserver/bin-win/"
            "bedrock-server-1.26.62.1.zip",
        )


class RenderPropertiesTest(unittest.TestCase):
    def test_required_keys_present(self):
        text = render_server_properties(world_name="My World", port=19132)
        for line in (
            "online-mode=false",
            "texturepack-required=true",
            "transport=raknet",
            "enable-lan-visibility=true",
            "server-name=My World",
            "level-name=My World",
            "server-port=19132",
            "max-players=8",
        ):
            self.assertIn(line, text)

    def test_existing_values_overridden_and_others_kept(self):
        existing = "# comment\nonline-mode=true\ngamemode=creative\n"
        text = render_server_properties(world_name="W", existing=existing)
        self.assertIn("# comment", text)
        self.assertIn("gamemode=creative", text)
        self.assertIn("online-mode=false", text)
        self.assertNotIn("online-mode=true", text)
        self.assertEqual(text.count("online-mode="), 1)


class ConfigureBdsTest(unittest.TestCase):
    def test_world_and_properties_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            world = root / "myworld"
            world.mkdir()
            (world / "level.dat").write_bytes(b"dummy")
            server_dir = root / "server"
            configure_bds(server_dir, world, world_name="My World")
            self.assertTrue((server_dir / "worlds" / "My World" / "level.dat").exists())
            props = (server_dir / "server.properties").read_text(encoding="utf-8")
            self.assertIn("level-name=My World", props)

    def test_missing_world_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                configure_bds(Path(tmp) / "server", Path(tmp) / "nope", world_name="W")


if __name__ == "__main__":
    unittest.main()

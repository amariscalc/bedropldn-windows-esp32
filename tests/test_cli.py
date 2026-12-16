import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))

from bedrop_host.cli import main


class CliTest(unittest.TestCase):
    def test_dry_run_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            keys = Path(tmp) / "prod.keys"
            keys.write_text("dummy-not-real-keys", encoding="utf-8")
            code = main([
                "--nsa-id", "0123456789abcdef",
                "--prod-keys", str(keys),
                "--dry-run",
            ])
            self.assertEqual(code, 0)

    def test_bad_nsa_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            keys = Path(tmp) / "prod.keys"
            keys.write_text("dummy", encoding="utf-8")
            code = main(["--nsa-id", "xyz", "--prod-keys", str(keys)])
            self.assertEqual(code, 2)

    def test_missing_prod_keys(self):
        code = main([
            "--nsa-id", "0123456789abcdef",
            "--prod-keys", "/nonexistent/prod.keys",
        ])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()

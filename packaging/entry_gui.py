"""PyInstaller entry script for bedrop-ldn-host.exe.

Kept outside the package so the spec has a plain script to freeze;
all dispatch logic lives in bedrop_host.entry (unit-tested).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))

from bedrop_host.entry import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())

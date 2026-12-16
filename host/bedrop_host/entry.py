"""Single entry point for the PyInstaller exe (and source runs).

The exe is windowed (no console), double-clicked to open the GUI.
Two hidden modes exist for the exe's own use:

- ``--internal-esptool ...``: run the bundled esptool. The flash /
  extract code re-invokes ``sys.executable`` with this flag because in
  exe form ``sys.executable`` is this exe, not a Python interpreter,
  so ``python -m esptool`` cannot work and pip-installing esptool is
  not an option either -- it is bundled at build time instead.
- ``--self-test``: import the bundled dependencies and check the
  firmware images are findable; exit code only (CI smoke test).

``--cli ...`` runs the CLI; note the windowed exe has no console, so
CLI use is really for the source form (``python -m bedrop_host``).
"""

from __future__ import annotations

import sys

from .resources import ESPTOOL_FLAG


def _run_esptool(argv: list[str]) -> int:
    try:
        from esptool import main as esptool_main
    except ImportError:
        return 1
    try:
        result = esptool_main(argv)
    except SystemExit as exc:  # esptool exits this way on errors
        return int(exc.code or 0) if isinstance(exc.code, int) else 1
    return int(result or 0)


def _self_test() -> int:
    """0 when bundled deps import and firmware images are findable."""
    try:
        import serial  # noqa: F401  (pyserial, bundled)
        from serial.tools import list_ports  # noqa: F401
        import esptool  # noqa: F401  (bundled)
    except ImportError:
        return 1
    from .flash import find_firmware_images

    return 0 if find_firmware_images() else 2


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == ESPTOOL_FLAG:
        return _run_esptool(args[1:])
    if args and args[0] == "--self-test":
        return _self_test()
    if args and args[0] == "--cli":
        from .cli import main as cli_main

        return cli_main(args[1:])
    from .gui import main as gui_main

    return gui_main()


if __name__ == "__main__":
    raise SystemExit(main())

"""LDN secret material handling.

What key derivation needs (see ldn_protocol.LdnKeyDerivation):

- master_key_00 / master_key_12, aes_kek_generation_source,
  aes_key_generation_source -- present in the user's prod.keys.
  Protocol 3 (Switch 2) selects master_key_12, protocol 1 selects
  master_key_00, following the reference LDN implementation
  (kinnay/LDN, GPL-3.0).
- ldn_advertise_source, ldn_data_source, ldn_challenge_key --
  NOT in prod.keys. These are fixed LDN constants. This tool does
  not embed them. Instead, extract_ldn_fields() reads them at
  runtime from the user's own installed `ldn` package
  (PyPI: ldn, kinnay/Yannik, GPL-3.0 -- the same package bedROPldn
  uses) by parsing its source with ast, without importing or
  executing it. If the package is not installed, the user is told
  to install it; nothing is guessed or bundled.

Secret values live in memory only: never logged, never written to
files, never shown in errors or repr.

Exe form: the PyInstaller build deliberately does NOT bundle the
`ldn` package (the spec excludes it), so the constants are not
redistributed inside the exe either. On first use the exe downloads
the `ldn` package from PyPI itself -- the same package the user would
`pip install` -- verifies its SHA-256 against the PyPI metadata,
caches only `ldn/__init__.py` (plus its license file) under the
per-user app-data folder, and AST-parses that. Later runs reuse the
cache offline. The source form keeps using the user's own installed
package and never downloads anything.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import io
import json
import os
import re
import tarfile
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .resources import app_data_dir, is_frozen

LDN_PYPI_JSON_URL = "https://pypi.org/pypi/ldn/json"
# Explicit override (also used by tests / offline preparation).
LDN_INIT_ENV_VAR = "BEDROP_LDN_INIT_PATH"

# Fields readable from prod.keys (name -> byte length).
PROD_KEYS_FIELDS = {
    "master_key_00": 16,
    "aes_kek_generation_source": 16,
    "aes_key_generation_source": 16,
}

# Optional prod.keys fields (protocol 3 master key).
OPTIONAL_PROD_KEYS_FIELDS = {
    "master_key_12": 16,
}

# Fixed LDN constants read from the user's installed ldn package.
EXTRACTED_FIELDS = {
    "ldn_advertise_source": 16,
    "ldn_data_source": 16,
    "ldn_challenge_key": 32,
}


class SecretsError(RuntimeError):
    pass


@dataclass
class LdnSecrets:
    """Complete secret material for LdnKeyDerivation (memory only)."""

    master_key_00: bytes = field(repr=False)
    aes_kek_generation_source: bytes = field(repr=False)
    aes_key_generation_source: bytes = field(repr=False)
    ldn_advertise_source: bytes = field(repr=False)
    ldn_data_source: bytes = field(repr=False)
    ldn_challenge_key: bytes = field(repr=False)
    master_key_12: bytes | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        sizes = {**PROD_KEYS_FIELDS, **EXTRACTED_FIELDS}
        for name, size in sizes.items():
            value = getattr(self, name)
            if not isinstance(value, (bytes, bytearray)) or len(value) != size:
                raise SecretsError(
                    f"secret field {name} must be {size} bytes")
            setattr(self, name, bytes(value))
        if self.master_key_12 is not None:
            if (not isinstance(self.master_key_12, (bytes, bytearray))
                    or len(self.master_key_12) != 16):
                raise SecretsError(
                    "secret field master_key_12 must be 16 bytes")
            self.master_key_12 = bytes(self.master_key_12)


def parse_prod_keys(text: str) -> dict[str, bytes]:
    """Parse the LDN-relevant fields out of prod.keys text.

    Required fields must be present; master_key_12 is read when
    present. Everything else is ignored. In memory only.
    """
    wanted = {**PROD_KEYS_FIELDS, **OPTIONAL_PROD_KEYS_FIELDS}
    found: dict[str, bytes] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        if name not in wanted:
            continue
        value = value.strip()
        try:
            raw = bytes.fromhex(value)
        except ValueError:
            raise SecretsError(
                f"prod.keys field {name} is not valid hex") from None
        if len(raw) != wanted[name]:
            raise SecretsError(
                f"prod.keys field {name} must be {wanted[name]} bytes")
        found[name] = raw
    missing = [n for n in PROD_KEYS_FIELDS if n not in found]
    if missing:
        raise SecretsError(
            "prod.keys is missing fields: " + ", ".join(missing))
    return found


def load_prod_keys_fields(path: Path) -> dict[str, bytes]:
    """Read prod.keys from the user-specified path (memory only)."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise SecretsError(f"cannot read prod.keys: {exc.strerror}") from None
    return parse_prod_keys(text)


def _hex_constant(node: ast.AST) -> bytes | None:
    """Return bytes for a bytes.fromhex("...") AST node, else None."""
    if not isinstance(node, ast.Call) or len(node.args) != 1:
        return None
    func = node.func
    if not (isinstance(func, ast.Attribute) and func.attr == "fromhex"):
        return None
    arg = node.args[0]
    if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
        return None
    try:
        return bytes.fromhex(arg.value)
    except ValueError:
        return None


def _strip_type_aliases(source: str) -> str:
    """Blank out PEP 695 ``type X = ...`` statements.

    ldn 0.0.22 uses type alias statements, which ast.parse rejects
    on Python < 3.12 (e.g. an ESP-IDF venv). The constants we need
    do not depend on them, so replace each logical line with
    ``pass`` at the same indentation and retry.
    """
    lines = source.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if re.match(r"(\s*)type\s+[A-Za-z_]\w*\s*(\[[^\]]*\])?\s*=", line):
            indent = re.match(r"\s*", line).group(0)
            depth = 0
            while i < len(lines):
                depth += lines[i].count("(") + lines[i].count("[") \
                    + lines[i].count("{")
                depth -= lines[i].count(")") + lines[i].count("]") \
                    + lines[i].count("}")
                i += 1
                if depth <= 0 and not lines[i - 1].rstrip().endswith("\\"):
                    break
            out.append(indent + "pass")
        else:
            out.append(line)
            i += 1
    return "\n".join(out) + "\n"


def _regex_extract(source: str) -> dict[str, bytes]:
    """Last-resort extraction when ast.parse fails entirely.

    Matches only the known constant shapes; values are validated
    by length by the caller. Nothing is executed.
    """
    fields: dict[str, bytes] = {}
    m = re.search(
        r"(?m)^CHALLENGE_KEY\s*=\s*bytes\.fromhex\(\s*"
        r"[\"']([0-9a-fA-F]+)[\"']\s*\)", source)
    if m:
        try:
            fields["ldn_challenge_key"] = bytes.fromhex(m.group(1))
        except ValueError:
            pass
    for method, field in (("derive_advertise_key", "ldn_advertise_source"),
                          ("derive_data_key", "ldn_data_source")):
        m = re.search(
            r"def\s+" + method + r"\b.*?source\s*=\s*bytes\.fromhex\(\s*"
            r"[\"']([0-9a-fA-F]+)[\"']\s*\)", source, re.S)
        if m:
            try:
                fields[field] = bytes.fromhex(m.group(1))
            except ValueError:
                pass
    return fields


def parse_ldn_package_source(source: str) -> dict[str, bytes]:
    """Extract the fixed LDN constants from ldn package source text.

    Pure AST parsing: the source is never imported or executed, and
    no constant values are embedded in this tool. Raises
    SecretsError if the expected structure is not found (e.g. a
    future ldn version reorganizes its code).
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        try:
            tree = ast.parse(_strip_type_aliases(source))
        except SyntaxError:
            fields = _regex_extract(source)
            for name, size in EXTRACTED_FIELDS.items():
                value = fields.get(name)
                if value is None or len(value) != size:
                    raise SecretsError(
                        "installed ldn package source is unparsable"
                    ) from None
            return fields

    challenge_key: bytes | None = None
    method_sources: dict[str, bytes] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "CHALLENGE_KEY":
                    challenge_key = _hex_constant(node.value)
        elif isinstance(node, ast.ClassDef) and node.name == "KeyDerivation":
            for item in node.body:
                if not isinstance(item, ast.FunctionDef):
                    continue
                if item.name not in ("derive_advertise_key",
                                     "derive_data_key"):
                    continue
                for sub in ast.walk(item):
                    if isinstance(sub, ast.Assign):
                        for target in sub.targets:
                            if (isinstance(target, ast.Name)
                                    and target.id == "source"):
                                value = _hex_constant(sub.value)
                                if value is not None:
                                    method_sources[item.name] = value
    fields: dict[str, bytes] = {}
    if challenge_key is not None:
        fields["ldn_challenge_key"] = challenge_key
    if "derive_advertise_key" in method_sources:
        fields["ldn_advertise_source"] = method_sources["derive_advertise_key"]
    if "derive_data_key" in method_sources:
        fields["ldn_data_source"] = method_sources["derive_data_key"]
    for name, size in EXTRACTED_FIELDS.items():
        value = fields.get(name)
        if value is None or len(value) != size:
            raise SecretsError(
                "could not read LDN constants from the installed ldn "
                "package (unexpected layout). Please report the ldn "
                "package version.")
    return fields


def ldn_cache_init_path() -> Path:
    """Where the exe form caches the downloaded ldn/__init__.py."""
    return app_data_dir() / "ldn" / "__init__.py"


def _find_ldn_package_init() -> Path | None:
    """Locate an ldn package __init__.py without importing it.

    Order: explicit env override, the user's installed package
    (source form), then the exe form's downloaded cache.
    """
    override = os.environ.get(LDN_INIT_ENV_VAR)
    if override and Path(override).is_file():
        return Path(override)
    try:
        spec = importlib.util.find_spec("ldn")
    except (ImportError, ValueError):
        spec = None
    if spec is not None and spec.origin:
        path = Path(spec.origin)
        if path.is_file():
            return path
    cached = ldn_cache_init_path()
    return cached if cached.is_file() else None


def _pick_ldn_distribution(metadata: dict) -> dict | None:
    """Choose a downloadable ldn distribution from PyPI metadata.

    ldn 0.0.22 ships sdist-only on PyPI (no wheel), so accept a
    pure-Python wheel when present and the .tar.gz sdist otherwise.
    Either way only ldn/__init__.py (+ license) is extracted; the
    package is never built, imported, or executed.
    """
    files = [f for f in metadata.get("urls", []) if f.get("url")]
    wheels = [f for f in files
              if f.get("packagetype") == "bdist_wheel"
              and str(f.get("filename", "")).endswith(".whl")]
    for wheel in wheels:
        if wheel["filename"].endswith("-py3-none-any.whl"):
            return wheel
    if wheels:
        return wheels[0]
    sdists = [f for f in files
              if f.get("packagetype") == "sdist"
              and str(f.get("filename", "")).endswith(
                  (".tar.gz", ".zip"))]
    return sdists[0] if sdists else None


def _read_ldn_members(payload: bytes,
                      filename: str) -> tuple[bytes, bytes | None]:
    """(ldn/__init__.py, license|None) from a wheel or sdist."""
    if filename.endswith(".whl") or filename.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = archive.namelist()
            init_name = next(
                (n for n in names
                 if n == "ldn/__init__.py"
                 or n.endswith("/ldn/__init__.py")), None)
            if init_name is None:
                raise SecretsError(
                    "downloaded ldn package has an unexpected "
                    "layout (no ldn/__init__.py); please report "
                    "the ldn package version.")
            license_name = next(
                (n for n in names
                 if ".dist-info/licenses/" in n
                 or n.rsplit("/", 1)[-1].upper().startswith(
                     "LICENSE")), None)
            return (archive.read(init_name),
                    archive.read(license_name)
                    if license_name else None)
    with tarfile.open(fileobj=io.BytesIO(payload),
                      mode="r:gz") as archive:
        members = {m.name: m for m in archive.getmembers()
                   if m.isfile()}
        init_name = next(
            (n for n in members
             if n == "ldn/__init__.py"
             or n.endswith("/ldn/__init__.py")), None)
        if init_name is None:
            raise SecretsError(
                "downloaded ldn package has an unexpected layout "
                "(no ldn/__init__.py); please report the ldn "
                "package version.")
        license_name = next(
            (n for n in members
             if n.rsplit("/", 1)[-1].upper().startswith("LICENSE")),
            None)

        def read(name: str) -> bytes:
            handle = archive.extractfile(members[name])
            if handle is None:
                raise SecretsError(
                    f"could not read {name} from the downloaded "
                    "ldn package.")
            return handle.read()

        return (read(init_name),
                read(license_name) if license_name else None)


def download_ldn_package_init(
        dest: Path | None = None, *,
        opener=urllib.request.urlopen) -> Path:
    """Fetch the ldn package from PyPI and cache ldn/__init__.py.

    Used only by the exe form (which bundles neither Python nor the
    ldn package). The download's SHA-256 is verified against the PyPI
    metadata when present. Only ``ldn/__init__.py`` and the package
    license file are kept; nothing is imported or executed.
    Raises SecretsError with a user-facing remedy on any failure.
    """
    dest = dest or ldn_cache_init_path()
    try:
        request = urllib.request.Request(
            LDN_PYPI_JSON_URL,
            headers={"User-Agent": "bedropldn-windows-esp32"})
        with opener(request, timeout=30) as response:
            metadata = json.loads(response.read().decode("utf-8"))
        dist = _pick_ldn_distribution(metadata)
        if dist is None:
            raise SecretsError(
                "could not find an ldn package on PyPI; please report "
                "this, or install the `ldn` package yourself and set "
                f"{LDN_INIT_ENV_VAR} to its __init__.py path.")
        request = urllib.request.Request(
            dist["url"],
            headers={"User-Agent": "bedropldn-windows-esp32"})
        with opener(request, timeout=60) as response:
            payload = response.read()
    except SecretsError:
        raise
    except Exception as exc:
        raise SecretsError(
            "could not download the `ldn` package from PyPI "
            f"({exc}). The exe form fetches it once on first use "
            "(it is not bundled); check the internet connection "
            "and try again.") from None
    expected = (dist.get("digests") or {}).get("sha256")
    if expected and hashlib.sha256(payload).hexdigest() != expected:
        raise SecretsError(
            "downloaded ldn package failed its SHA-256 check; "
            "nothing was cached. Try again later.")
    try:
        source, license_data = _read_ldn_members(
            payload, str(dist.get("filename", "")))
    except SecretsError:
        raise
    except Exception as exc:
        raise SecretsError(
            f"could not unpack the downloaded ldn package ({exc})."
        ) from None
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".py.tmp")
    tmp.write_bytes(source)
    tmp.replace(dest)
    if license_data is not None:
        (dest.parent / "LICENSE.ldn").write_bytes(license_data)
    return dest


def extract_ldn_fields(prod_keys_path: Path | None = None,
                       firmware_dump_path: Path | None = None,
                       *, ldn_init_path: Path | None = None,
                       allow_download: bool | None = None
                       ) -> dict[str, bytes]:
    """Read the fixed ldn_* constants from the user's ldn package.

    The constants are not in prod.keys and are not embedded in this
    tool. The user installs the GPL-3.0 `ldn` package themselves
    (pip install ldn, the same package bedROPldn uses); this reads
    its source file with ast only -- no import, no execution.
    In exe form (no Python / pip on the user's PC) the package is
    instead downloaded from PyPI once and cached -- see
    download_ldn_package_init(). allow_download defaults to that
    exe-only behaviour. prod_keys_path / firmware_dump_path are
    accepted for signature compatibility and unused.
    """
    path = ldn_init_path or _find_ldn_package_init()
    if path is None and (is_frozen() if allow_download is None
                         else allow_download):
        path = download_ldn_package_init()
    if path is None:
        raise SecretsError(
            "the `ldn` package is not installed. Install it with "
            "`pip install ldn` (GPL-3.0, kinnay/Yannik); this tool "
            "reads the fixed LDN constants from it at runtime and "
            "does not bundle them.")
    try:
        source = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise SecretsError(
            f"cannot read installed ldn package: {exc.strerror}") from None
    return parse_ldn_package_source(source)


def assemble_secrets(prod_keys_path: Path,
                     extracted: dict[str, bytes] | None = None,
                     *, ldn_init_path: Path | None = None) -> LdnSecrets:
    """Build complete LdnSecrets from prod.keys + ldn constants.

    When extracted is not supplied, the fixed constants are read
    from the user's installed ldn package (extract_ldn_fields).
    """
    fields = load_prod_keys_fields(prod_keys_path)
    if extracted is None:
        extracted = extract_ldn_fields(ldn_init_path=ldn_init_path)
    for name, size in EXTRACTED_FIELDS.items():
        value = extracted.get(name)
        if not isinstance(value, (bytes, bytearray)) or len(value) != size:
            raise SecretsError(
                f"extracted secret field {name} must be {size} bytes")
        fields[name] = bytes(value)
    return LdnSecrets(**fields)

"""Build and validate a runtime-only installable ZIP. No Python enters the package."""

import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

extension = Path(__file__).resolve().parents[2]
root = Path(os.environ.get("LNBITS_CORE_PATH") or extension.parents[2])
sys.path.insert(0, str(root))
os.environ["DEBUG"] = "false"
temp = TemporaryDirectory(prefix="lnbits-eightball-package-")
os.environ["LNBITS_DATA_FOLDER"] = temp.name
os.environ["LNBITS_DATABASE_URL"] = ""
os.environ["LNBITS_BACKEND_WALLET_CLASS"] = "FakeWallet"
config = json.loads((extension / "config.json").read_text())
module = extension / config["wasm"]["module"]
if not module.is_file():
    raise SystemExit("Build the component before packaging.")
archive = extension / "dist" / f'{config["id"]}-{config["version"]}.zip'
verify_only = sys.argv[1:] == ["--verify"]

# Include only runtime assets, even when CI has checked out core under .ci/.
files = {}
for path in [extension / name for name in ("config.json", "README.md", "LICENSE")] + [
    item
    for folder in ("static", "ui", "storage", "wasm")
    for item in (extension / folder).rglob("*")
    if item.is_file()
]:
    relative = path.relative_to(extension)
    if (
        extension not in path.resolve().parents
        or path.is_symlink()
        or any(part.startswith(".") for part in relative.parts)
        or path.suffix.lower() in {".py", ".pyc", ".pyo", ".so", ".pyd"}
    ):
        raise SystemExit(f"Forbidden file: {path}")
    files[f'{config["id"]}/{relative.as_posix()}'] = path

if not verify_only:
    for source in [
        *(extension / "dev/src").glob("*.js"),
        extension / "wasm/lnbits-extension.wit",
    ]:
        if source.stat().st_mtime_ns > module.stat().st_mtime_ns:
            raise SystemExit("Sources changed after the build. Run make build first.")
    archive.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as output:
        for name, path in sorted(files.items()):
            output.write(path, name)

with zipfile.ZipFile(archive) as package:
    if sorted(package.namelist()) != sorted(files):
        raise SystemExit("Unexpected or missing package contents.")
    for name, path in files.items():
        if (
            package.getinfo(name).file_size != path.stat().st_size
            or package.read(name) != path.read_bytes()
        ):
            raise SystemExit(f"Packaged file differs from source: {name}")


def validate_archive():
    # LNbits reads the isolated environment on import.
    from lnbits.core.models.extensions import InstallableExtension
    from lnbits.core.wasm_ext.wasm.config import parse_wasm_extension_config

    parse_wasm_extension_config(config["id"], config)
    InstallableExtension.validate_archive(
        SimpleNamespace(id=config["id"], zip_path=archive, meta=None), config
    )


validate_archive()
digest = hashlib.sha256(archive.read_bytes()).hexdigest()
checksum = archive.with_suffix(".zip.sha256")
expected = f"{digest}  {archive.name}\n"
if verify_only:
    if checksum.read_text() != expected:
        raise SystemExit("Archive checksum mismatch.")
else:
    checksum.write_text(expected)
print(f"Validated package: {archive} ({archive.stat().st_size} bytes)")

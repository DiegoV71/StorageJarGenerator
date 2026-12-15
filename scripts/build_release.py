"""Build the installable Storage Jar Generator ZIP from a checkout."""

import json
import re
from hashlib import sha256
from pathlib import Path
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
ADDIN = "StorageJarGenerator"
FILES = (
    f"{ADDIN}.py",
    f"{ADDIN}.manifest",
    "preview.py",
    "diagram.png",
    "LICENSE",
    "README.md",
)


def main():
    manifest = json.loads((ROOT / f"{ADDIN}.manifest").read_text(encoding="utf-8"))
    version = manifest["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise SystemExit("Set the manifest version to a stable X.Y.Z before packaging.")
    try:
        UUID(manifest["id"])
    except (KeyError, ValueError):
        raise SystemExit("Set a stable GUID in the Fusion manifest before packaging.") from None

    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    package = output / f"{ADDIN}-{version}.zip"
    with ZipFile(package, "w", ZIP_DEFLATED) as archive:
        for name in FILES:
            archive.write(ROOT / name, Path(ADDIN) / name)

    checksum = sha256(package.read_bytes()).hexdigest()
    package.with_suffix(".zip.sha256").write_text(f"{checksum}  {package.name}\n", encoding="ascii")
    print(package.name)


if __name__ == "__main__":
    main()

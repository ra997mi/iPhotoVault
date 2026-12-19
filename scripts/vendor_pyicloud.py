"""Copy icloudpd's iCloud client (pyicloud_ipd) and its helper package into app/vendor/.

The iCloud viewer reads the library with the same code icloudpd uses. The icloudpd pip
package ships only a frozen engine, so the source is taken from the release tag:

    git clone --depth 1 --branch v1.36.2 ^
        https://github.com/icloud-photos-downloader/icloud_photos_downloader.git build\\viewer-src
    python scripts\\vendor_pyicloud.py build\\viewer-src

Imports are rewritten to `app.vendor.*` so nothing clashes with the installed icloudpd.
Not copied: icloudpd's own program (base.py, autodelete.py - the only code that deletes in
iCloud) and pyicloud_ipd's command line tool.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "app" / "vendor"
SKIP = {"cmdline.py"}

PATHS_SHIM = '''"""clean_filename from icloudpd/paths.py (v1.36.2, MIT)."""


def clean_filename(filename: str) -> str:
    """Replaces invalid chars in filenames with '_'"""
    invalid = '<>:"/\\\\|?*\\0'
    result = filename

    for char in invalid:
        result = result.replace(char, "_")

    return result
'''


def rewrite(text: str) -> str:
    text = re.sub(r"\bfrom (foundation|pyicloud_ipd)\b", r"from app.vendor.\1", text)
    text = re.sub(r"\bimport (foundation|pyicloud_ipd)\b", r"import app.vendor.\1", text)
    return text.replace("from icloudpd.paths import clean_filename",
                        "from app.vendor.icloudpd_paths import clean_filename")


def main(src_root: str) -> None:
    src = Path(src_root)
    commit = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True,
                            text=True, check=True).stdout.strip()
    if DEST.exists():
        shutil.rmtree(DEST)
    for package in ("foundation", "pyicloud_ipd"):
        for f in (src / "src" / package).rglob("*"):
            if f.is_dir() or f.name in SKIP or f.suffix not in (".py", ".typed"):
                continue
            out = DEST / package / f.relative_to(src / "src" / package)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(rewrite(f.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
    (DEST / "icloudpd_paths.py").write_text(PATHS_SHIM, encoding="utf-8", newline="\n")
    (DEST / "__init__.py").write_text(
        f'"""Vendored from icloudpd v1.36.2 (commit {commit}), MIT licence: see LICENSE.\n'
        'Regenerate with scripts/vendor_pyicloud.py; do not edit by hand."""\n',
        encoding="utf-8", newline="\n")
    shutil.copyfile(src / "LICENSE.md", DEST / "LICENSE")
    print(f"vendored {commit} into {DEST}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "build" / "viewer-src"))

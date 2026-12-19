"""Remove files the build and tests leave in the source folder. Safe to run any time.

    python scripts\\clean.py            caches and build leftovers (default)
    python scripts\\clean.py --dist     also the built app and installers in dist\\
    python scripts\\clean.py --all      also .venv\\ and the viewer test setup (build\\viewer-spike\\)
    python scripts\\clean.py --dry-run  only show what would be removed

Rules: it only removes the fixed list of generated folders below, inside this project.
It never removes a file that git tracks; it lists other untracked files but leaves them alone.
Everything it removes is recreated by the build script, the tests or `pip install`.
Uses only the standard library, so any Python 3 can run it (Windows, Linux, macOS).
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_WALK = {".git", ".venv"}
WHOLE = {"build", "dist"}   # handled as whole folders, never searched for caches


def tracked_files() -> set[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        sys.exit("git is needed to make sure no tracked file is removed.")
    return {(ROOT / p).resolve() for p in out.decode("utf-8").split("\0") if p}


def size_of(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for dirpath, _, files in os.walk(path):
        for f in files:
            try:
                total += (Path(dirpath) / f).stat().st_size
            except OSError:
                pass
    return total


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def targets(dist: bool, everything: bool) -> list[Path]:
    found: list[Path] = []
    # Python caches anywhere in the project (not inside .venv, which pip manages)
    for dirpath, dirnames, _ in os.walk(ROOT):
        top = Path(dirpath) == ROOT
        dirnames[:] = [d for d in dirnames if d not in SKIP_WALK and not (top and d in WHOLE)
                       and not (Path(dirpath) / d).is_symlink()]
        for d in list(dirnames):
            if d in ("__pycache__", ".pytest_cache"):
                found.append(Path(dirpath) / d)
                dirnames.remove(d)
    build = ROOT / "build"
    if build.is_dir():
        for child in build.iterdir():
            if child.name == "viewer-spike" and not everything:
                continue    # the iCloud viewer test setup takes a while to recreate
            found.append(child)
    found += [p for p in (ROOT / "logs").glob("*.log")]
    if dist or everything:
        found.append(ROOT / "dist")
    if everything:
        found.append(ROOT / ".venv")
    return [p for p in found if p.exists()]


def contains_tracked(path: Path, tracked: set[Path]) -> bool:
    p = path.resolve()
    return p in tracked or any(p in t.parents for t in tracked)


def remove(path: Path) -> None:
    def make_writable(func, p, _exc):  # read-only files (e.g. a git clone's objects) on Windows
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if path.is_dir() and not path.is_symlink():
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=make_writable)
        else:
            shutil.rmtree(path, onerror=make_writable)
    else:
        path.unlink()


def untracked_others(tracked: set[Path]) -> list[str]:
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=normal"], cwd=ROOT,
                             capture_output=True, check=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    return [line[3:] for line in out.splitlines() if line.startswith("??")]


def main() -> int:
    ap = argparse.ArgumentParser(description="Remove generated files from the PhotoVault source folder.")
    ap.add_argument("--dist", action="store_true", help="also remove dist\\ (built app and installers)")
    ap.add_argument("--all", action="store_true", help="also remove .venv\\ and build\\viewer-spike\\")
    ap.add_argument("--dry-run", action="store_true", help="only show what would be removed")
    args = ap.parse_args()

    tracked = tracked_files()
    total, removed, failed = 0, 0, []
    caches = [0, 0]   # Python cache folders are reported as one line
    for path in targets(args.dist, args.all):
        if contains_tracked(path, tracked):
            print(f"  kept   {path.relative_to(ROOT)}  (contains files tracked by git)")
            continue
        size = size_of(path)
        rel = path.relative_to(ROOT)
        is_cache = path.name in ("__pycache__", ".pytest_cache")
        if not args.dry_run:
            try:
                remove(path)
                removed += 1
            except OSError as exc:
                failed.append(f"{rel}: {exc.strerror or exc}")
                continue
        total += size
        if is_cache:
            caches[0] += 1
            caches[1] += size
        else:
            print(f"  {'would remove' if args.dry_run else 'removed'}  {rel}  ({human(size)})")
    if caches[0]:
        print(f"  {'would remove' if args.dry_run else 'removed'}  {caches[0]} Python cache folder(s)"
              f"  ({human(caches[1])})")

    verb = "Would free" if args.dry_run else "Freed"
    print(f"\n{verb} {human(total)}." + ("" if args.dry_run else f" Removed {removed} item(s)."))
    for f in failed:
        print(f"  could not remove {f} (in use? close PhotoVault or the editor and run again)")
    others = untracked_others(tracked)
    if others:
        print("\nNot touched - untracked files you may want to look at:")
        for o in others:
            print(f"  {o}")
    if args.all and not args.dry_run:
        print("\nRecreate the environment with:  py -3.12 -m venv .venv && "
              ".venv\\Scripts\\python -m pip install -r requirements-dev.txt")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

"""Install-kind detection, JSON fetch and cancellable download for updates.

Pure Python plus requests. The only thing sent about the user is the
User-Agent ``iPhotoVault/<version>``.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Callable, Literal

import requests

from app import __version__

CHUNK_SIZE = 64 * 1024


class UpdateCheckError(Exception):
    """The release information could not be fetched or understood."""


class DownloadError(Exception):
    """The download did not complete."""


class DownloadCancelled(DownloadError):
    """The user cancelled the download."""


def install_kind(executable: Path | None = None,
                 frozen: bool | None = None) -> Literal["installed", "portable", "source"]:
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return "source"
    exe = Path(executable if executable is not None else sys.executable)
    if any(exe.parent.glob("unins*.exe")):          # Inno Setup's uninstaller
        return "installed"
    return "portable"


def _user_agent() -> str:
    return f"iPhotoVault/{__version__}"


def fetch_json(url: str, *, get=requests.get, timeout: float = 15) -> dict:
    headers = {"User-Agent": _user_agent(), "Accept": "application/vnd.github+json"}
    try:
        resp = get(url, timeout=timeout, headers=headers)
    except requests.Timeout as exc:
        raise UpdateCheckError("GitHub did not answer in time") from exc
    except requests.RequestException as exc:
        raise UpdateCheckError("Could not reach GitHub") from exc
    if resp.status_code != 200:
        raise UpdateCheckError(f"GitHub answered with status {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise UpdateCheckError("GitHub sent an answer that is not valid") from exc
    if not isinstance(data, dict):
        raise UpdateCheckError("GitHub sent an answer that is not valid")
    return data


def download(url: str, dest: Path, *, cancel: threading.Event,
             progress: Callable[[int, int], None], get=requests.get,
             timeout: float = 15) -> Path:
    dest = Path(dest)
    part = dest.with_suffix(dest.suffix + ".part")
    headers = {"User-Agent": _user_agent()}
    resp = None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            resp = get(url, stream=True, timeout=timeout, headers=headers)
            if resp.status_code != 200:
                raise DownloadError(f"The download failed (status {resp.status_code})")
            try:
                total = int(resp.headers.get("Content-Length", 0) or 0)
            except (TypeError, ValueError):
                total = 0
            done = 0
            with open(part, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                    if cancel.is_set():
                        raise DownloadCancelled("The download was cancelled")
                    if not chunk:
                        continue
                    fh.write(chunk)
                    done += len(chunk)
                    progress(done, total)
                    if cancel.is_set():
                        raise DownloadCancelled("The download was cancelled")
            if total and done != total:
                raise DownloadError("The download was interrupted")
            part.replace(dest)
        except DownloadError:
            raise
        except requests.RequestException as exc:
            raise DownloadError("The download was interrupted") from exc
        except OSError as exc:
            raise DownloadError("The download was interrupted") from exc
        return dest
    except BaseException:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        close = getattr(resp, "close", None)
        if close:
            close()

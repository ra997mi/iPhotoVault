"""Minimal Windows DPAPI wrapper (CryptProtectData / CryptUnprotectData) via ctypes.

Data is bound to the current Windows user account: another user, or the same
files copied to another PC, cannot decrypt it. Only usable on Windows.
"""

from __future__ import annotations

import sys

CRYPTPROTECT_UI_FORBIDDEN = 0x01


class DpapiError(OSError):
    pass


def is_available() -> bool:
    return sys.platform == "win32"


if sys.platform == "win32":  # pragma: no cover - exercised by Windows CI only
    import ctypes
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    def _to_blob(data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))
        return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _take(blob: _DataBlob) -> bytes:
        try:
            return ctypes.string_at(blob.pbData, blob.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))

    def protect(data: bytes, entropy: bytes = b"", description: str = "PhotoVault") -> bytes:
        if not data:
            raise ValueError("Refusing to protect empty data")
        in_blob, _keep1 = _to_blob(data)
        ent_blob, _keep2 = _to_blob(entropy) if entropy else (None, None)
        out = _DataBlob()
        ok = _crypt32.CryptProtectData(ctypes.byref(in_blob), description,
                                       ctypes.byref(ent_blob) if ent_blob else None,
                                       None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
        if not ok:
            raise DpapiError(ctypes.get_last_error(), "CryptProtectData failed")
        return _take(out)

    def unprotect(blob: bytes, entropy: bytes = b"") -> bytes:
        in_blob, _keep1 = _to_blob(blob)
        ent_blob, _keep2 = _to_blob(entropy) if entropy else (None, None)
        out = _DataBlob()
        ok = _crypt32.CryptUnprotectData(ctypes.byref(in_blob), None,
                                         ctypes.byref(ent_blob) if ent_blob else None,
                                         None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
        if not ok:
            raise DpapiError(ctypes.get_last_error(), "CryptUnprotectData failed")
        return _take(out)

else:

    def protect(data: bytes, entropy: bytes = b"", description: str = "PhotoVault") -> bytes:
        raise DpapiError("DPAPI is only available on Windows")

    def unprotect(blob: bytes, entropy: bytes = b"") -> bytes:
        raise DpapiError("DPAPI is only available on Windows")

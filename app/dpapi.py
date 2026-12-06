"""Windows DPAPI 字符串加解密（纯 ctypes，仅在当前 Windows 登录用户下可解密）。"""

from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes

_PREFIX = "dpapi:"
_ENTROPY = b"NcmRadioSessionV1"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _blob_from_bytes(data: bytes) -> tuple[_DATA_BLOB, ctypes.Array[ctypes.c_ubyte]]:
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return _DATA_BLOB(len(data), buf), buf


def _bytes_from_blob(blob: _DATA_BLOB) -> bytes:
    if not blob.cbData or not blob.pbData:
        return b""
    return ctypes.string_at(blob.pbData, blob.cbData)


def protect_text(plaintext: str) -> str:
    """使用 Windows DPAPI 加密字符串；非文本或空串直接返回。"""
    if not plaintext:
        return ""
    if sys.platform != "win32":
        return plaintext
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _in_buf = _blob_from_bytes(plaintext.encode("utf-8"))
    ent_blob, _ent_buf = _blob_from_bytes(_ENTROPY)
    out_blob = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "NcmRadio",
        ctypes.byref(ent_blob),
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptProtectData 失败: {ctypes.get_last_error()}")
    try:
        raw = _bytes_from_blob(out_blob)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)
    return _PREFIX + base64.b64encode(raw).decode("ascii")


def unprotect_text(value: str) -> str:
    """解密 `dpapi:` 前缀密文；若为历史明文则原样返回以兼容旧会话。"""
    if not value:
        return ""
    if not value.startswith(_PREFIX):
        return value
    if sys.platform != "win32":
        return ""
    raw = base64.b64decode(value[len(_PREFIX):])
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _in_buf = _blob_from_bytes(raw)
    ent_blob, _ent_buf = _blob_from_bytes(_ENTROPY)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptUnprotectData 失败: {ctypes.get_last_error()}")
    try:
        return _bytes_from_blob(out_blob).decode("utf-8")
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)

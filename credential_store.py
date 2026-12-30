"""Windows user protection for explicitly saved service credentials only."""
import base64
import ctypes
import os
from ctypes import wintypes


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(value, field, *, decrypt=False):
    if os.name != "nt":
        raise OSError("需要 Windows 用户数据保护。")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_void_p
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    ptr = ctypes.POINTER(_Blob)
    operation.argtypes = [ptr, ctypes.c_void_p, ptr, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ptr]
    operation.restype = wintypes.BOOL
    data = ctypes.create_string_buffer(value)
    context = ctypes.create_string_buffer(("cfzl.settings." + field).encode("ascii"))
    source = _Blob(len(value), ctypes.addressof(data))
    entropy = _Blob(len(context.raw), ctypes.addressof(context))
    result = _Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN, current user scope.
        if not operation(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1, ctypes.byref(result)):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(data, 0, len(data))
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            free(result.data)


def seal(field, secret):
    try:
        encoded = base64.b64encode(_dpapi(secret.encode("ascii"), field)).decode("ascii")
        if unseal(field, encoded) != secret:
            raise ValueError
        return encoded
    except (OSError, ValueError):
        raise ValueError("当前用户无法保护服务密钥，原设置未变。") from None


def unseal(field, encoded):
    return _dpapi(base64.b64decode(encoded, validate=True), field, decrypt=True).decode("ascii")

"""Windows Credential Manager storage for the local Cloudflare bridge token."""

import ctypes
import json
import os
from ctypes import wintypes
from typing import Dict, Optional


_TARGET_NAME = "App_Video:CloudflareBridge"
_ADMIN_TARGET_NAME = "App_Video:CloudflareLegacyAdmin"
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_USER = 1
_CRED_MAX_CREDENTIAL_BLOB_SIZE = 2560


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def is_available() -> bool:
    return os.name == "nt"


def _advapi32():
    if not is_available():
        raise OSError("Windows Credential Manager is available only on Windows")
    return ctypes.WinDLL("Advapi32.dll", use_last_error=True)


def _read_credentials(target_name: str) -> Optional[Dict[str, str]]:
    advapi32 = _advapi32()
    credential_ptr = ctypes.POINTER(_CREDENTIALW)()
    advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_CREDENTIALW))]
    advapi32.CredReadW.restype = wintypes.BOOL
    if not advapi32.CredReadW(target_name, _CRED_TYPE_GENERIC, 0, ctypes.byref(credential_ptr)):
        error_code = ctypes.get_last_error()
        if error_code == 1168:  # ERROR_NOT_FOUND
            return None
        raise ctypes.WinError(error_code)

    try:
        credential = credential_ptr.contents
        blob = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
        value = json.loads(blob.decode("utf-8"))
        if not isinstance(value, dict):
            return None
        worker_url = str(value.get("worker_url") or "").strip()
        api_token = str(value.get("api_token") or "").strip()
        if not api_token:
            return None
        return {"worker_url": worker_url, "api_token": api_token}
    finally:
        advapi32.CredFree.argtypes = [ctypes.c_void_p]
        advapi32.CredFree.restype = None
        advapi32.CredFree(credential_ptr)


def read_cloudflare_credentials() -> Optional[Dict[str, str]]:
    """Return the current Windows user's saved Worker URL and member token."""
    return _read_credentials(_TARGET_NAME)


def read_legacy_admin_credentials() -> Optional[Dict[str, str]]:
    """Read the separate, locally stored legacy administrator credential."""
    return _read_credentials(_ADMIN_TARGET_NAME)


def _save_credentials(worker_url: str, api_token: str, target_name: str, comment: str) -> None:
    if not api_token or not api_token.strip():
        raise ValueError("Cloudflare token is required")
    blob = json.dumps(
        {"worker_url": str(worker_url or "").strip(), "api_token": api_token.strip()},
        separators=(",", ":"),
    ).encode("utf-8")
    if len(blob) > _CRED_MAX_CREDENTIAL_BLOB_SIZE:
        raise ValueError("Cloudflare credential is too large for Windows Credential Manager")

    advapi32 = _advapi32()
    blob_buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    credential = _CREDENTIALW(
        Flags=0,
        Type=_CRED_TYPE_GENERIC,
        TargetName=target_name,
        Comment=comment,
        LastWritten=_FILETIME(0, 0),
        CredentialBlobSize=len(blob),
        CredentialBlob=ctypes.cast(blob_buffer, ctypes.POINTER(ctypes.c_ubyte)),
        Persist=_CRED_PERSIST_LOCAL_USER,
        AttributeCount=0,
        Attributes=None,
        TargetAlias=None,
        UserName="App_Video",
    )
    advapi32.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), wintypes.DWORD]
    advapi32.CredWriteW.restype = wintypes.BOOL
    if not advapi32.CredWriteW(ctypes.byref(credential), 0):
        raise ctypes.WinError(ctypes.get_last_error())


def save_cloudflare_credentials(worker_url: str, api_token: str) -> None:
    """Save a per-Windows-user member credential without writing app files."""
    _save_credentials(worker_url, api_token, _TARGET_NAME, "App_Video Cloudflare Worker connection")


def save_legacy_admin_credentials(worker_url: str, api_token: str) -> None:
    """Save the admin token in a separate Windows Credential Manager entry."""
    _save_credentials(worker_url, api_token, _ADMIN_TARGET_NAME, "App_Video Cloudflare Legacy Admin")


def _delete_credentials(target_name: str) -> bool:
    advapi32 = _advapi32()
    advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi32.CredDeleteW.restype = wintypes.BOOL
    if advapi32.CredDeleteW(target_name, _CRED_TYPE_GENERIC, 0):
        return True
    error_code = ctypes.get_last_error()
    if error_code == 1168:  # ERROR_NOT_FOUND
        return False
    raise ctypes.WinError(error_code)


def delete_cloudflare_credentials() -> bool:
    """Delete the current Windows user's member credential if present."""
    return _delete_credentials(_TARGET_NAME)


def delete_legacy_admin_credentials() -> bool:
    """Delete only the locally stored administrator credential if present."""
    return _delete_credentials(_ADMIN_TARGET_NAME)

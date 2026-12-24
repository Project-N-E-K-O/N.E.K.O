# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Inspect Windows file metadata and sharing permissions without reading the data stream."""

import ctypes
import functools
from pathlib import Path
from typing import Any


class _FileBasicInfo(ctypes.Structure):
    _fields_ = [
        ("CreationTime", ctypes.c_longlong),
        ("LastAccessTime", ctypes.c_longlong),
        ("LastWriteTime", ctypes.c_longlong),
        ("ChangeTime", ctypes.c_longlong),
        ("FileAttributes", ctypes.c_ulong),
    ]


@functools.lru_cache(maxsize=1)
def _windows_file_info_api() -> Any:
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel32.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


_BACKSLASH = chr(92)


def _windows_extended_path(path: Path) -> str:
    raw = str(path)
    extended_prefix = _BACKSLASH * 2 + "?" + _BACKSLASH
    if raw.startswith(extended_prefix):
        return raw
    if raw.startswith(_BACKSLASH * 2):
        return extended_prefix + "UNC" + _BACKSLASH + raw[2:]
    return extended_prefix + raw


def _open_windows_path(kernel32, path: Path, access: int) -> int:
    handle = kernel32.CreateFileW(
        _windows_extended_path(path.absolute()),
        access,
        0x0001 | 0x0002 | 0x0004,  # share read, write and delete
        None,
        3,  # OPEN_EXISTING
        0x02000000 | 0x00200000,  # BACKUP_SEMANTICS (directories), OPEN_REPARSE_POINT
        None,
    )
    if handle is None or handle == ctypes.c_void_p(-1).value:
        error = ctypes.WinError(ctypes.get_last_error())
        error.filename = str(path)
        raise error
    return handle


def check_windows_delete_access(path: Path) -> None:
    """Probe whether existing handles allow a move. Never mark the file for deletion."""
    kernel32 = _windows_file_info_api()
    handle = _open_windows_path(kernel32, path, 0x00010000)  # DELETE access
    kernel32.CloseHandle(handle)


def windows_file_id(path: Path) -> bytes | None:
    """Return the volume serial and 128-bit file ID when the volume supports them."""
    kernel32 = _windows_file_info_api()
    handle = _open_windows_path(kernel32, path, 0x0080)  # FILE_READ_ATTRIBUTES
    try:
        info = ctypes.create_string_buffer(8 + 16)  # FILE_ID_INFO
        if not kernel32.GetFileInformationByHandleEx(handle, 18, info, ctypes.sizeof(info)):  # FileIdInfo
            return None
        return info.raw if any(info.raw[8:]) else None
    finally:
        kernel32.CloseHandle(handle)


def windows_change_time_ns(path: Path) -> int:
    """Read the NTFS change timestamp used for cache invalidation.

    Unlike the modification time, setting the timestamps back afterwards
    (SetFileTime) does not restore it -- that is itself a change.
    """
    kernel32 = _windows_file_info_api()
    handle = _open_windows_path(kernel32, path, 0x0080)  # FILE_READ_ATTRIBUTES
    try:
        info = _FileBasicInfo()
        if not kernel32.GetFileInformationByHandleEx(handle, 0, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        return int(info.ChangeTime) * 100
    finally:
        kernel32.CloseHandle(handle)

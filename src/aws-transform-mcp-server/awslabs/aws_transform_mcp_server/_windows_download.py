# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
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

"""Handle-relative opens for Windows, where os.open does not support dir_fd.

NtCreateFile accepts a RootDirectory handle. Passing a single name relative to that
handle lets FILE_OPEN_REPARSE_POINT apply to every component of the download path.
"""

import _winapi
import ctypes
import msvcrt
import os
import stat
from ctypes import wintypes
from pathlib import Path


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ('Length', wintypes.USHORT),
        ('MaximumLength', wintypes.USHORT),
        ('Buffer', wintypes.LPWSTR),
    ]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ('Length', wintypes.ULONG),
        ('RootDirectory', wintypes.HANDLE),
        ('ObjectName', ctypes.POINTER(_UnicodeString)),
        ('Attributes', wintypes.ULONG),
        ('SecurityDescriptor', wintypes.LPVOID),
        ('SecurityQualityOfService', wintypes.LPVOID),
    ]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [('StatusOrPointer', wintypes.LPVOID), ('Information', ctypes.c_size_t)]


_ntdll = ctypes.WinDLL('ntdll')
_ntdll.NtCreateFile.argtypes = [
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.DWORD,
    ctypes.POINTER(_ObjectAttributes),
    ctypes.POINTER(_IoStatusBlock),
    wintypes.LPVOID,
    wintypes.ULONG,
    wintypes.ULONG,
    wintypes.ULONG,
    wintypes.ULONG,
    wintypes.LPVOID,
    wintypes.ULONG,
]
_ntdll.NtCreateFile.restype = wintypes.LONG
_ntdll.RtlNtStatusToDosError.argtypes = [wintypes.LONG]
_ntdll.RtlNtStatusToDosError.restype = wintypes.ULONG

_FILE_TRAVERSE = 0x20
_FILE_READ_ATTRIBUTES = 0x80
_SYNCHRONIZE = 0x100000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 1
_FILE_SHARE_WRITE = 2
_FILE_SHARE_DELETE = 4
_FILE_DIRECTORY_FILE = 1
_FILE_NON_DIRECTORY_FILE = 0x40
_FILE_SYNCHRONOUS_IO_NONALERT = 0x20
_FILE_OPEN_REPARSE_POINT = 0x00200000
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_OPEN_IF = 3
_OPEN_EXISTING = 3
_OBJ_CASE_INSENSITIVE = 0x40


def _adopt_handle(handle: int, flags: int) -> int:
    """Transfer a native handle to a Python-owned file descriptor."""
    try:
        return msvcrt.open_osfhandle(handle, flags | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise


def _open_child(parent: int, name: str, *, directory: bool) -> int:
    """Open one component of a canonical path without following a reparse point."""
    if ':' in name or '\x00' in name:
        raise ValueError('Invalid download path component.')
    length = len(name.encode('utf-16-le', errors='surrogatepass'))
    if length > 0xFFFE:
        raise ValueError('Download path component is too long.')
    component = _UnicodeString(length, length, name)
    attributes = _ObjectAttributes(
        ctypes.sizeof(_ObjectAttributes),
        msvcrt.get_osfhandle(parent),
        ctypes.pointer(component),
        _OBJ_CASE_INSENSITIVE,
        None,
        None,
    )
    access = _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
    options = _FILE_OPEN_REPARSE_POINT | _FILE_SYNCHRONOUS_IO_NONALERT
    share = _FILE_SHARE_READ
    if directory:
        access |= _FILE_TRAVERSE
        options |= _FILE_DIRECTORY_FILE
        share |= _FILE_SHARE_WRITE | _FILE_SHARE_DELETE
    else:
        # Keep other writers and renames out while the file is checked and written.
        access |= _GENERIC_WRITE
        options |= _FILE_NON_DIRECTORY_FILE

    handle = wintypes.HANDLE()
    status = _ntdll.NtCreateFile(
        ctypes.byref(handle),
        access,
        ctypes.byref(attributes),
        ctypes.byref(_IoStatusBlock()),
        None,
        0,
        share,
        _FILE_OPEN_IF,
        options,
        None,
        0,
    )
    if status < 0:
        raise ctypes.WinError(_ntdll.RtlNtStatusToDosError(status))
    if handle.value is None:
        raise OSError('Opening the download path did not return a file handle.')
    fd = _adopt_handle(handle.value, os.O_RDONLY if directory else os.O_WRONLY)
    try:
        if os.fstat(fd).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('Download destination cannot traverse a reparse point.')
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_download_file(path: Path) -> int:
    """Create missing directories and open the destination without overwriting data."""
    root = _winapi.CreateFile(
        path.anchor,
        _FILE_TRAVERSE | _FILE_READ_ATTRIBUTES,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        0,
        _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS | _FILE_OPEN_REPARSE_POINT,
        0,
    )
    parent = _adopt_handle(root, os.O_RDONLY)
    try:
        if os.fstat(parent).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('Download destination cannot traverse a reparse point.')
        for name in path.parts[1:-1]:
            child = _open_child(parent, name, directory=True)
            os.close(parent)
            parent = child
        return _open_child(parent, path.name, directory=False)
    finally:
        os.close(parent)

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

"""Validate upload sources and confine artifact downloads to the allowed write base."""

import os
import stat
import sys
from loguru import logger
from pathlib import Path
from typing import Optional


# File basenames that must never be read or written.
BLOCKED_FILENAMES: frozenset[str] = frozenset(
    {
        '.env',
        '.netrc',
        '.pgpass',
        '.bashrc',
        '.bash_profile',
        '.zshrc',
        '.profile',
        '.npmrc',
        '.pypirc',
        '.gitconfig',
        '.git-credentials',
        '.terraformrc',
        'authorized_keys',
        'known_hosts',
        'id_rsa',
        'id_rsa.pub',
        'id_ed25519',
        'id_ed25519.pub',
        'id_ecdsa',
        'id_ecdsa.pub',
        'credentials',
        'config.json',
        '.docker/config.json',
    }
)

# Directory prefixes (resolved) that must never be read from.
_HOME = os.path.realpath(os.path.expanduser('~'))
BLOCKED_READ_DIRS: tuple[str, ...] = tuple(
    os.path.realpath(path)
    for path in (
        os.path.join(_HOME, '.aws'),
        os.path.join(_HOME, '.ssh'),
        os.path.join(_HOME, '.kube'),
        os.path.join(_HOME, '.gnupg'),
        os.path.join(_HOME, '.docker'),
        os.path.join(_HOME, '.aws-transform-mcp'),
        os.path.join(_HOME, '.azure'),
        os.path.join(_HOME, '.terraform.d'),
        os.path.join(_HOME, '.config', 'gcloud'),
        os.path.join(_HOME, '.config', 'gh'),
        os.path.join(_HOME, '.config', 'terraform'),
        '/etc/shadow',
        '/etc/passwd',
        '/etc/master.passwd',
        '/etc/gshadow',
    )
)

# Environment variable an operator may set to pin the write base explicitly.
WRITE_BASE_ENV_VAR = 'AWS_TRANSFORM_MCP_WRITE_DIR'


def _resolve_write_base() -> str:
    """Resolve the allowed base directory for write operations.

    All writes must resolve under this base, which prevents an LLM-controlled
    savePath from writing to arbitrary filesystem locations. The base is taken
    from AWS_TRANSFORM_MCP_WRITE_DIR if set, otherwise the current working
    directory at import time.
    """
    configured = os.environ.get(WRITE_BASE_ENV_VAR)
    if configured:
        return os.path.realpath(os.path.expanduser(configured))
    return os.path.realpath(os.getcwd())


# Allowed base directory for write operations.
_ALLOWED_WRITE_BASE: str = _resolve_write_base()


def get_write_base() -> str:
    """Return the allowed base directory for write operations."""
    return _ALLOWED_WRITE_BASE


def _is_blocked_name(path: str) -> bool:
    return os.path.basename(path).lower() in BLOCKED_FILENAMES


def _normalize(path: str) -> str:
    """Normalize sensitive-path comparisons without changing the path used for I/O."""
    normalized = os.path.normcase(path)
    return normalized.casefold() if sys.platform in ('darwin', 'win32') else normalized


def _in_blocked_dir(resolved: str) -> bool:
    candidate = _normalize(resolved)
    for d in BLOCKED_READ_DIRS:
        # Resolve again in case a directory absent at startup is now a symlink.
        blocked = _normalize(os.path.realpath(d))
        if candidate == blocked or candidate.startswith(blocked + os.sep):
            return True
    return False


def validate_read_path(file_path: str) -> str:
    """Validate a file path before reading for upload.

    Returns the resolved absolute path.
    Raises ValueError on any policy violation.
    """
    resolved = os.path.realpath(os.path.expanduser(file_path))

    if _in_blocked_dir(resolved):
        logger.warning('[security] Blocked read from sensitive directory: {}', file_path)
        raise ValueError(f'Reading from sensitive directory is not allowed: {file_path}')

    if _is_blocked_name(resolved):
        logger.warning('[security] Blocked read of sensitive file: {}', os.path.basename(resolved))
        raise ValueError(f'Blocked filename: {os.path.basename(resolved)} cannot be uploaded.')

    return resolved


def _check_write_location(resolved: str) -> None:
    """Require a resolved path to be inside the write base and outside sensitive locations."""
    if resolved != _ALLOWED_WRITE_BASE and not resolved.startswith(_ALLOWED_WRITE_BASE + os.sep):
        logger.warning('[security] Blocked write outside allowed base: {}', resolved)
        raise ValueError(
            f'Write path {resolved} is outside the allowed write directory ({_ALLOWED_WRITE_BASE}). '
            f'The server uses {WRITE_BASE_ENV_VAR} when set, otherwise its startup working directory.'
        )
    if _in_blocked_dir(resolved):
        logger.warning('[security] Blocked write to sensitive directory: {}', resolved)
        raise ValueError(f'Writing to sensitive directory is not allowed: {resolved}')


def validate_write_path(save_path: str, file_name: Optional[str] = None) -> str:
    """Return the resolved download target, or the directory when no filename is supplied.

    Strip directory components from file_name. A final symlink may select an allowed
    target elsewhere in the write base. An existing file target must be regular.
    """
    # Refuse to write when the base is the filesystem root. Confining to '/'
    # would place no bound on writes, so require an explicit base instead.
    if _ALLOWED_WRITE_BASE == os.sep:
        logger.warning('[security] Blocked write: allowed base is the filesystem root')
        raise ValueError(
            'The allowed write directory resolves to the filesystem root. '
            f'Set {WRITE_BASE_ENV_VAR} to a non-root directory for downloads.'
        )

    resolved_dir = os.path.realpath(os.path.expanduser(save_path))
    _check_write_location(resolved_dir)

    if file_name:
        safe_name = os.path.basename(file_name)
        if safe_name in ('', '.', '..'):
            raise ValueError(f'Invalid file name after sanitization: {file_name!r}')
    else:
        safe_name = None

    requested = os.path.join(resolved_dir, safe_name) if safe_name else resolved_dir
    target = os.path.realpath(requested) if safe_name else resolved_dir

    for name in (os.path.basename(requested), os.path.basename(target)):
        if _is_blocked_name(name):
            logger.warning('[security] Blocked write of sensitive filename: {}', name)
            raise ValueError(f'Blocked filename: {name} cannot be written.')

    if safe_name:
        _check_write_location(target)
        try:
            mode = os.lstat(target).st_mode
        except FileNotFoundError:
            return target
        if not stat.S_ISREG(mode):
            raise ValueError('Download destination must resolve to a regular file.')

    return target


def _open_download_directory(parent: int, name: str, flags: int) -> int:
    """Open or create one physical directory relative to its open parent."""
    try:
        expected = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        try:
            os.mkdir(name, dir_fd=parent)
        except FileExistsError:
            pass  # Another download may have created the same directory.
        expected = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISDIR(expected.st_mode):
        raise ValueError('Download parent must be a directory.')
    fd = os.open(name, flags, dir_fd=parent)
    try:
        if not expected.st_ino or not os.path.samestat(expected, os.fstat(fd)):
            raise ValueError('Download directory changed while opening it.')
        return fd
    except BaseException:
        os.close(fd)
        raise


def _check_download_file(info: os.stat_result) -> None:
    """Only overwrite a regular file with a single directory entry."""
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('Download destination must resolve to a regular file.')
    if info.st_nlink != 1:
        raise ValueError('Download destination must have exactly one hard link.')


def _open_download_file(parent: int, name: str, flags: int) -> int:
    """Obtain the validated file descriptor without truncating an existing file."""
    flags = (flags & ~os.O_TRUNC) | getattr(os, 'O_NOFOLLOW', 0) | os.O_NONBLOCK | os.O_NOCTTY
    if flags & os.O_CREAT:
        try:
            # Exclusive creation never follows the final component.
            return os.open(name, flags | os.O_EXCL, 0o666, dir_fd=parent)
        except FileExistsError:
            if flags & os.O_EXCL:
                raise

    expected = os.stat(name, dir_fd=parent, follow_symlinks=False)
    _check_download_file(expected)
    fd = os.open(name, flags & ~os.O_CREAT, dir_fd=parent)
    try:
        actual = os.fstat(fd)
        _check_download_file(actual)
        if not expected.st_ino or not os.path.samestat(expected, actual):
            raise ValueError('Download destination changed while opening it.')
        return fd
    except BaseException:
        os.close(fd)
        raise


def nofollow_opener(path: str, flags: int) -> int:
    """Open a canonical target returned by validate_write_path for a binary download."""
    target = Path(path)
    if not target.is_absolute() or '..' in target.parts or not target.name:
        raise ValueError('Download destination must be a resolved absolute file path.')
    if os.name == 'nt':
        from awslabs.aws_transform_mcp_server._windows_download import open_download_file

        fd = open_download_file(target)
    else:
        # Search permission suffices for a directory on systems with O_SEARCH or O_PATH.
        access = getattr(os, 'O_SEARCH', getattr(os, 'O_PATH', os.O_RDONLY))
        directory_flags = access | os.O_DIRECTORY | getattr(os, 'O_NOFOLLOW', 0)
        parent = os.open(target.anchor, directory_flags)
        try:
            for name in target.parts[1:-1]:
                child = _open_download_directory(parent, name, directory_flags)
                os.close(parent)
                parent = child
            fd = _open_download_file(parent, target.name, flags)
        finally:
            os.close(parent)
    try:
        _check_download_file(os.fstat(fd))
        if flags & os.O_TRUNC:
            os.ftruncate(fd, 0)
        return fd
    except BaseException:
        os.close(fd)
        raise

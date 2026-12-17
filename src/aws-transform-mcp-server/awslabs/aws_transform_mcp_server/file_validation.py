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
from contextlib import contextmanager
from loguru import logger
from typing import BinaryIO, Iterator, Optional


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


def validate_write_path(save_path: str, file_name: Optional[str] = None) -> str:
    """Validate and resolve a file path before writing a download.

    Prevents path traversal by stripping directory components from *file_name*
    via os.path.basename(), ensuring the write stays within *save_path*.
    Confines all writes to the allowed base directory (CWD at startup).
    Blocks writes into sensitive directories and to sensitive filenames.

    Returns a path with a resolved parent. Open it with open_download_file().
    Raises ValueError on any policy violation.
    """
    # Refuse to write when the base is the filesystem root. Confining to '/'
    # would place no bound on writes, so require an explicit base instead.
    if _ALLOWED_WRITE_BASE == os.sep:
        logger.warning('[security] Blocked write: allowed base is the filesystem root')
        raise ValueError(
            f'Cannot determine a safe save location: the server was started with the '
            f'filesystem root as its working directory. Set the {WRITE_BASE_ENV_VAR} '
            f'environment variable to the directory downloads should be written to.'
        )

    resolved_dir = os.path.realpath(os.path.expanduser(save_path))

    # Confine writes to the allowed base directory.
    if resolved_dir != _ALLOWED_WRITE_BASE and not resolved_dir.startswith(
        _ALLOWED_WRITE_BASE + os.sep
    ):
        logger.warning('[security] Blocked write outside allowed base: {}', save_path)
        raise ValueError(
            f'Write path must be within the working directory '
            f'({_ALLOWED_WRITE_BASE}), got: {save_path}'
        )

    if _in_blocked_dir(resolved_dir):
        logger.warning('[security] Blocked write to sensitive directory: {}', save_path)
        raise ValueError(f'Writing to sensitive directory is not allowed: {save_path}')

    if file_name:
        safe_name = os.path.basename(file_name)
        if not safe_name or safe_name == '..':
            raise ValueError(f'Invalid file name after sanitization: {file_name!r}')
    else:
        safe_name = None

    final_path = os.path.join(resolved_dir, safe_name) if safe_name else resolved_dir

    # Enforce blocked filename list on writes (not just reads).
    if _is_blocked_name(final_path):
        logger.warning(
            '[security] Blocked write of sensitive filename: {}', os.path.basename(final_path)
        )
        raise ValueError(f'Blocked filename: {os.path.basename(final_path)} cannot be written.')

    return final_path


@contextmanager
def open_download_file(path: str) -> Iterator[BinaryIO]:
    """Open a validated destination for binary writing without following a final symlink."""
    flags = os.O_WRONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    existing = None
    try:
        # Exclusive creation also refuses an existing dangling symlink.
        fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o666)
    except FileExistsError:
        existing = os.lstat(path)
        if not stat.S_ISREG(existing.st_mode):
            raise ValueError(
                'Download destination must be a regular file, not a symlink or directory.'
            ) from None
        # Opening without O_CREAT or O_TRUNC keeps the target intact until it is verified.
        fd = os.open(path, flags)

    with os.fdopen(fd, 'wb') as output:
        if existing is not None:
            # Check identity on the open handle, including where O_NOFOLLOW is unavailable.
            if not existing.st_ino or not os.path.samestat(existing, os.fstat(fd)):
                raise ValueError('Cannot verify the identity of the download destination.')
            output.truncate(0)
        yield output

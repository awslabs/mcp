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

"""Path validation to prevent reading sensitive files.

This is a best-effort guard against accidental misuse, such as a model
mistakenly pointing ``params_file`` at ``~/.aws``. It is not an access control:
the path comes from the tool call, so it cannot stop a model that has been
steered. Restrict what the server can reach by how it is run (omit
``--allow-write``, scope its credentials, keep tool approval on in the MCP host,
or run it in a sandbox).
"""

import os
import re
import stat
import sys
from loguru import logger


# Largest file validate_file_read_path accepts. A params file is a few KB.
MAX_READ_FILE_BYTES: int = 1024 * 1024


# File basenames that must never be read.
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
    }
)


def _home_dirs() -> tuple[str, ...]:
    """Collect every directory that may be the current user's home.

    os.path.expanduser trusts $HOME, so a server started with $HOME pointing
    elsewhere (as some sandboxes do) would build the blocklist around the wrong
    directory. The account's home directory from the password database is a
    second source that does not depend on the environment (as in ecs-mcp-server).
    """
    homes = [os.path.expanduser('~')]
    try:
        import pwd

        homes.append(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, AttributeError, KeyError, OSError):
        # pwd and os.getuid are POSIX-only, and the account may not be listed in
        # the password database. $HOME remains the source in that case.
        pass
    # expanduser returns '~' unchanged when it finds no home (no $HOME and no
    # passwd entry); realpath would then resolve '~/.aws' under the working dir.
    found = tuple(dict.fromkeys(home for home in homes if home and home != '~'))
    if not found:
        logger.warning('[security] No home directory found; home-relative blocklist is empty')
    return found


# Directories in each home directory that must never be read from.
_SENSITIVE_HOME_SUBDIRS: tuple[str, ...] = ('.aws', '.ssh', '.gnupg', '.docker')

# Directory prefixes that must never be read from. validate_file_read_path
# resolves each entry with os.path.realpath on every call, so a directory that
# is a symlink (for example ~/.aws linked elsewhere) also blocks its target.
BLOCKED_READ_DIRS: tuple[str, ...] = (
    *(os.path.join(home, d) for home in _home_dirs() for d in _SENSITIVE_HOME_SUBDIRS),
    '/proc',
)

# Exact file paths that must never be read.
BLOCKED_READ_FILES: tuple[str, ...] = (
    os.path.realpath('/etc/shadow'),
    os.path.realpath('/etc/passwd'),
)

_IS_WINDOWS: bool = os.name == 'nt'

_IS_MACOS: bool = sys.platform == 'darwin'

# macOS gives files second names that os.path.realpath keeps, because they are
# not symlinks: every firmlinked folder (such as /Users) is also reachable under
# /System/Volumes/Data, /.vol/<dev>/<inode> names a file or folder by inode, and
# the kernel strips a leading /.nofollow/ or /.resolve/<flags>/ before lookup
# (XNU vfs_lookup.c, lookup_check_for_resolve_prefix). Such a path would not
# start with any blocked directory, so refuse them.
_MACOS_ALIAS_PREFIXES: tuple[str, ...] = (
    '/System/Volumes/Data',
    '/.vol',
    '/.nofollow',
    '/.resolve',
)

# macOS and Windows file systems are case-insensitive by default, so "~/.AWS"
# and "~/.aws" name the same directory there. os.path.normcase only folds case
# on Windows, so fold explicitly on macOS (and on Cygwin and MSYS, which run on
# NTFS) as well.
_CASE_INSENSITIVE_FS: bool = sys.platform in ('darwin', 'win32', 'cygwin', 'msys')

# A plain local drive path such as C:\Users\me\params.json. A colon after the
# drive would name an NTFS alternate data stream, so none is allowed.
_WINDOWS_DRIVE_PATH = re.compile(r'[A-Za-z]:\\[^:]*')


def _normalize(path: str) -> str:
    normalized = os.path.normcase(path)
    return normalized.casefold() if _CASE_INSENSITIVE_FS else normalized


def _is_plain_windows_drive_path(path: str) -> bool:
    r"""Return True if path is a plain drive-letter path such as C:\dir\file.json.

    Windows has other spellings for the same file. os.path.realpath keeps an
    extended-length prefix (\\?\C:\...) the input already has and returns a UNC
    path (including admin shares such as \\localhost\C$\...) as UNC, so neither
    would start with a blocked directory even when it names a file inside one.
    The device prefix (\\.\C:\...) is refused because that namespace also names
    devices and pipes (\\.\PhysicalDrive0, \\.\pipe\...), which realpath would open.
    """
    return _WINDOWS_DRIVE_PATH.fullmatch(path) is not None


def _require_plain_windows_drive_path(path: str, file_path: str) -> None:
    if not _is_plain_windows_drive_path(path):
        logger.warning('[security] Blocked read of non-local Windows path: {}', file_path)
        raise ValueError(
            f'Path must be a local drive path such as C:\\dir\\params.json, got: {file_path}'
        )


def validate_file_read_path(file_path: str) -> str:
    """Validate a file path before reading.

    Ensures the path is absolute, resolves symlinks and traversals,
    and blocks access to sensitive directories and filenames. On Windows,
    only plain local drive paths are accepted (no UNC or extended-length prefixes).
    On macOS, paths under /System/Volumes/Data, /.vol, /.nofollow and /.resolve
    are refused.
    An existing path must be a regular file of at most MAX_READ_FILE_BYTES.

    Args:
        file_path: The path to validate.

    Returns:
        The resolved absolute path.

    Raises:
        ValueError: If the path violates any security policy.
    """
    if not os.path.isabs(file_path):
        raise ValueError(f'Path must be absolute, got relative path: {file_path}')

    # On Windows, accept only plain local drive paths; see _is_plain_windows_drive_path.
    # Check the input before realpath too: realpath opens the path, which for a
    # UNC path connects to that host.
    if _IS_WINDOWS:
        _require_plain_windows_drive_path(os.path.normpath(file_path), file_path)

    resolved = os.path.realpath(os.path.expanduser(file_path))

    # A mapped network drive or a directory symlink can still resolve to a UNC path.
    if _IS_WINDOWS:
        _require_plain_windows_drive_path(resolved, file_path)

    candidate = _normalize(resolved)

    # On macOS, refuse second names for files; see _MACOS_ALIAS_PREFIXES.
    if _IS_MACOS:
        for prefix in _MACOS_ALIAS_PREFIXES:
            alias = _normalize(prefix)
            if candidate == alias or candidate.startswith(alias + os.sep):
                logger.warning('[security] Blocked read through macOS alias path: {}', file_path)
                raise ValueError(f'Path must not start with {prefix}, got: {file_path}')

    # Check blocked directories
    for blocked_dir in BLOCKED_READ_DIRS:
        blocked = _normalize(os.path.realpath(blocked_dir))
        if candidate == blocked or candidate.startswith(blocked + os.sep):
            logger.warning('[security] Blocked read from sensitive directory: {}', file_path)
            raise ValueError(f'Reading from sensitive directory is not allowed: {file_path}')

    # Check blocked exact file paths
    for blocked_file in BLOCKED_READ_FILES:
        if candidate == _normalize(blocked_file):
            logger.warning('[security] Blocked read of sensitive system file: {}', file_path)
            raise ValueError(f'Reading sensitive system file is not allowed: {file_path}')

    # Check blocked filenames
    basename = os.path.basename(resolved).casefold()
    if basename in BLOCKED_FILENAMES:
        logger.warning('[security] Blocked read of sensitive file: {}', basename)
        raise ValueError(f'Reading sensitive file is not allowed: {basename}')

    _require_small_regular_file(resolved, file_path)

    return resolved


def _require_small_regular_file(resolved: str, file_path: str) -> None:
    """Refuse device files, FIFOs and files larger than MAX_READ_FILE_BYTES.

    Reading /dev/zero never ends, and reading /dev/tty or a FIFO blocks. This
    runs before open(), because opening a FIFO for reading already blocks.
    """
    try:
        st = os.stat(resolved)
    except FileNotFoundError:
        # Nothing to check; open() reports the missing file.
        return
    if not stat.S_ISREG(st.st_mode):
        logger.warning('[security] Blocked read of non-regular file: {}', file_path)
        raise ValueError(f'Path must be a regular file, got: {file_path}')
    if st.st_size > MAX_READ_FILE_BYTES:
        raise ValueError(f'File is larger than {MAX_READ_FILE_BYTES} bytes: {file_path}')

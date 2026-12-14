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

"""Process-wide switch for server-local file paths named in tool arguments.

Some tools accept a path on the server host for input (workflow files, ZIP
bundles, README files) or output (``output_path``). That is only safe when the
caller is the local user who launched the server, which is the ``stdio``
transport. Over a network transport the caller is remote, so tool arguments
must never select a server-local path to read or write.

Local file access is disabled until :func:`configure_local_file_access` enables
it at startup for ``stdio``. Code that imports and calls the tools directly
therefore cannot reach the local filesystem by accident.

Over ``stdio`` the caller is the local user's agent, which a prompt injection can
steer. So even there, paths are confined to allowed folders: by default one
dedicated working folder (``~/.aws-healthomics-mcp/workdir``), or the folders
listed in ``HEALTHOMICS_ALLOWED_LOCAL_DIRS``. ``HEALTHOMICS_LOCAL_FILE_ACCESS``
selects ``workdir`` (default), ``no-access`` or ``unrestricted``. The check itself
lives in :func:`path_utils.resolve_allowed_path`.
"""

import os
import re
from awslabs.aws_healthomics_mcp_server.consts import (
    ALLOWED_LOCAL_DIRS_ENV,
    DEFAULT_LOCAL_WORKDIR_PARTS,
    ERROR_LOCAL_FILE_ACCESS_BAD_MODE,
    ERROR_LOCAL_FILE_ACCESS_DISABLED,
    ERROR_LOCAL_FILE_ACCESS_OFF,
    ERROR_LOCAL_PATH_NETWORK,
    ERROR_LOCAL_PATH_NOT_ALLOWED,
    ERROR_LOCAL_PATH_RELATIVE,
    LOCAL_FILE_ACCESS_ENV,
    LOCAL_FILE_ACCESS_MODES,
    LOCAL_FILE_ACCESS_NO_ACCESS,
    LOCAL_FILE_ACCESS_UNRESTRICTED,
    LOCAL_FILE_ACCESS_WORKDIR,
    LOCAL_TRANSPORTS,
)
from loguru import logger
from pathlib import Path
from typing import Optional, Tuple


# File suffixes that make a whitespace-free relative string a path attempt
# (for example ``main.wdl`` or ``docs/README.md``) when local access is disabled.
_LOCAL_PATH_SUFFIXES = (
    '.md',
    '.wdl',
    '.nf',
    '.cwl',
    '.zip',
    '.json',
    '.yml',
    '.yaml',
    '.config',
)

# Characters allowed in such a relative path attempt. Whitespace, newlines, ``:``
# and other punctuation keep the value inline content.
_RELATIVE_PATH_PATTERN = re.compile(r'[A-Za-z0-9._~/\\-]+')

# A file name ending such as ".py" or ".config" (letters only, so "1.0" is not one).
_FILE_NAME_ENDING = re.compile(r'\.[A-Za-z]+$')

# Folders whose files are system state, not workflow files; allowed, but logged.
_SYSTEM_FOLDERS = tuple(Path(p) for p in ('/proc', '/sys', '/dev', '/etc', '/boot', '/run'))

# Fail closed: disabled until server startup enables it for stdio.
_local_file_access_allowed = False

# Resolved folders that local paths must stay inside, and the escape hatch that
# turns the check off. The first folder is the base for relative paths. Empty
# until startup, so a direct import that enables access still allows nothing.
_allowed_dirs: Tuple[Path, ...] = ()
# The same folders as configured (absolute and normalized, but not resolved), so
# a path given through a symlinked parent such as a symlinked home folder passes
# the text check that runs before any filesystem call.
_allowed_dir_aliases: Tuple[Path, ...] = ()
# Relative paths resolve against the first allowed folder only when the operator
# listed the folders; with just the default folder they are refused.
_relative_paths_allowed = False
_unrestricted = False
# Set when HEALTHOMICS_LOCAL_FILE_ACCESS has an unknown value: every local path is
# refused with this message (fail closed) instead of guessing what was meant.
_config_error: Optional[str] = None


class LocalFileAccessDisabledError(ValueError):
    """Raised when a tool argument names a local path and local access is disabled.

    Subclasses ``ValueError`` so the existing tool error handling reports it as a
    normal tool failure.
    """

    def __init__(self, message: Optional[str] = None) -> None:
        """Create the error with a fixed message that does not echo the path."""
        super().__init__(message or ERROR_LOCAL_FILE_ACCESS_DISABLED)


class LocalPathNotAllowedError(LocalFileAccessDisabledError):
    """Raised when a local path resolves outside the allowed folders.

    Subclasses :class:`LocalFileAccessDisabledError` so every handler that already
    rejects a local path before doing any work handles this the same way.
    """

    def __init__(self) -> None:
        """Create the error naming the allowed folders, never the requested path."""
        if _config_error:
            super().__init__(_config_error)
        elif _allowed_dirs:
            super().__init__(
                ERROR_LOCAL_PATH_NOT_ALLOWED.format(', '.join(str(d) for d in _allowed_dirs))
            )
        else:
            super().__init__(ERROR_LOCAL_FILE_ACCESS_OFF)


class RelativeLocalPathError(LocalPathNotAllowedError):
    """Raised for a relative path while only the default folder is allowed."""

    def __init__(self) -> None:
        """Create the error naming the folder an absolute path must be inside."""
        LocalFileAccessDisabledError.__init__(
            self, ERROR_LOCAL_PATH_RELATIVE.format(', '.join(str(d) for d in _allowed_dirs))
        )


class NetworkLocalPathError(LocalPathNotAllowedError):
    """Raised for a value that starts with two slashes or backslashes (UNC form)."""

    def __init__(self) -> None:
        """Create the error without echoing the value."""
        LocalFileAccessDisabledError.__init__(self, ERROR_LOCAL_PATH_NETWORK)


def default_local_workdir() -> Path:
    """Return the dedicated default folder, ``~/.aws-healthomics-mcp/workdir``.

    A home folder rather than the shared temp folder, so another local user cannot
    create it first, and rather than the process working directory, which the
    launching client picks and may be ``/``.
    """
    return Path.home().joinpath(*DEFAULT_LOCAL_WORKDIR_PARTS)


def _parse_mode(raw: Optional[str]) -> Optional[str]:
    """Return the configured mode (default ``workdir``), or ``None`` if unknown."""
    mode = (raw or '').strip().casefold() or LOCAL_FILE_ACCESS_WORKDIR
    return mode if mode in LOCAL_FILE_ACCESS_MODES else None


def _usable_folder(configured: Path) -> Optional[Tuple[Path, Path]]:
    r"""Return (resolved, configured) for one allowed folder, or None to drop it.

    A file system root (``/``, ``C:\``) would allow every path, so it is dropped
    with a warning; the home folder is allowed but logged, because it holds
    credentials and shell start-up files.
    """
    resolved = configured.resolve()
    if resolved == Path(resolved.anchor):
        logger.warning(
            f'Ignoring a file system root in the allowed folders: {str(configured)!r}. '
            'List the folders that hold workflow files instead.'
        )
        return None
    if any(resolved.is_relative_to(folder) for folder in _SYSTEM_FOLDERS):
        logger.warning(
            f'The allowed folder {str(resolved)!r} is a system folder, so tools may read '
            'system files in it. Prefer a folder that holds only workflow files.'
        )
    try:
        if Path.home().resolve().is_relative_to(resolved):
            logger.warning(
                f'The allowed folder {str(resolved)!r} is or contains the home folder, so '
                'tools may read and write any file in it. Prefer a folder that holds only '
                'workflow files.'
            )
    except (RuntimeError, KeyError, OSError):
        pass
    return resolved, Path(os.path.normpath(configured))


def _parse_allowed_dirs(raw: Optional[str]) -> Tuple[Tuple[Path, ...], Tuple[Path, ...]]:
    """Return the resolved allowed folders and their configured forms.

    With no setting this is the default working folder. Entries are absolute
    paths separated by ``os.pathsep``; ``~`` is expanded because the operator,
    not a tool argument, writes this value. Relative entries are ambiguous and
    are dropped with a warning, and so is a file system root.
    """
    if raw is None or raw.strip() == '':
        try:
            configured = [default_local_workdir()]
        except (RuntimeError, KeyError, OSError) as e:
            # No home folder: fail closed with no allowed folder.
            logger.warning(f'Cannot locate the default local working folder: {e}')
            return (), ()
    else:
        configured = []
        for entry in raw.split(os.pathsep):
            entry = entry.strip()
            if not entry:
                continue
            path = Path(entry).expanduser()
            if not path.is_absolute():
                logger.warning(f'Ignoring relative folder in {ALLOWED_LOCAL_DIRS_ENV}: {entry!r}')
                continue
            configured.append(path)
    usable = [folder for folder in map(_usable_folder, configured) if folder is not None]
    return tuple(r for r, _ in usable), tuple(c for _, c in usable)


def configure_local_file_access(transport: str) -> None:
    """Allow local file paths in tool arguments only for the ``stdio`` transport.

    Must be called at startup before any transport serves a request. For stdio it
    also reads :data:`LOCAL_FILE_ACCESS_ENV` and :data:`ALLOWED_LOCAL_DIRS_ENV`
    to set the folders that local paths must stay inside.

    Args:
        transport: The resolved transport mode.
    """
    global _local_file_access_allowed, _allowed_dirs, _allowed_dir_aliases
    global _relative_paths_allowed, _unrestricted, _config_error
    _local_file_access_allowed = transport in LOCAL_TRANSPORTS
    _allowed_dirs = ()
    _allowed_dir_aliases = ()
    _relative_paths_allowed = False
    _unrestricted = False
    _config_error = None
    if _local_file_access_allowed:
        raw_mode = os.environ.get(LOCAL_FILE_ACCESS_ENV)
        mode = _parse_mode(raw_mode)
        if mode is None:
            # Fail closed: a typo such as "no_access" must not widen access.
            _config_error = ERROR_LOCAL_FILE_ACCESS_BAD_MODE.format(raw_mode)
            logger.error(_config_error)
            return
        if mode == LOCAL_FILE_ACCESS_UNRESTRICTED:
            _unrestricted = True
        elif mode == LOCAL_FILE_ACCESS_WORKDIR:
            raw_dirs = os.environ.get(ALLOWED_LOCAL_DIRS_ENV)
            _allowed_dirs, _allowed_dir_aliases = _parse_allowed_dirs(raw_dirs)
            _relative_paths_allowed = bool(raw_dirs and raw_dirs.strip())
        scope = (
            'any folder'
            if _unrestricted
            else ', '.join(str(d) for d in _allowed_dirs) or LOCAL_FILE_ACCESS_NO_ACCESS
        )
        logger.info(f'Local file paths in tool arguments: enabled inside {scope} (stdio)')
    else:
        logger.info(f'Local file paths in tool arguments: disabled (transport={transport})')


def is_local_file_access_unrestricted() -> bool:
    """Return whether the operator turned off folder confinement."""
    return _unrestricted


def get_allowed_local_dirs() -> Tuple[Path, ...]:
    """Return the resolved allowed folders; the first is the base for relative paths."""
    return _allowed_dirs


def get_allowed_local_dir_aliases() -> Tuple[Path, ...]:
    """Return the allowed folders as configured (absolute, normalized, unresolved)."""
    return _allowed_dir_aliases


def relative_local_paths_allowed() -> bool:
    """Return whether relative paths resolve against the first allowed folder.

    True only when the operator listed folders in ``HEALTHOMICS_ALLOWED_LOCAL_DIRS``.
    """
    return _relative_paths_allowed


def is_local_file_access_allowed() -> bool:
    """Return whether tool arguments may name server-local file paths."""
    return _local_file_access_allowed


def require_local_file_access() -> None:
    """Raise unless tool arguments may name server-local file paths.

    Raises:
        LocalFileAccessDisabledError: If local file access is disabled.
    """
    if not _local_file_access_allowed:
        raise LocalFileAccessDisabledError()


def require_local_output_access(
    output_path: Optional[str], required_suffix: Optional[str] = None
) -> None:
    """Raise if ``output_path`` names a local destination the server may not write.

    Tools call this before any other work so a disallowed local ``output_path``
    fails without reading inputs or calling AWS. ``None``, non-string defaults,
    and ``s3://`` destinations are always allowed. The write helpers in
    ``path_utils`` repeat these checks when they write.

    Args:
        output_path: The caller-supplied output destination, or ``None``.
        required_suffix: File suffix a local destination must end in (``.zip``).

    Raises:
        LocalFileAccessDisabledError: If ``output_path`` is local and local file
            access is disabled, or (as :class:`LocalPathNotAllowedError`) it is
            outside the allowed folders.
        ValueError: If the path is invalid or lacks ``required_suffix``.
    """
    if isinstance(output_path, str) and not output_path.startswith('s3://'):
        require_local_file_access()
        # Deferred import: path_utils imports this module.
        from awslabs.aws_healthomics_mcp_server.utils.path_utils import (
            check_output_suffix,
            resolve_allowed_path,
        )

        resolved = resolve_allowed_path(output_path)
        if required_suffix is not None:
            check_output_suffix(resolved, required_suffix)


def looks_like_local_path(value: str) -> bool:
    """Return whether a string is plainly a local path attempt.

    A pure string check that never touches the filesystem. Used when local access
    is disabled so a path attempt is rejected with a clear error instead of being
    treated as inline content. Only single-line values qualify:

    - an absolute path, such as ``/etc/passwd``; or
    - a relative path with no whitespace that ends in a known workflow file
      suffix, such as ``main.wdl`` or ``docs/README.md``.

    Multi-line workflow text and base64 content (which never contains ``.``)
    stay inline.

    Args:
        value: The caller-supplied string (already known not to be ``s3://``).

    Returns:
        ``True`` if the value should be rejected as a local path.
    """
    if not value or '\n' in value or '\r' in value:
        return False
    if os.path.isabs(value):
        return True
    if not _RELATIVE_PATH_PATTERN.fullmatch(value):
        return False
    name = value.replace('\\', '/').rsplit('/', 1)[-1].lower()
    return any(
        name.endswith(suffix) and len(name) > len(suffix) for suffix in _LOCAL_PATH_SUFFIXES
    )


def looks_like_relative_file_path(value: str) -> bool:
    r"""Return whether a relative value looks like a file path, not inline text.

    Used only while just the default folder is allowed, where relative paths are
    refused: a single-line value with no whitespace made of path characters that
    contains ``/`` or ``\``, or ends in a file name ending of letters
    (``scripts/helper.py``, ``nextflow.config``). Inline text such as
    ``version 1.0``, one-line JSON or YAML, and ``1.0`` does not qualify.
    """
    if not value or not _RELATIVE_PATH_PATTERN.fullmatch(value):
        return False
    return '/' in value or '\\' in value or bool(_FILE_NAME_ENDING.search(value))

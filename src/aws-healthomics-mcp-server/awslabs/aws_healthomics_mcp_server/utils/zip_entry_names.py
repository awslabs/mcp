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

"""Checks for the file names stored in a ZIP the server builds.

``PackageAHOWorkflow`` stores ``main_file_name`` and the ``additional_files`` keys
as ZIP entry names. The archive may later be extracted on any operating system,
so each name must be a plain relative path, and the names together must not
collide when extracted on a case-insensitive file system.
"""

import os
import unicodedata
from pathlib import PureWindowsPath
from typing import Dict, Iterable


_MAX_ZIP_NAME_LENGTH = 4096
_MAX_ZIP_SEGMENT_LENGTH = 255
# Characters refused outright (Windows refuses all of < > : " | ? * in names),
# slash look-alikes that NFKC leaves unchanged, and the characters a look-alike
# must not normalize (NFKC) to.
_ZIP_NAME_BAD_CHARS = '<>:"|?*\\'
_ZIP_NAME_SLASH_LOOKALIKES = '\u2044\u2215\u2216\u29f5\u29f8\u29f9'
_ZIP_NAME_LOOKALIKE_TARGETS = '/\\.:'
# Device names Windows reserves in any folder, with or without an extension.
_WINDOWS_RESERVED_NAMES = frozenset(
    {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$'}
    | {f'{device}{digit}' for device in ('COM', 'LPT') for digit in '0123456789\u00b9\u00b2\u00b3'}
)


def _shown(name: str) -> str:
    return repr(name[:100]) + ('...' if len(name) > 100 else '')


def validate_zip_entry_name(name: str) -> None:
    """Validate one file name before it is stored in a ZIP the server builds.

    The name must be a relative path made of ordinary segments separated by ``/``:

    - no leading ``/``, drive or backslash, and no ``..``, ``.`` or empty segment
      (so no trailing ``/`` or ``//``);
    - no control, line-break or Unicode format characters (category Cf, such as
      U+202E RIGHT-TO-LEFT OVERRIDE or U+200B ZERO WIDTH SPACE);
    - no lone surrogate, no ``<``, ``>``, ``:``, ``"``, ``|``, ``?`` or ``*``;
    - no character whose NFKC form contains ``/``, a backslash, ``.`` or ``:``
      (look-alikes such as U+FF0F FULLWIDTH SOLIDUS), and none of the slash
      look-alikes NFKC leaves alone (U+2044, U+2215, U+2216, U+29F5, U+29F8,
      U+29F9);
    - no segment that ends in a dot or a space (Windows drops them), no segment
      that Windows reserves as a device name (``CON``, ``NUL.txt``, ``COM1``...),
      and no segment over 255 bytes or name over 4096 bytes in UTF-8.

    Spaces inside a name are allowed: real workflow repositories use them.

    Raises:
        ValueError: If the name is not allowed.
    """
    if not isinstance(name, str) or name.strip() == '':
        raise ValueError('ZIP entry name must be a non-empty string')
    shown = _shown(name)
    # Cheap bound first: a name never has more characters than UTF-8 bytes, so a
    # name over the byte limit in characters is refused before the per-character
    # Unicode checks below (which would otherwise cost seconds on a huge name).
    if len(name) > _MAX_ZIP_NAME_LENGTH:
        raise ValueError(f'ZIP entry name is longer than {_MAX_ZIP_NAME_LENGTH} bytes in UTF-8')
    for char in name:
        normalized = unicodedata.normalize('NFKC', char)
        if (
            char in _ZIP_NAME_BAD_CHARS
            or char in _ZIP_NAME_SLASH_LOOKALIKES
            or unicodedata.category(char) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp')
            or (normalized != char and any(c in _ZIP_NAME_LOOKALIKE_TARGETS for c in normalized))
        ):
            raise ValueError(
                f'Invalid character {char!r} in ZIP entry name: {shown}. Names must not '
                'contain control, format, line-break or surrogate characters, backslashes, '
                'any of < > : " | ? *, or look-alikes of "/", "\\", "." or ":".'
            )
    if len(name.encode('utf-8')) > _MAX_ZIP_NAME_LENGTH:
        raise ValueError(f'ZIP entry name is longer than {_MAX_ZIP_NAME_LENGTH} bytes in UTF-8')
    if name.startswith('/') or os.path.isabs(name) or PureWindowsPath(name).drive:
        raise ValueError(
            f'Absolute path detected in ZIP entry: {shown}. ZIP entries must use relative paths.'
        )
    segments = name.split('/')
    if '..' in segments:
        raise ValueError(
            f'Path traversal detected in ZIP entry: {shown}. '
            'ZIP entries must not contain directory traversal sequences.'
        )
    for segment in segments:
        if segment in ('', '.'):
            raise ValueError(
                f'ZIP entry {shown} has an empty or "." folder name. Use a plain relative '
                'path such as "tasks/align.wdl", with no leading "./", "//" or trailing "/".'
            )
        if len(segment.encode('utf-8')) > _MAX_ZIP_SEGMENT_LENGTH:
            raise ValueError(
                f'A folder or file name in ZIP entry {shown} is longer than '
                f'{_MAX_ZIP_SEGMENT_LENGTH} bytes in UTF-8'
            )
        if segment.endswith(('.', ' ')):
            raise ValueError(
                f'A folder or file name in ZIP entry {shown} ends in a dot or a space'
            )
        if segment.split('.', 1)[0].rstrip(' ').upper() in _WINDOWS_RESERVED_NAMES:
            raise ValueError(
                f'A folder or file name in ZIP entry {shown} is a name Windows reserves '
                '(such as CON, NUL or COM1)'
            )


def validate_zip_entry_names(names: Iterable[str]) -> None:
    """Validate every name, then check the names do not collide when extracted.

    Two names that differ only in letter case or Unicode normalization (NFC) are
    the same file on Windows and macOS, and a name that is both a file and a
    folder (``x`` and ``x/y.wdl``) cannot be extracted anywhere. Names are
    compared both case-folded and upper-cased, because NTFS compares by
    upper-casing (U+0131 ``.wdl`` and ``I.wdl`` collide there, but not after
    ``casefold()``).

    Raises:
        ValueError: If a name is not allowed or two names collide.
    """
    names = list(names)
    for name in names:
        validate_zip_entry_name(name)
    for fold in (str.casefold, str.upper):
        files: Dict[str, str] = {}
        for name in names:
            key = fold(unicodedata.normalize('NFC', name))
            if key in files:
                raise ValueError(
                    f'ZIP entries {_shown(files[key])} and {_shown(name)} differ only in '
                    'letter case or Unicode form, so they would overwrite each other when '
                    'extracted'
                )
            files[key] = name
        folders: Dict[str, str] = {}
        for key, name in files.items():
            parts = key.split('/')
            for depth in range(1, len(parts)):
                folders.setdefault('/'.join(parts[:depth]), name)
        for key, name in files.items():
            if key in folders:
                raise ValueError(
                    f'ZIP entry {_shown(name)} is a file, but {_shown(folders[key])} uses '
                    'the same name as a folder'
                )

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

"""Run ``miniwdl check`` loading only the files submitted for linting.

``miniwdl check`` reads every ``import`` through ``WDL.CLI.make_read_source``,
which downloads ``http(s)`` imports and, with ``--no-outside-imports``, opens a
local import before it checks where the file is. This module replaces that
reader with one that refuses every import with a URI scheme, and resolves a
local import itself, refusing it before any open unless its real path is inside
the lint folder. Refusals use fixed text that does not repeat the import.

Run as ``python -m awslabs.aws_healthomics_mcp_server.wdl_confined_lint
--confine-root <folder> check <miniwdl args...>``. It lives at the package top
level so the linter subprocess does not import the server's tools.
"""

import os
import re
import sys
from typing import Any, List, Optional


CONFINE_ROOT_FLAG = '--confine-root'
REFUSED_MESSAGE = 'Imports outside the submitted files, including URLs, are not loaded during lint'
# A URI scheme has at least two characters, so a Windows drive ("C:") is not one.
_URI_SCHEME = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]+:')


def is_inside(path: str, root: str) -> bool:
    """Return whether ``path`` is inside ``root``, as written and after following symlinks."""
    for candidate in (os.path.normpath(path), os.path.realpath(path)):
        try:
            if os.path.commonpath([candidate, root]) != root:
                return False
        except ValueError:  # different drives on Windows
            return False
    return True


def read_inside(uri: str, importer: Any, root: str):
    """Read one WDL document if ``uri`` is a local file inside ``root``.

    Relative imports resolve against the importing document's folder (the main
    document is given as an absolute path). Nothing outside ``root`` is opened.
    """
    from WDL.Tree import ReadSourceResult

    if _URI_SCHEME.match(uri):
        raise PermissionError(REFUSED_MESSAGE)
    base = os.path.dirname(importer.pos.abspath) if importer is not None else root
    candidate = uri if os.path.isabs(uri) else os.path.join(base, uri)
    if not is_inside(candidate, root):
        raise PermissionError(REFUSED_MESSAGE)
    real = os.path.realpath(candidate)
    if not os.path.isfile(real):
        raise FileNotFoundError(f'WDL import not found among the submitted files: {uri}')
    with open(real, 'r', encoding='utf-8') as source:
        return ReadSourceResult(source.read(), real)


def make_read_source_factory(root: str):
    """Return a replacement for ``WDL.CLI.make_read_source`` confined to ``root``."""

    def make_read_source(_no_outside_imports: bool):
        async def read_source(uri: str, path: List[str], importer: Any):
            return read_inside(uri, importer, root)

        return read_source

    return make_read_source


def main(argv: Optional[List[str]] = None) -> int:
    """Parse ``--confine-root``, then run miniwdl's CLI with the confined reader."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2 or argv[0] != CONFINE_ROOT_FLAG:
        print(f'usage: {CONFINE_ROOT_FLAG} <folder> check <miniwdl args...>', file=sys.stderr)
        return 2
    root = os.path.realpath(argv[1])

    import WDL.CLI

    if not callable(getattr(WDL.CLI, 'make_read_source', None)):
        # Fail closed if miniwdl no longer reads imports through this hook.
        print('miniwdl has no make_read_source hook; refusing to lint', file=sys.stderr)
        return 2
    setattr(WDL.CLI, 'make_read_source', make_read_source_factory(root))
    try:
        WDL.CLI.main(argv[2:])
    except SystemExit as exit_:
        return exit_.code if isinstance(exit_.code, int) else 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

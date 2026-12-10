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
reader, and miniwdl's fallback reader ``WDL.Tree.read_source_default``, with one
that refuses every import with a URI scheme, and resolves a local import itself,
refusing it before any open unless its real path is inside the lint folder.
Refusals use fixed text that does not repeat the import. It refuses to run if
``WDL.CLI.check`` no longer calls ``make_read_source``.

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


def _under(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives on Windows
        return False


def is_inside(path: str, root: str) -> bool:
    """Return whether ``path`` is inside ``root``, as written and after following symlinks.

    The text check runs first, so an outside path is never resolved (``realpath``
    stats each component).
    """
    return _under(os.path.normpath(path), root) and _under(os.path.realpath(path), root)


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


def make_confined_read_source(root: str):
    """Return an async reader with miniwdl's ``read_source`` signature, confined to ``root``."""

    async def read_source(uri: str, path: List[str], importer: Any):
        return read_inside(uri, importer, root)

    return read_source


def make_read_source_factory(root: str):
    """Return a replacement for ``WDL.CLI.make_read_source`` confined to ``root``."""

    def make_read_source(_no_outside_imports: bool):
        return make_confined_read_source(root)

    return make_read_source


def install(root: str) -> bool:
    """Confine miniwdl's import readers to ``root``; return False if that is not possible.

    Replaces ``WDL.CLI.make_read_source`` (what ``check`` calls) and
    ``WDL.Tree.read_source_default``, ``WDL.read_source_default`` and the copy
    ``WDL.CLI`` imports (what miniwdl falls back to when no reader is passed). Returns False, so the caller
    refuses to lint, unless ``WDL.CLI.check`` still names ``make_read_source``.
    """
    import WDL
    import WDL.CLI
    import WDL.Tree

    check = getattr(WDL.CLI, 'check', None)
    code = getattr(check, '__code__', None)
    if not callable(getattr(WDL.CLI, 'make_read_source', None)) or code is None:
        return False
    if 'make_read_source' not in code.co_names:
        return False
    setattr(WDL.CLI, 'make_read_source', make_read_source_factory(root))
    confined = make_confined_read_source(root)
    setattr(WDL.Tree, 'read_source_default', confined)
    setattr(WDL, 'read_source_default', confined)
    # WDL.CLI imports read_source_default by name; confine that copy too.
    setattr(WDL.CLI, 'read_source_default', confined)
    return True


def main(argv: Optional[List[str]] = None) -> int:
    """Parse ``--confine-root``, then run miniwdl's CLI with the confined reader."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2 or argv[0] != CONFINE_ROOT_FLAG:
        print(f'usage: {CONFINE_ROOT_FLAG} <folder> check <miniwdl args...>', file=sys.stderr)
        return 2
    root = os.path.realpath(argv[1])

    import WDL.CLI

    if not install(root):
        # Fail closed if miniwdl no longer reads imports through this hook.
        print('miniwdl check does not use make_read_source; refusing to lint', file=sys.stderr)
        return 2
    try:
        WDL.CLI.main(argv[2:])
    except SystemExit as exit_:
        return exit_.code if isinstance(exit_.code, int) else 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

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

"""Run ``cwltool`` loading only the files submitted for linting.

CWL documents can pull in other documents with ``$include``, ``$import``,
``$mixin``, ``run:`` and ``$schemas``. ``cwltool`` loads every one of them
through one schema-salad fetcher, so this module gives cwltool a fetcher that
loads only ``file:`` URLs (with no host) whose resolved path is inside the lint
folder, and refuses, without opening or probing it, every other reference:
outside files, ``file://host/...`` and every other scheme, ``http(s)``
included. Text that schema-salad already holds in its cache (cwltool's own
bundled schemas) is served from the cache.

Run as ``python -m awslabs.aws_healthomics_mcp_server.cwl_confined_lint
--confine-root <folder> <cwltool args...>``. It lives at the package top level
so the linter subprocess does not import the server's tools.
"""

import os
import sys
import urllib.parse
import urllib.request
from typing import List, Optional


CONFINE_ROOT_FLAG = '--confine-root'
REFUSED_MESSAGE = (
    'References outside the submitted files, including URLs, are not loaded during lint'
)


def file_url_path(url: str) -> str:
    """Return the local path schema-salad's DefaultFetcher opens for a ``file:`` URL."""
    path = urllib.parse.urlsplit(url).path
    # Same Windows drive handling as schema_salad.fetcher.DefaultFetcher.
    if os.path.isabs(path[1:]):
        path = path[1:]
    return urllib.request.url2pathname(path)


def _under(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives on Windows
        return False


def is_inside(path: str, root: str) -> bool:
    """Return whether ``path`` is inside ``root``, as written and after following symlinks.

    The text check runs first, so an outside path is never resolved (``realpath``
    stats each component, and on Windows could open a network share).
    """
    return _under(os.path.normpath(path), root) and _under(os.path.realpath(path), root)


def is_allowed_url(url: str, root: str) -> bool:
    """Return whether ``url`` is a ``file:`` URL with no host whose path is inside ``root``."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == 'file' and parts.netloc == '' and is_inside(file_url_path(url), root)


def make_fetcher_class(root: str):
    """Return a schema-salad fetcher class that loads only files inside ``root``."""
    from schema_salad.exceptions import ValidationException
    from schema_salad.fetcher import DefaultFetcher

    class ConfinedFetcher(DefaultFetcher):
        """DefaultFetcher that loads only files inside the lint folder."""

        def fetch_text(self, url: str, content_types: Optional[List[str]] = None) -> str:
            cached = self.cache.get(url, None)
            if isinstance(cached, str):
                return cached
            if not is_allowed_url(url, root):
                # Fixed text: the reference itself is not echoed.
                raise ValidationException(REFUSED_MESSAGE)
            return super().fetch_text(url, content_types)

        def check_exists(self, url: str) -> bool:
            if url in self.cache:
                return True
            if not is_allowed_url(url, root):
                return False
            return super().check_exists(url)

    return ConfinedFetcher


def main(argv: Optional[List[str]] = None) -> int:
    """Parse ``--confine-root``, then run cwltool's main with the confined fetcher."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2 or argv[0] != CONFINE_ROOT_FLAG:
        print(f'usage: {CONFINE_ROOT_FLAG} <folder> <cwltool args...>', file=sys.stderr)
        return 2
    root = os.path.realpath(argv[1])
    cwltool_args = argv[2:]

    import cwltool.main
    from cwltool.argparser import arg_parser
    from cwltool.context import LoadingContext

    args = arg_parser().parse_args(cwltool_args)
    loading_context = LoadingContext(vars(args))
    loading_context.fetcher_constructor = make_fetcher_class(root)
    return cwltool.main.main(args=args, loadingContext=loading_context)


if __name__ == '__main__':
    sys.exit(main())

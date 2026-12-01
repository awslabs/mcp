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

"""Validate CWL in a subprocess without workflow-controlled external fetches."""

import sys
from awslabs.aws_healthomics_mcp_server.consts import (
    CWL_RESOURCE_DENIED_EXIT,
    ERROR_CWL_RESOURCE_OUTSIDE_BUNDLE,
)
from cwltool.context import LoadingContext
from cwltool.main import main
from pathlib import Path
from schema_salad.exceptions import ValidationException
from schema_salad.fetcher import DefaultFetcher
from urllib.parse import urlsplit
from urllib.request import url2pathname


def _bundle_file(root: Path, url: str) -> Path:
    """Resolve a fetch URL to a canonical path under the private bundle root."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme != 'file' or parsed.netloc or parsed.query:
            raise ValueError
        path = Path(url2pathname(parsed.path))
        if not path.is_absolute():
            raise ValueError
        path = path.resolve()
        if not path.is_relative_to(root):
            raise ValueError
        return path
    except (OSError, ValueError, RuntimeError):
        raise ValidationException(ERROR_CWL_RESOURCE_OUTSIDE_BUNDLE) from None


def validate(root: Path, workflow: Path) -> int:
    """Run cwltool using the same file policy for fetches and existence checks."""
    root = root.resolve()
    denied = False

    class BundleFetcher(DefaultFetcher):
        """Supply only canonical local bundle files to the CWL loader."""

        def _allowed(self, url: str) -> Path:
            nonlocal denied
            try:
                return _bundle_file(root, url)
            except ValidationException:
                denied = True
                raise

        def fetch_text(self, url: str, content_types=None) -> str:
            """Read a confirmed bundle file without delegating to a network client."""
            path = self._allowed(url)
            try:
                return path.read_text(encoding='utf-8')
            except OSError as exc:
                raise ValidationException(str(exc)) from exc

        def check_exists(self, url: str) -> bool:
            """Check only canonical bundle paths, without making network probes."""
            return self._allowed(url).is_file()

    context = LoadingContext()
    context.fetcher_constructor = BundleFetcher
    # Do not pass caller-controlled extension schemas to the RDF parser. The
    # built-in CWL schemas are still loaded and used for validation.
    result = main(['--validate', '--skip-schemas', str(workflow)], loadingContext=context)
    return CWL_RESOURCE_DENIED_EXIT if denied else result


if __name__ == '__main__':
    sys.exit(validate(Path(sys.argv[1]), Path(sys.argv[2])))

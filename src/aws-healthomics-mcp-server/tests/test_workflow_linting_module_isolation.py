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

"""Tests that workflow files can never replace the linter they are being linted by.

The linters run as `python -m WDL` and `python -m cwltool`, and `python -m` puts the working
directory first on `sys.path`. These tests run the real linters (no mocks) with a workflow
file named after the linter module, and check that the installed linter runs instead.
"""

import pytest
import sys
from awslabs.aws_healthomics_mcp_server.tools import workflow_linting
from awslabs.aws_healthomics_mcp_server.tools.workflow_linting import (
    CWLWorkflowLinter,
    WDLWorkflowLinter,
)
from pathlib import Path
from unittest.mock import MagicMock, patch


VALID_WDL = """version 1.0

workflow main {
  input {
    String name = "sample"
  }
  output {
    String out = name
  }
}
"""

VALID_CWL = """cwlVersion: v1.2
class: CommandLineTool
baseCommand: echo
inputs: []
outputs: []
"""


def _shadow_module(marker: Path) -> str:
    """Source for a module that records that it ran by writing `marker`."""
    return f'from pathlib import Path\nPath({str(marker)!r}).write_text("ran")\n'


@pytest.fixture
def marker(tmp_path: Path) -> Path:
    """A path, outside any bundle, that a shadow module would write if it ran."""
    return tmp_path / 'shadow_module_ran'


class TestBundleFilesCannotShadowTheLinter:
    """A bundle file named WDL.py or cwltool.py must be treated as data, never imported."""

    @pytest.mark.asyncio
    async def test_wdl_bundle_with_wdl_py_runs_installed_miniwdl(self, marker):
        """A root-level WDL.py in a WDL bundle does not run, and miniwdl lints the bundle."""
        result = await WDLWorkflowLinter().lint_workflow_bundle(
            workflow_files={'main.wdl': VALID_WDL, 'WDL.py': _shadow_module(marker)},
            main_workflow_file='main.wdl',
        )

        assert not marker.exists()
        assert result['status'] == 'success'
        assert 'Return code: 0' in result['raw_output']

    @pytest.mark.asyncio
    async def test_wdl_bundle_with_wdl_package_runs_installed_miniwdl(self, marker):
        """A WDL/__init__.py package at the bundle root does not run either."""
        result = await WDLWorkflowLinter().lint_workflow_bundle(
            workflow_files={
                'main.wdl': VALID_WDL,
                'WDL/__init__.py': _shadow_module(marker),
                'WDL/__main__.py': _shadow_module(marker),
            },
            main_workflow_file='main.wdl',
        )

        assert not marker.exists()
        assert 'Return code: 0' in result['raw_output']

    @pytest.mark.asyncio
    async def test_cwl_bundle_with_cwltool_py_runs_installed_cwltool(self, marker):
        """A root-level cwltool.py in a CWL bundle does not run, and cwltool validates it."""
        result = await CWLWorkflowLinter().lint_workflow_bundle(
            workflow_files={'main.cwl': VALID_CWL, 'cwltool.py': _shadow_module(marker)},
            main_workflow_file='main.cwl',
        )

        assert not marker.exists()
        assert result['status'] == 'success'
        assert 'Return code: 0' in result['raw_output']


class TestServerWorkingDirectoryCannotShadowTheLinter:
    """Single-file linting used to inherit the server's working directory.

    If the server was started inside an untrusted checkout that holds WDL.py or cwltool.py,
    that module ran when any workflow was linted.
    """

    @pytest.mark.asyncio
    async def test_single_wdl_lint_ignores_wdl_py_in_server_cwd(
        self, tmp_path, marker, monkeypatch
    ):
        """A WDL.py in the server's working directory does not run."""
        checkout = tmp_path / 'checkout'
        checkout.mkdir()
        (checkout / 'WDL.py').write_text(_shadow_module(marker))
        monkeypatch.chdir(checkout)

        result = await WDLWorkflowLinter().lint_workflow(VALID_WDL, 'main.wdl')

        assert not marker.exists()
        assert 'Return code: 0' in result['raw_output']

    @pytest.mark.asyncio
    async def test_single_cwl_lint_ignores_cwltool_py_in_server_cwd(
        self, tmp_path, marker, monkeypatch
    ):
        """A cwltool.py in the server's working directory does not run."""
        checkout = tmp_path / 'checkout'
        checkout.mkdir()
        (checkout / 'cwltool.py').write_text(_shadow_module(marker))
        monkeypatch.chdir(checkout)

        result = await CWLWorkflowLinter().lint_workflow(VALID_CWL, 'main.cwl')

        assert not marker.exists()
        assert 'Return code: 0' in result['raw_output']


class TestBundleImportsStillResolve:
    """Running the linter outside the bundle must not break relative imports."""

    @pytest.mark.asyncio
    async def test_wdl_bundle_resolves_subdirectory_imports(self):
        """Miniwdl resolves imports relative to the main file, not the working directory."""
        result = await WDLWorkflowLinter().lint_workflow_bundle(
            workflow_files={
                'main.wdl': (
                    'version 1.0\n\n'
                    'import "tasks/hello.wdl" as hello\n\n'
                    'workflow main {\n'
                    '  call hello.say_hello\n'
                    '  output {\n'
                    '    String out = say_hello.greeting\n'
                    '  }\n'
                    '}\n'
                ),
                'tasks/hello.wdl': (
                    'version 1.0\n\n'
                    'task say_hello {\n'
                    '  command <<<\n'
                    '    echo hello\n'
                    '  >>>\n'
                    '  output {\n'
                    '    String greeting = read_string(stdout())\n'
                    '  }\n'
                    '  runtime {\n'
                    '    docker: "ubuntu:22.04"\n'
                    '  }\n'
                    '}\n'
                ),
            },
            main_workflow_file='main.wdl',
        )

        assert 'Return code: 0' in result['raw_output'], result['raw_output']

    @pytest.mark.asyncio
    async def test_cwl_bundle_resolves_relative_run_reference(self):
        """Cwltool resolves `run:` references relative to the main file."""
        result = await CWLWorkflowLinter().lint_workflow_bundle(
            workflow_files={
                'main.cwl': (
                    'cwlVersion: v1.2\n'
                    'class: Workflow\n'
                    'inputs: []\n'
                    'outputs: []\n'
                    'steps:\n'
                    '  echo:\n'
                    '    run: tools/echo.cwl\n'
                    '    in: []\n'
                    '    out: []\n'
                ),
                'tools/echo.cwl': VALID_CWL,
            },
            main_workflow_file='main.cwl',
        )

        assert 'Return code: 0' in result['raw_output'], result['raw_output']


class TestRunLinterModule:
    """The helper that every linter call goes through."""

    @patch('subprocess.run')
    def test_runs_in_an_empty_directory_outside_the_bundle(self, mock_run, tmp_path):
        """The working directory is a new empty directory, not the caller's."""
        seen = {}

        def capture(cmd, **kwargs):
            seen['cwd'] = Path(kwargs['cwd'])
            seen['entries'] = list(seen['cwd'].iterdir())
            return MagicMock(stdout='', stderr='', returncode=0)

        mock_run.side_effect = capture

        workflow_linting._run_linter_module('WDL', ['check', str(tmp_path / 'main.wdl')])

        assert seen['entries'] == []
        assert seen['cwd'] != Path.cwd()
        assert tmp_path not in seen['cwd'].parents and seen['cwd'] != tmp_path
        assert not seen['cwd'].exists()

    @patch('subprocess.run')
    def test_uses_safe_path_flag_on_python_3_11_and_later(self, mock_run):
        """`-P` keeps the working directory off sys.path where Python supports it."""
        mock_run.return_value = MagicMock(stdout='', stderr='', returncode=0)

        workflow_linting._run_linter_module('cwltool', ['--validate', '/abs/main.cwl'])

        cmd = mock_run.call_args.args[0]
        expected_flags = ['-P'] if sys.version_info >= (3, 11) else []
        assert cmd == [
            sys.executable,
            *expected_flags,
            '-m',
            'cwltool',
            '--validate',
            '/abs/main.cwl',
        ]
        assert mock_run.call_args.kwargs['timeout'] == workflow_linting.LINTER_TIMEOUT_SECONDS
        assert 'shell' not in mock_run.call_args.kwargs

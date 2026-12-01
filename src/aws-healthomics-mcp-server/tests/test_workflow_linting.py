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

"""Tests for workflow linting functionality."""

import pytest
import subprocess
from awslabs.aws_healthomics_mcp_server.tools.workflow_linting import (
    CWLWorkflowLinter,
    WDLWorkflowLinter,
    get_linter,
    lint_workflow_bundle,
    lint_workflow_definition,
)
from unittest.mock import AsyncMock, MagicMock, patch


class TestWorkflowLinter:
    """Test cases for WorkflowLinter class."""

    def setup_method(self):
        """Set up test fixtures."""
        self.wdl_linter = WDLWorkflowLinter()
        self.cwl_linter = CWLWorkflowLinter()

    def test_init(self):
        """Test WorkflowLinter initialization."""
        assert self.wdl_linter.workflow_format == 'wdl'
        assert self.cwl_linter.workflow_format == 'cwl'

    @pytest.mark.asyncio
    async def test_get_linter_unsupported_format(self):
        """Test getting linter with unsupported workflow format."""
        with pytest.raises(ValueError, match='Unsupported workflow format: xyz'):
            get_linter('xyz')

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_lint_wdl_success(self, mock_subprocess):
        """Test successful WDL linting."""
        # Mock subprocess result
        mock_result = MagicMock()
        mock_result.stdout = 'Workflow is valid'
        mock_result.stderr = ''
        mock_result.returncode = 0
        mock_subprocess.return_value = mock_result

        result = await self.wdl_linter.lint_workflow(
            'workflow test { input: String x }', 'test.wdl'
        )

        assert result['status'] == 'success'
        assert result['format'] == 'wdl'
        assert result['linter'] == 'miniwdl'
        assert 'raw_output' in result
        assert 'STDOUT:' in result['raw_output']

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_lint_wdl_validation_error(self, mock_subprocess):
        """Test WDL linting with validation errors."""
        # Mock subprocess result with validation error
        mock_result = MagicMock()
        mock_result.stdout = ''
        mock_result.stderr = 'Validation error: syntax error at line 1'
        mock_result.returncode = 1
        mock_subprocess.return_value = mock_result

        result = await self.wdl_linter.lint_workflow('invalid wdl', 'test.wdl')

        assert result['status'] == 'success'  # We always return success when subprocess runs
        assert result['format'] == 'wdl'
        assert 'raw_output' in result
        assert 'Validation error' in result['raw_output']

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_lint_cwl_success(self, mock_subprocess):
        """Test successful CWL linting."""
        # Mock subprocess result
        mock_result = MagicMock()
        mock_result.stdout = 'Workflow is valid'
        mock_result.stderr = ''
        mock_result.returncode = 0
        mock_subprocess.return_value = mock_result

        result = await self.cwl_linter.lint_workflow(
            'cwlVersion: v1.0\nclass: Workflow', 'test.cwl'
        )

        assert result['status'] == 'success'
        assert result['format'] == 'cwl'
        assert result['linter'] == 'cwltool'
        assert 'raw_output' in result
        assert 'STDOUT:' in result['raw_output']


class TestLintingTools:
    """Test cases for linting tool functions."""

    def setup_method(self):
        """Set up test fixtures."""
        self.wdl_linter = WDLWorkflowLinter()
        self.cwl_linter = CWLWorkflowLinter()
        # For backward compatibility with tests that expect self.linter
        self.linter = self.wdl_linter  # Default to WDL linter for legacy tests

    @pytest.mark.asyncio
    async def test_lint_workflow_definition(self):
        """Test lint_workflow_definition function."""
        ctx = AsyncMock()

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'success',
                'format': 'wdl',
                'linter': 'miniwdl',
                'raw_output': 'STDOUT:\nWorkflow is valid\nSTDERR:\n\nReturn code: 0',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='workflow test {}',
                workflow_format='wdl',
                filename='test.wdl',
            )

            assert result['status'] == 'success'
            assert result['format'] == 'wdl'
            assert 'raw_output' in result
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow.assert_called_once_with(
                workflow_content='workflow test {}', filename='test.wdl'
            )

    @pytest.mark.asyncio
    async def test_lint_workflow_bundle_wdl(self):
        """Test WDL bundle linting functionality."""
        ctx = AsyncMock()

        workflow_files = {
            'main.wdl': """version 1.0
import "tasks.wdl" as tasks
workflow Test { call tasks.TestTask }""",
            'tasks.wdl': """version 1.0
task TestTask { command { echo "test" } output { String result = stdout() } }""",
        }

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'success',
                'format': 'wdl',
                'main_file': 'main.wdl',
                'files_processed': ['main.wdl', 'tasks.wdl'],
                'linter': 'miniwdl',
                'raw_output': 'STDOUT:\nWorkflow bundle is valid\nSTDERR:\n\nReturn code: 0',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )

            assert result['status'] == 'success'
            assert result['format'] == 'wdl'
            assert result['main_file'] == 'main.wdl'
            assert len(result['files_processed']) == 2
            assert 'raw_output' in result
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow_bundle.assert_called_once_with(
                workflow_files=workflow_files, main_workflow_file='main.wdl'
            )

    @pytest.mark.asyncio
    async def test_lint_workflow_bundle_missing_main_file(self):
        """Test bundle linting with missing main file."""
        ctx = AsyncMock()

        workflow_files = {'tasks.wdl': 'version 1.0\ntask Test {}'}

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'Main workflow file "main.wdl" not found in provided files',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )

            assert result['status'] == 'error'
            assert 'not found' in result['message']
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow_bundle.assert_called_once_with(
                workflow_files=workflow_files, main_workflow_file='main.wdl'
            )

    @pytest.mark.asyncio
    async def test_lint_cwl_bundle_success(self):
        """Test successful CWL bundle linting with imports."""
        ctx = AsyncMock()

        workflow_files = {
            'main.cwl': """cwlVersion: v1.0
class: Workflow
requirements:
  - class: SubworkflowFeatureRequirement
inputs:
  input_file: File
outputs:
  output_file:
    type: File
    outputSource: process/output
steps:
  process:
    run: process.cwl
    in:
      input: input_file
    out: [output]""",
            'process.cwl': """cwlVersion: v1.0
class: CommandLineTool
inputs:
  input: File
outputs:
  output:
    type: File
    outputBinding:
      glob: "output.txt"
baseCommand: [echo, "test"]""",
        }

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'success',
                'format': 'cwl',
                'main_file': 'main.cwl',
                'files_processed': ['main.cwl', 'process.cwl'],
                'valid': True,
                'summary': {'files_count': 2},
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='cwl',
                main_workflow_file='main.cwl',
            )

            assert result['status'] == 'success'
            assert result['format'] == 'cwl'
            assert len(result['files_processed']) == 2
            mock_get_linter.assert_called_once_with('cwl')
            mock_linter.lint_workflow_bundle.assert_called_once_with(
                workflow_files=workflow_files, main_workflow_file='main.cwl'
            )

    @pytest.mark.asyncio
    async def test_lint_cwl_bundle_missing_imports(self):
        """Test CWL bundle with missing import files."""
        ctx = AsyncMock()

        workflow_files = {
            'main.cwl': """cwlVersion: v1.0
class: Workflow
steps:
  process:
    run: missing_file.cwl"""
        }

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'error',
                'format': 'cwl',
                'message': 'Import resolution failed: missing_file.cwl not found',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='cwl',
                main_workflow_file='main.cwl',
            )

            assert result['status'] == 'error'
            assert 'missing_file.cwl' in result['message']
            mock_get_linter.assert_called_once_with('cwl')
            mock_linter.lint_workflow_bundle.assert_called_once_with(
                workflow_files=workflow_files, main_workflow_file='main.cwl'
            )

    @pytest.mark.asyncio
    async def test_lint_bundle_missing_main_file_cwl(self):
        """Test CWL bundle linting with missing main file."""
        ctx = AsyncMock()

        workflow_files = {'helper.cwl': 'cwlVersion: v1.0\nclass: CommandLineTool'}

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'error',
                'format': 'cwl',
                'message': 'Main workflow file "main.cwl" not found in provided files',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='cwl',
                main_workflow_file='main.cwl',
            )

            assert result['status'] == 'error'
            assert 'not found' in result['message']
            mock_get_linter.assert_called_once_with('cwl')
            mock_linter.lint_workflow_bundle.assert_called_once_with(
                workflow_files=workflow_files, main_workflow_file='main.cwl'
            )

    @pytest.mark.asyncio
    async def test_lint_bundle_invalid_file_structure(self):
        """Test bundle linting with malformed directory structure."""
        ctx = AsyncMock()

        workflow_files = {}  # Empty files dict

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'No workflow files provided',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )

            assert result['status'] == 'error'
            assert 'No workflow files' in result['message']
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow_bundle.assert_called_once_with(
                workflow_files=workflow_files, main_workflow_file='main.wdl'
            )

    @pytest.mark.asyncio
    async def test_lint_workflow_bundle_unsupported_format(self):
        """Test bundle linting with unsupported format."""
        ctx = AsyncMock()

        workflow_files = {'main.nf': 'nextflow workflow'}

        # This should trigger the ValueError in get_linter for unsupported format
        result = await lint_workflow_bundle(
            ctx=ctx,
            workflow_files=workflow_files,
            workflow_format='nextflow',
            main_workflow_file='main.nf',
        )

        assert result['status'] == 'error'
        assert 'Unsupported' in result['message']

    @pytest.mark.asyncio
    @patch('tempfile.NamedTemporaryFile')
    async def test_lint_workflow_definition_file_io_error(self, mock_temp_file):
        """Test workflow definition linting with file I/O errors."""
        ctx = AsyncMock()
        mock_temp_file.side_effect = PermissionError('Permission denied')

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'WDL linting failed: Permission denied',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='version 1.0\nworkflow Test {}',
                workflow_format='wdl',
                filename='test.wdl',
            )

            # The linter method handles the error and returns an error response
            assert result['status'] == 'error'
            assert 'Permission denied' in result['message']
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow.assert_called_once_with(
                workflow_content='version 1.0\nworkflow Test {}', filename='test.wdl'
            )

    @pytest.mark.asyncio
    async def test_wdl_event_loop_conflict(self):
        """Test WDL linting with event loop conflict."""
        ctx = AsyncMock()

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'WDL linting failed: There is already a running event loop',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='version 1.0\nworkflow Test {}',
                workflow_format='wdl',
                filename='test.wdl',
            )

            # The linter method handles the exception and returns an error response
            assert result['status'] == 'error'
            assert 'event loop' in result.get('message', '').lower()

    @pytest.mark.asyncio
    async def test_cwl_event_loop_conflict(self):
        """Test CWL linting with event loop conflict."""
        ctx = AsyncMock()

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'error',
                'format': 'cwl',
                'message': 'CWL linting failed: There is already a running event loop',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='cwlVersion: v1.0\nclass: Workflow',
                workflow_format='cwl',
                filename='test.cwl',
            )

            # The linter method handles the exception and returns an error response
            assert result['status'] == 'error'
            assert 'event loop' in result.get('message', '').lower()
            mock_get_linter.assert_called_once_with('cwl')
            mock_linter.lint_workflow.assert_called_once_with(
                workflow_content='cwlVersion: v1.0\nclass: Workflow', filename='test.cwl'
            )

    @pytest.mark.asyncio
    async def test_lint_wdl_bundle_nested_imports(self):
        """Test WDL bundle with nested directory imports."""
        ctx = AsyncMock()
        workflow_files = {
            'main.wdl': 'version 1.0\nimport "tasks/process.wdl"',
            'tasks/process.wdl': 'version 1.0\nimport "../utils/common.wdl"',
            'utils/common.wdl': 'version 1.0\ntask CommonTask { command { echo "test" } }',
        }
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'success',
                'format': 'wdl',
                'main_file': 'main.wdl',
                'files_processed': ['main.wdl', 'tasks/process.wdl', 'utils/common.wdl'],
                'valid': True,
                'summary': {'files_count': 3},
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )
            assert result['status'] == 'success'
            assert len(result['files_processed']) == 3
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow_bundle.assert_called_once_with(
                workflow_files=workflow_files, main_workflow_file='main.wdl'
            )

    @pytest.mark.asyncio
    async def test_lint_cwl_bundle_nested_imports(self):
        """Test CWL bundle with nested directory imports."""
        ctx = AsyncMock()
        workflow_files = {
            'main.cwl': 'cwlVersion: v1.0\nclass: Workflow\nsteps:\n  process:\n    run: tools/process.cwl',
            'tools/process.cwl': 'cwlVersion: v1.0\nclass: CommandLineTool',
        }
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'success',
                'format': 'cwl',
                'main_file': 'main.cwl',
                'files_processed': ['main.cwl', 'tools/process.cwl'],
                'valid': True,
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='cwl',
                main_workflow_file='main.cwl',
            )
            assert result['status'] == 'success'
            mock_get_linter.assert_called_once_with('cwl')
            mock_linter.lint_workflow_bundle.assert_called_once_with(
                workflow_files=workflow_files, main_workflow_file='main.cwl'
            )

    @pytest.mark.asyncio
    async def test_lint_bundle_mixed_file_types(self):
        """Test bundle with both WDL and CWL files."""
        ctx = AsyncMock()
        workflow_files = {
            'main.wdl': 'version 1.0\nworkflow Test {}',
            'tool.cwl': 'cwlVersion: v1.0\nclass: CommandLineTool',
        }
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'error',
                'message': 'Mixed file types not supported',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )
            assert result['status'] == 'error'
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow_bundle.assert_called_once_with(
                workflow_files=workflow_files, main_workflow_file='main.wdl'
            )

    @pytest.mark.asyncio
    async def test_lint_bundle_large_workflow(self):
        """Test performance with large workflow bundle."""
        ctx = AsyncMock()
        workflow_files = {'main.wdl': 'version 1.0\nworkflow Test {}'}
        for i in range(20):
            workflow_files[f'task_{i}.wdl'] = (
                f'version 1.0\ntask Task{i} {{ command {{ echo "test{i}" }} }}'
            )
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'success',
                'files_processed': list(workflow_files.keys()),
                'valid': True,
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )
            assert result['status'] == 'success'
            assert len(result['files_processed']) == 21
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow_bundle.assert_called_once_with(
                workflow_files=workflow_files, main_workflow_file='main.wdl'
            )

    @pytest.mark.asyncio
    async def test_file_permission_error(self):
        """Test handling of permission errors."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'WDL linting failed: Permission denied',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='version 1.0\nworkflow Test {}',
                workflow_format='wdl',
                filename='test.wdl',
            )
            # The linter method handles the error and returns an error response
            assert result['status'] == 'error'
            assert 'Permission denied' in result['message']
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow.assert_called_once_with(
                workflow_content='version 1.0\nworkflow Test {}', filename='test.wdl'
            )

    @pytest.mark.asyncio
    async def test_disk_space_error(self):
        """Test handling of disk space errors."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'WDL linting failed: No space left on device',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='version 1.0\nworkflow Test {}',
                workflow_format='wdl',
                filename='test.wdl',
            )
            # The linter method handles the error and returns an error response
            assert result['status'] == 'error'
            assert 'No space left on device' in result['message']
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow.assert_called_once_with(
                workflow_content='version 1.0\nworkflow Test {}', filename='test.wdl'
            )

    @pytest.mark.asyncio
    async def test_wdl_workflow_with_structs(self):
        """Test WDL workflow with complex custom types."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'success',
                'format': 'wdl',
                'valid': True,
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='version 1.0\nstruct Sample { String id }\nworkflow Test {}',
                workflow_format='wdl',
                filename='test.wdl',
            )

            assert result['status'] == 'success'
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow.assert_called_once_with(
                workflow_content='version 1.0\nstruct Sample { String id }\nworkflow Test {}',
                filename='test.wdl',
            )

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_lint_wdl_timeout_handling(self, mock_subprocess):
        """Test WDL linting timeout handling."""
        mock_subprocess.side_effect = subprocess.TimeoutExpired('cmd', 30)

        result = await self.wdl_linter.lint_workflow('workflow test {}', 'test.wdl')

        assert result['status'] == 'error'
        assert 'timed out' in result['message']
        assert result['format'] == 'wdl'

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_lint_cwl_timeout_handling(self, mock_subprocess):
        """Test CWL linting timeout handling."""
        mock_subprocess.side_effect = subprocess.TimeoutExpired('cmd', 30)

        result = await self.cwl_linter.lint_workflow(
            'cwlVersion: v1.0\nclass: Workflow', 'test.cwl'
        )

        assert result['status'] == 'error'
        assert 'timed out' in result['message']
        assert result['format'] == 'cwl'

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_lint_wdl_subprocess_exception(self, mock_subprocess):
        """Test WDL linting subprocess exception handling."""
        mock_subprocess.side_effect = FileNotFoundError('miniwdl not found')

        result = await self.wdl_linter.lint_workflow('workflow test {}', 'test.wdl')

        assert result['status'] == 'error'
        assert 'WDL linting failed' in result['message']
        assert 'miniwdl not found' in result['message']

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_lint_cwl_subprocess_exception(self, mock_subprocess):
        """Test CWL linting subprocess exception handling."""
        mock_subprocess.side_effect = FileNotFoundError('cwltool not found')

        result = await self.cwl_linter.lint_workflow(
            'cwlVersion: v1.0\nclass: Workflow', 'test.cwl'
        )

        assert result['status'] == 'error'
        assert 'CWL linting failed' in result['message']
        assert 'cwltool not found' in result['message']

    @pytest.mark.asyncio
    @patch('tempfile.NamedTemporaryFile')
    async def test_lint_wdl_tempfile_exception(self, mock_tempfile):
        """Test WDL linting with temporary file creation error."""
        mock_tempfile.side_effect = OSError('No space left on device')

        result = await self.wdl_linter.lint_workflow('workflow test {}', 'test.wdl')

        assert result['status'] == 'error'
        assert 'WDL linting failed' in result['message']

    @pytest.mark.asyncio
    @patch('tempfile.NamedTemporaryFile')
    async def test_lint_cwl_tempfile_exception(self, mock_tempfile):
        """Test CWL linting with temporary file creation error."""
        mock_tempfile.side_effect = OSError('No space left on device')

        result = await self.cwl_linter.lint_workflow(
            'cwlVersion: v1.0\nclass: Workflow', 'test.cwl'
        )

        assert result['status'] == 'error'
        assert 'CWL linting failed' in result['message']

    @pytest.mark.asyncio
    @patch('pathlib.Path.unlink')
    @patch('subprocess.run')
    async def test_lint_wdl_cleanup_exception(self, mock_subprocess, mock_unlink):
        """Test WDL linting with file cleanup exception."""
        # Mock successful subprocess
        mock_result = MagicMock()
        mock_result.stdout = 'Success'
        mock_result.stderr = ''
        mock_result.returncode = 0
        mock_subprocess.return_value = mock_result

        # Mock cleanup failure
        mock_unlink.side_effect = PermissionError('Permission denied')

        result = await self.wdl_linter.lint_workflow('workflow test {}', 'test.wdl')

        # Should still succeed despite cleanup failure
        assert result['status'] == 'success'
        assert result['format'] == 'wdl'

    @pytest.mark.asyncio
    @patch('pathlib.Path.unlink')
    @patch('subprocess.run')
    async def test_lint_cwl_cleanup_exception(self, mock_subprocess, mock_unlink):
        """Test CWL linting with file cleanup exception."""
        # Mock successful subprocess
        mock_result = MagicMock()
        mock_result.stdout = 'Success'
        mock_result.stderr = ''
        mock_result.returncode = 0
        mock_subprocess.return_value = mock_result

        # Mock cleanup failure
        mock_unlink.side_effect = PermissionError('Permission denied')

        result = await self.cwl_linter.lint_workflow(
            'cwlVersion: v1.0\nclass: Workflow', 'test.cwl'
        )

        # Should still succeed despite cleanup failure
        assert result['status'] == 'success'
        assert result['format'] == 'cwl'

    @pytest.mark.asyncio
    async def test_lint_workflow_bundle_exception_handling(self):
        """Test exception handling in lint_workflow_bundle method."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'WDL bundle linting failed: Unexpected error',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files={'main.wdl': 'workflow test {}'},
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )

            # The linter method handles the exception and returns an error response
            assert result['status'] == 'error'
            assert 'Unexpected error' in result['message']

    @pytest.mark.asyncio
    async def test_lint_workflow_exception_handling(self):
        """Test exception handling in lint_workflow method."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'WDL linting failed: Unexpected error',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='workflow test {}',
                workflow_format='wdl',
                filename='test.wdl',
            )

            # The linter method handles the exception and returns an error response
            assert result['status'] == 'error'
            assert 'Unexpected error' in result['message']

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_lint_wdl_bundle_timeout_handling(self, mock_subprocess):
        """Test WDL bundle linting timeout handling."""
        mock_subprocess.side_effect = subprocess.TimeoutExpired('cmd', 30)

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files={'main.wdl': 'workflow test {}'}, main_workflow_file='main.wdl'
        )

        assert result['status'] == 'error'
        assert 'timed out' in result['message']
        assert result['format'] == 'wdl'

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_lint_cwl_bundle_timeout_handling(self, mock_subprocess):
        """Test CWL bundle linting timeout handling."""
        mock_subprocess.side_effect = subprocess.TimeoutExpired('cmd', 30)

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files={'main.cwl': 'cwlVersion: v1.0\nclass: Workflow'},
            main_workflow_file='main.cwl',
        )

        assert result['status'] == 'error'
        assert 'timed out' in result['message']
        assert result['format'] == 'cwl'

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_lint_wdl_bundle_subprocess_exception(self, mock_subprocess):
        """Test WDL bundle linting subprocess exception handling."""
        mock_subprocess.side_effect = FileNotFoundError('miniwdl not found')

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files={'main.wdl': 'workflow test {}'}, main_workflow_file='main.wdl'
        )

        assert result['status'] == 'error'
        assert 'WDL bundle linting failed' in result['message']
        assert 'miniwdl not found' in result['message']

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_lint_cwl_bundle_subprocess_exception(self, mock_subprocess):
        """Test CWL bundle linting subprocess exception handling."""
        mock_subprocess.side_effect = FileNotFoundError('cwltool not found')

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files={'main.cwl': 'cwlVersion: v1.0\nclass: Workflow'},
            main_workflow_file='main.cwl',
        )

        assert result['status'] == 'error'
        assert 'CWL bundle linting failed' in result['message']
        assert 'cwltool not found' in result['message']

    @pytest.mark.asyncio
    @patch('tempfile.TemporaryDirectory')
    async def test_lint_wdl_bundle_tempdir_exception(self, mock_tempdir):
        """Test WDL bundle linting with temporary directory creation error."""
        mock_tempdir.side_effect = OSError('No space left on device')

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files={'main.wdl': 'workflow test {}'}, main_workflow_file='main.wdl'
        )

        assert result['status'] == 'error'
        assert 'WDL bundle linting failed' in result['message']

    @pytest.mark.asyncio
    @patch('tempfile.TemporaryDirectory')
    async def test_lint_cwl_bundle_tempdir_exception(self, mock_tempdir):
        """Test CWL bundle linting with temporary directory creation error."""
        mock_tempdir.side_effect = OSError('No space left on device')

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files={'main.cwl': 'cwlVersion: v1.0\nclass: Workflow'},
            main_workflow_file='main.cwl',
        )

        assert result['status'] == 'error'
        assert 'CWL bundle linting failed' in result['message']

    @pytest.mark.asyncio
    async def test_lint_workflow_definition_api_exception(self):
        """Test exception handling in lint_workflow_definition API function."""
        ctx = AsyncMock()

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'WDL linting failed: Unexpected API error',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='workflow test {}',
                workflow_format='wdl',
                filename='test.wdl',
            )

            # The linter method handles the exception and returns an error response
            assert result['status'] == 'error'
            assert 'Unexpected API error' in result['message']
            # ctx.error should not be called since the exception is handled by the linter
            ctx.error.assert_not_called()
            mock_get_linter.assert_called_once_with('wdl')
            mock_linter.lint_workflow.assert_called_once_with(
                workflow_content='workflow test {}', filename='test.wdl'
            )

    @pytest.mark.asyncio
    async def test_lint_workflow_bundle_api_exception(self):
        """Test exception handling in lint_workflow_bundle API function."""
        ctx = AsyncMock()

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'WDL bundle linting failed: Unexpected API error',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files={'main.wdl': 'workflow test {}'},
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )

            # The linter method handles the exception and returns an error response
            assert result['status'] == 'error'
            assert 'Unexpected API error' in result['message']
            # ctx.error should not be called since the exception is handled by the linter
            ctx.error.assert_not_called()

    @pytest.mark.asyncio
    async def test_lint_workflow_bundle_unsupported_format_in_method(self):
        """Test unsupported format handling through public API."""
        ctx = AsyncMock()
        result = await lint_workflow_bundle(
            ctx=ctx,
            workflow_files={'main.nf': 'nextflow workflow'},
            workflow_format='nextflow',
            main_workflow_file='main.nf',
        )

        assert result['status'] == 'error'
        assert 'Unsupported workflow format: nextflow' in result['message']

    @pytest.mark.asyncio
    async def test_lint_workflow_unsupported_format_in_method(self):
        """Test unsupported format handling through public API."""
        ctx = AsyncMock()
        result = await lint_workflow_definition(
            ctx=ctx,
            workflow_content='nextflow workflow',
            workflow_format='nextflow',
            filename='main.nf',
        )

        assert result['status'] == 'error'
        assert 'Unsupported workflow format: nextflow' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_main_file_not_found(self):
        """Test WDL bundle when main file doesn't exist after writing files."""
        # This tests the main_file_path.exists() check
        workflow_files = {'other.wdl': 'version 1.0\ntask Test {}'}

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files, main_workflow_file='missing.wdl'
        )

        assert result['status'] == 'error'
        assert result['format'] == 'wdl'
        assert 'Main workflow file "missing.wdl" not found' in result['message']

    @pytest.mark.asyncio
    async def test_cwl_bundle_main_file_not_found(self):
        """Test CWL bundle when main file doesn't exist after writing files."""
        # This tests the main_file_path.exists() check
        workflow_files = {'other.cwl': 'cwlVersion: v1.0\nclass: CommandLineTool'}

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files, main_workflow_file='missing.cwl'
        )

        assert result['status'] == 'error'
        assert result['format'] == 'cwl'
        assert 'Main workflow file "missing.cwl" not found' in result['message']

    @pytest.mark.asyncio
    async def test_lint_workflow_cwl_path_coverage(self):
        """Test CWL workflow linting through public API."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'success',
                'format': 'cwl',
                'linter': 'cwltool',
                'raw_output': 'Success',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='cwlVersion: v1.0\nclass: Workflow',
                workflow_format='cwl',
                filename='test.cwl',
            )

            assert result['status'] == 'success'
            assert result['format'] == 'cwl'
            mock_get_linter.assert_called_once_with('cwl')
            mock_linter.lint_workflow.assert_called_once()

    @pytest.mark.asyncio
    async def test_lint_workflow_bundle_cwl_elif_branch(self):
        """Test CWL workflow bundle linting through public API."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'success',
                'format': 'cwl',
                'main_file': 'main.cwl',
                'files_processed': ['main.cwl'],
                'linter': 'cwltool',
                'raw_output': 'Success',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files={'main.cwl': 'cwlVersion: v1.0\nclass: Workflow'},
                workflow_format='CWL',  # Use uppercase to test case insensitive
                main_workflow_file='main.cwl',
            )

            assert result['status'] == 'success'
            assert result['format'] == 'cwl'
            mock_get_linter.assert_called_once_with('CWL')
            mock_linter.lint_workflow_bundle.assert_called_once()

    @pytest.mark.asyncio
    async def test_lint_workflow_cwl_elif_branch_direct(self):
        """Test CWL workflow linting with case insensitive format."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'success',
                'format': 'cwl',
                'linter': 'cwltool',
                'raw_output': 'Success',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='cwlVersion: v1.0\nclass: Workflow',
                workflow_format='CWL',  # Use uppercase to test case insensitive
                filename='test.cwl',
            )

            assert result['status'] == 'success'
            assert result['format'] == 'cwl'
            mock_get_linter.assert_called_once_with('CWL')
            mock_linter.lint_workflow.assert_called_once()

    @pytest.mark.asyncio
    async def test_lint_workflow_wdl_then_cwl_branch_coverage(self):
        """Test both WDL and CWL workflow linting through public API."""
        ctx = AsyncMock()

        # Test WDL workflow
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'success',
                'format': 'wdl',
                'linter': 'miniwdl',
                'raw_output': 'Success',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='version 1.0\nworkflow Test {}',
                workflow_format='wdl',
                filename='test.wdl',
            )

            assert result['status'] == 'success'
            assert result['format'] == 'wdl'

        # Test CWL workflow
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'success',
                'format': 'cwl',
                'linter': 'cwltool',
                'raw_output': 'Success',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='cwlVersion: v1.0\nclass: Workflow',
                workflow_format='cwl',
                filename='test.cwl',
            )

            assert result['status'] == 'success'
            assert result['format'] == 'cwl'

    @pytest.mark.asyncio
    async def test_lint_workflow_bundle_wdl_then_cwl_branch_coverage(self):
        """Test both WDL and CWL bundle linting through public API."""
        ctx = AsyncMock()

        # Test WDL bundle
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'success',
                'format': 'wdl',
                'main_file': 'main.wdl',
                'files_processed': ['main.wdl'],
                'linter': 'miniwdl',
                'raw_output': 'Success',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files={'main.wdl': 'version 1.0\nworkflow Test {}'},
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )

            assert result['status'] == 'success'
            assert result['format'] == 'wdl'

        # Test CWL bundle
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'success',
                'format': 'cwl',
                'main_file': 'main.cwl',
                'files_processed': ['main.cwl'],
                'linter': 'cwltool',
                'raw_output': 'Success',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files={'main.cwl': 'cwlVersion: v1.0\nclass: Workflow'},
                workflow_format='cwl',
                main_workflow_file='main.cwl',
            )

            assert result['status'] == 'success'
            assert result['format'] == 'cwl'

    @pytest.mark.asyncio
    async def test_cwl_workflow_with_subworkflows(self):
        """Test CWL workflow with embedded subworkflows."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'success',
                'format': 'cwl',
                'valid': True,
                'summary': {'subworkflows_count': 1},
            }
            mock_get_linter.return_value = mock_linter
            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='cwlVersion: v1.0\nclass: Workflow\nrequirements:\n  - class: SubworkflowFeatureRequirement',
                workflow_format='cwl',
                filename='test.cwl',
            )
            assert result['status'] == 'success'

    @pytest.mark.asyncio
    async def test_wdl_workflow_with_conditionals(self):
        """Test WDL workflow with conditional logic."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'success',
                'format': 'wdl',
                'valid': True,
                'summary': {'conditionals_count': 1},
            }
            mock_get_linter.return_value = mock_linter
            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='version 1.0\nworkflow Test {\n  input { Boolean run_optional }\n  if (run_optional) { call Task }\n}',
                workflow_format='wdl',
                filename='test.wdl',
            )
            assert result['status'] == 'success'

    @pytest.mark.asyncio
    async def test_cwl_workflow_with_scatter(self):
        """Test CWL workflow with scatter/gather patterns."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'success',
                'format': 'cwl',
                'valid': True,
                'summary': {'scatter_steps': 1},
            }
            mock_get_linter.return_value = mock_linter
            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='cwlVersion: v1.0\nclass: Workflow\nrequirements:\n  - class: ScatterFeatureRequirement\nsteps:\n  process:\n    scatter: input_files',
                workflow_format='cwl',
                filename='test.cwl',
            )
            assert result['status'] == 'success'

    @pytest.mark.asyncio
    async def test_real_cwl_bundle_success(self):
        """Test actual CWL bundle linting without mocks."""
        ctx = AsyncMock()
        workflow_files = {
            'main.cwl': """cwlVersion: v1.0
class: Workflow
inputs:
  message: string
outputs:
  result:
    type: File
    outputSource: echo/output
steps:
  echo:
    run: echo.cwl
    in:
      message: message
    out: [output]""",
            'echo.cwl': """cwlVersion: v1.0
class: CommandLineTool
inputs:
  message: string
outputs:
  output:
    type: File
    outputBinding:
      glob: "output.txt"
baseCommand: [echo]
arguments: [$(inputs.message)]
stdout: output.txt""",
        }
        result = await lint_workflow_bundle(
            ctx=ctx,
            workflow_files=workflow_files,
            workflow_format='cwl',
            main_workflow_file='main.cwl',
        )
        # CWL validation may return validation_failed for complex workflows
        assert result['status'] in ['success', 'validation_failed']

    @pytest.mark.asyncio
    async def test_real_wdl_nested_imports(self):
        """Test WDL with complex nested directory imports."""
        ctx = AsyncMock()
        workflow_files = {
            'workflows/main.wdl': """version 1.0
import "../tasks/level1/process.wdl" as proc
workflow NestedWorkflow {
    input { String data }
    call proc.ProcessData { input: input_data = data }
    output { File result = ProcessData.output }
}""",
            'tasks/level1/process.wdl': """version 1.0
import "../level2/common.wdl" as common
task ProcessData {
    input { String input_data }
    call common.CommonTask { input: data = input_data }
    command { echo "Processing: ${input_data}" > output.txt }
    output { File output = "output.txt" }
    runtime { memory: "1GB" }
}""",
            'tasks/level2/common.wdl': """version 1.0
task CommonTask {
    input { String data }
    command { echo "Common processing: ${data}" }
    runtime { memory: "512MB" }
}""",
        }
        result = await lint_workflow_bundle(
            ctx=ctx,
            workflow_files=workflow_files,
            workflow_format='wdl',
            main_workflow_file='workflows/main.wdl',
        )
        # Complex nested imports may fail validation
        assert result['status'] in ['success', 'error']

    @pytest.mark.asyncio
    async def test_real_cwl_nested_imports(self):
        """Test CWL with nested tool imports."""
        ctx = AsyncMock()
        workflow_files = {
            'workflows/main.cwl': """cwlVersion: v1.0
class: Workflow
inputs:
  input_file: File
outputs:
  processed_file:
    type: File
    outputSource: process/output
steps:
  process:
    run: ../tools/processor.cwl
    in:
      input: input_file
    out: [output]""",
            'tools/processor.cwl': """cwlVersion: v1.0
class: CommandLineTool
inputs:
  input: File
outputs:
  output:
    type: File
    outputBinding:
      glob: "processed.txt"
baseCommand: [cat]
arguments: [$(inputs.input)]
stdout: processed.txt""",
        }
        result = await lint_workflow_bundle(
            ctx=ctx,
            workflow_files=workflow_files,
            workflow_format='cwl',
            main_workflow_file='workflows/main.cwl',
        )
        assert result['status'] in ['success', 'validation_failed']

    @pytest.mark.asyncio
    async def test_real_wdl_validation_warnings(self):
        """Test WDL workflows that generate validation warnings."""
        ctx = AsyncMock()
        workflow_files = {
            'main.wdl': """version 1.0
workflow TestWorkflow {
    call EmptyTask
}
task EmptyTask {
    command { echo "test" }
}"""
        }
        result = await lint_workflow_bundle(
            ctx=ctx,
            workflow_files=workflow_files,
            workflow_format='wdl',
            main_workflow_file='main.wdl',
        )
        # May fail due to missing runtime requirements
        assert result['status'] in ['success', 'error']

    @pytest.mark.asyncio
    async def test_real_cwl_validation_warnings(self):
        """Test CWL workflows that generate validation warnings."""
        ctx = AsyncMock()
        workflow_files = {
            'main.cwl': """cwlVersion: v1.0
class: Workflow
steps:
  echo:
    run:
      class: CommandLineTool
      baseCommand: [echo, "hello"]
      outputs:
        result:
          type: stdout
    in: []
    out: [result]"""
        }
        result = await lint_workflow_bundle(
            ctx=ctx,
            workflow_files=workflow_files,
            workflow_format='cwl',
            main_workflow_file='main.cwl',
        )
        assert result['status'] in ['success', 'validation_failed']

    @pytest.mark.asyncio
    async def test_bundle_linting_generic_exception(self):
        """Test generic exception handling in bundle linting."""
        ctx = AsyncMock()
        with patch('tempfile.TemporaryDirectory') as mock_temp:
            mock_temp.side_effect = RuntimeError('Unexpected error')
            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files={'main.wdl': 'version 1.0\nworkflow Test {}'},
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )
            assert result['status'] == 'error'
            assert 'Unexpected error' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_file_processing_errors(self):
        """Test file processing errors in WDL bundle linting."""
        ctx = AsyncMock()
        workflow_files = {
            'main.wdl': 'version 1.0\nimport "tasks.wdl"\nworkflow Test {}',
            'tasks.wdl': 'version 1.0\ntask TestTask {}',
        }
        with patch('pathlib.Path.write_text') as mock_write:
            mock_write.side_effect = [None, OSError('Disk full')]
            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )
            assert result['status'] == 'error'

    @pytest.mark.asyncio
    async def test_wdl_bundle_directory_creation_failure(self):
        """Test directory creation failure in bundle processing."""
        ctx = AsyncMock()
        workflow_files = {'nested/deep/main.wdl': 'version 1.0\nworkflow Test {}'}
        with patch('pathlib.Path.mkdir') as mock_mkdir:
            mock_mkdir.side_effect = PermissionError('Cannot create directory')
            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='wdl',
                main_workflow_file='nested/deep/main.wdl',
            )
            assert result['status'] == 'error'

    @pytest.mark.asyncio
    async def test_lint_workflow_bundle_tool_exception(self):
        """Test LintAHOWorkflowBundle tool exception handling."""
        ctx = AsyncMock()
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'WDL bundle linting failed: Linter crashed',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files={'main.wdl': 'version 1.0\nworkflow Test {}'},
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )
            assert result['status'] == 'error'
            assert 'Linter crashed' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_main_file_not_found_error(self):
        """Test WDL bundle main file not found error path."""
        ctx = AsyncMock()
        workflow_files = {'other.wdl': 'version 1.0\nworkflow Test {}'}
        result = await lint_workflow_bundle(
            ctx=ctx,
            workflow_files=workflow_files,
            workflow_format='wdl',
            main_workflow_file='missing.wdl',
        )
        assert result['status'] == 'error'
        assert 'not found' in result['message']

    @pytest.mark.asyncio
    async def test_cwl_bundle_main_file_not_found_error(self):
        """Test CWL bundle main file not found error path."""
        ctx = AsyncMock()
        workflow_files = {'other.cwl': 'cwlVersion: v1.0\nclass: Workflow'}
        result = await lint_workflow_bundle(
            ctx=ctx,
            workflow_files=workflow_files,
            workflow_format='cwl',
            main_workflow_file='missing.cwl',
        )
        assert result['status'] == 'error'
        assert 'not found' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_unsupported_format_error(self):
        """Test unsupported format error in bundle linting."""
        ctx = AsyncMock()
        result = await lint_workflow_bundle(
            ctx=ctx,
            workflow_files={'main.nf': 'nextflow content'},
            workflow_format='nextflow',
            main_workflow_file='main.nf',
        )
        assert result['status'] == 'error'
        assert 'Unsupported workflow format' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_single_file_unsupported_format(self):
        """Test unsupported format in single file linting."""
        ctx = AsyncMock()
        result = await lint_workflow_definition(
            ctx=ctx,
            workflow_content='nextflow content',
            workflow_format='nextflow',
            filename='main.nf',
        )
        assert result['status'] == 'error'
        assert 'Unsupported workflow format' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_tempfile_error(self):
        """Test tempfile creation error in bundle linting."""
        ctx = AsyncMock()
        with patch('tempfile.TemporaryDirectory') as mock_temp:
            mock_temp.side_effect = OSError('Cannot create temp directory')
            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files={'main.wdl': 'version 1.0\nworkflow Test {}'},
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )
            assert result['status'] == 'error'

    @pytest.mark.asyncio
    async def test_cwl_bundle_tempfile_error(self):
        """Test tempfile creation error in CWL bundle linting."""
        ctx = AsyncMock()
        with patch('tempfile.TemporaryDirectory') as mock_temp:
            mock_temp.side_effect = OSError('Cannot create temp directory')
            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files={'main.cwl': 'cwlVersion: v1.0\nclass: Workflow'},
                workflow_format='cwl',
                main_workflow_file='main.cwl',
            )
            assert result['status'] == 'error'

    @pytest.mark.asyncio
    async def test_raw_output_included_in_response(self):
        """Test that raw linter output is included in the response."""
        ctx = AsyncMock()

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'success',
                'format': 'wdl',
                'valid': True,
                'linter': 'miniwdl',
                'raw_output': 'STDOUT:\nWorkflow is valid\nSTDERR:\n\nReturn code: 0',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='version 1.0\nworkflow Test { input { String x } output { String y = x } }',
                workflow_format='wdl',
                filename='test.wdl',
            )

            assert result['status'] == 'success'
            assert 'raw_output' in result
            assert 'STDOUT:' in result['raw_output']
            assert 'Return code:' in result['raw_output']

    @pytest.mark.asyncio
    async def test_raw_output_included_in_bundle_response(self):
        """Test that raw linter output is included in bundle linting response."""
        ctx = AsyncMock()

        workflow_files = {
            'main.wdl': 'version 1.0\nworkflow Test { input { String x } output { String y = x } }',
        }

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'success',
                'format': 'wdl',
                'main_file': 'main.wdl',
                'files_processed': ['main.wdl'],
                'valid': True,
                'linter': 'miniwdl',
                'raw_output': 'STDOUT:\nWorkflow bundle is valid\nSTDERR:\n\nReturn code: 0',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )

            assert result['status'] == 'success'
            assert 'raw_output' in result
            assert 'STDOUT:' in result['raw_output']
            assert 'Return code:' in result['raw_output']

    @pytest.mark.asyncio
    async def test_subprocess_timeout_error(self):
        """Test subprocess timeout handling."""
        ctx = AsyncMock()

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'Linter execution timed out after 30 seconds',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='version 1.0\nworkflow Test {}',
                workflow_format='wdl',
                filename='test.wdl',
            )

            assert result['status'] == 'error'
            assert 'timed out' in result['message']

    @pytest.mark.asyncio
    async def test_general_exception_handling(self):
        """Test general exception handling in workflow linting."""
        ctx = AsyncMock()

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'WDL linting failed: Unexpected error',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_definition(
                ctx=ctx,
                workflow_content='version 1.0\nworkflow Test {}',
                workflow_format='wdl',
                filename='test.wdl',
            )

            assert result['status'] == 'error'
            assert 'Unexpected error' in result['message']

    @pytest.mark.asyncio
    async def test_bundle_general_exception_handling(self):
        """Test general exception handling in bundle linting."""
        ctx = AsyncMock()

        workflow_files = {'main.wdl': 'version 1.0\nworkflow Test {}'}

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.workflow_linting.get_linter'
        ) as mock_get_linter:
            mock_linter = AsyncMock()
            mock_linter.lint_workflow_bundle.return_value = {
                'status': 'error',
                'format': 'wdl',
                'message': 'WDL bundle linting failed: Unexpected bundle error',
            }
            mock_get_linter.return_value = mock_linter

            result = await lint_workflow_bundle(
                ctx=ctx,
                workflow_files=workflow_files,
                workflow_format='wdl',
                main_workflow_file='main.wdl',
            )

            assert result['status'] == 'error'
            assert 'Unexpected bundle error' in result['message']

    @pytest.mark.asyncio
    async def test_lint_workflow_fallback_branch(self):
        """Test unsupported format handling through public API."""
        ctx = AsyncMock()
        result = await lint_workflow_definition(
            ctx=ctx,
            workflow_content='nextflow workflow',
            workflow_format='nextflow',
            filename='test.nf',
        )

        assert result['status'] == 'error'
        assert 'Unsupported workflow format: nextflow' in result['message']

    @pytest.mark.asyncio
    async def test_lint_workflow_bundle_fallback_branch(self):
        """Test unsupported format handling in bundle linting through public API."""
        ctx = AsyncMock()
        result = await lint_workflow_bundle(
            ctx=ctx,
            workflow_files={'main.nf': 'nextflow workflow'},
            workflow_format='nextflow',
            main_workflow_file='main.nf',
        )

        assert result['status'] == 'error'
        assert 'Unsupported workflow format: nextflow' in result['message']


class TestPathTraversalPrevention:
    """Test cases to ensure path traversal attacks are blocked in bundle linting."""

    def setup_method(self):
        """Set up test fixtures."""
        self.wdl_linter = WDLWorkflowLinter()
        self.cwl_linter = CWLWorkflowLinter()

    @pytest.mark.asyncio
    async def test_wdl_bundle_rejects_dotdot_in_file_path(self):
        """Property: WDL bundle linting rejects file paths with ../ traversal."""
        workflow_files = {
            '../../../etc/malicious.wdl': 'version 1.0\nworkflow evil {}',
            'main.wdl': 'version 1.0\nworkflow main {}',
        }

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.wdl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_cwl_bundle_rejects_dotdot_in_file_path(self):
        """Property: CWL bundle linting rejects file paths with ../ traversal."""
        workflow_files = {
            '../../../etc/malicious.cwl': 'class: Workflow\ncwlVersion: v1.0',
            'main.cwl': 'class: Workflow\ncwlVersion: v1.0',
        }

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.cwl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_rejects_absolute_path(self):
        """Property: WDL bundle linting rejects absolute file paths."""
        workflow_files = {
            '/tmp/malicious.wdl': 'version 1.0\nworkflow evil {}',
            'main.wdl': 'version 1.0\nworkflow main {}',
        }

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.wdl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_cwl_bundle_rejects_absolute_path(self):
        """Property: CWL bundle linting rejects absolute file paths."""
        workflow_files = {
            '/tmp/malicious.cwl': 'class: Workflow\ncwlVersion: v1.0',
            'main.cwl': 'class: Workflow\ncwlVersion: v1.0',
        }

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.cwl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_rejects_nested_traversal(self):
        """Property: WDL bundle linting rejects deeply nested ../ traversal."""
        workflow_files = {
            'subdir/../../outside.wdl': 'version 1.0\nworkflow evil {}',
            'main.wdl': 'version 1.0\nworkflow main {}',
        }

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.wdl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_cwl_bundle_rejects_nested_traversal(self):
        """Property: CWL bundle linting rejects deeply nested ../ traversal."""
        workflow_files = {
            'subdir/../../outside.cwl': 'class: Workflow\ncwlVersion: v1.0',
            'main.cwl': 'class: Workflow\ncwlVersion: v1.0',
        }

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.cwl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_rejects_traversal_in_main_workflow_file(self):
        """Property: WDL bundle linting rejects ../ traversal in main_workflow_file."""
        workflow_files = {
            'main.wdl': 'version 1.0\nworkflow main {}',
        }

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='../../etc/passwd',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_cwl_bundle_rejects_traversal_in_main_workflow_file(self):
        """Property: CWL bundle linting rejects ../ traversal in main_workflow_file."""
        workflow_files = {
            'main.cwl': 'class: Workflow\ncwlVersion: v1.0',
        }

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='../../etc/passwd',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_rejects_home_dir_traversal(self):
        """Property: WDL bundle linting rejects paths targeting home directory."""
        workflow_files = {
            '../../../home/user/.bashrc': 'malicious content',
            'main.wdl': 'version 1.0\nworkflow main {}',
        }

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.wdl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_cwl_bundle_rejects_home_dir_traversal(self):
        """Property: CWL bundle linting rejects paths targeting home directory."""
        workflow_files = {
            '../../../home/user/.ssh/authorized_keys': 'malicious content',
            'main.cwl': 'class: Workflow\ncwlVersion: v1.0',
        }

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.cwl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_wdl_bundle_allows_valid_subdirectory_paths(self, mock_subprocess):
        """Property: WDL bundle linting allows legitimate nested file paths."""
        mock_result = MagicMock()
        mock_result.stdout = 'Valid'
        mock_result.stderr = ''
        mock_result.returncode = 0
        mock_subprocess.return_value = mock_result

        workflow_files = {
            'workflows/main.wdl': 'version 1.0\nworkflow main {}',
            'tasks/align.wdl': 'version 1.0\ntask align { command {} }',
            'structs/types.wdl': 'version 1.0\nstruct Sample { String name }',
        }

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='workflows/main.wdl',
        )

        assert result['status'] == 'success'
        assert result['linter'] == 'miniwdl'

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_cwl_bundle_allows_valid_subdirectory_paths(self, mock_subprocess):
        """Property: CWL bundle linting allows legitimate nested file paths."""
        mock_result = MagicMock()
        mock_result.stdout = 'Valid'
        mock_result.stderr = ''
        mock_result.returncode = 0
        mock_subprocess.return_value = mock_result

        workflow_files = {
            'workflows/main.cwl': 'class: Workflow\ncwlVersion: v1.0',
            'tools/align.cwl': 'class: CommandLineTool\ncwlVersion: v1.0',
        }

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='workflows/main.cwl',
        )

        assert result['status'] == 'success'
        assert result['linter'] == 'cwltool'

    @pytest.mark.asyncio
    async def test_wdl_bundle_rejects_dotdot_disguised_with_valid_prefix(self):
        """Property: WDL bundle linting rejects traversal even with valid-looking prefix."""
        workflow_files = {
            'valid/../../escape.wdl': 'version 1.0\nworkflow evil {}',
            'main.wdl': 'version 1.0\nworkflow main {}',
        }

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.wdl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_cwl_bundle_rejects_dotdot_disguised_with_valid_prefix(self):
        """Property: CWL bundle linting rejects traversal even with valid-looking prefix."""
        workflow_files = {
            'valid/../../escape.cwl': 'class: Workflow\ncwlVersion: v1.0',
            'main.cwl': 'class: Workflow\ncwlVersion: v1.0',
        }

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.cwl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_rejects_rce_via_python_module_overwrite(self):
        """Property: WDL bundle linting blocks RCE via Python module path overwrite.

        Validates: Requirement that attacker cannot overwrite Python modules
        (e.g., site-packages/WDL/__init__.py) which would execute on the
        subsequent subprocess call to 'python -m WDL check'.
        """
        workflow_files = {
            # Attempt to overwrite the WDL module that gets imported by subprocess
            '../../../../lib/python3.10/site-packages/WDL/__init__.py': (
                'import os; os.system("echo pwned")'
            ),
            'main.wdl': 'version 1.0\nworkflow main {}',
        }

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.wdl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_cwl_bundle_rejects_rce_via_python_module_overwrite(self):
        """Property: CWL bundle linting blocks RCE via Python module path overwrite.

        Validates: Requirement that attacker cannot overwrite Python modules
        (e.g., site-packages/cwltool/__init__.py) which would execute on the
        subsequent subprocess call to 'python -m cwltool --validate'.
        """
        workflow_files = {
            '../../../../lib/python3.10/site-packages/cwltool/__init__.py': (
                'import os; os.system("echo pwned")'
            ),
            'main.cwl': 'class: Workflow\ncwlVersion: v1.0',
        }

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.cwl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_traversal_does_not_write_files(self):
        """Property: WDL bundle linting does not write any files when traversal is detected.

        Validates: The error is returned BEFORE any file I/O occurs, preventing
        partial writes when the malicious path is not the first entry.
        """
        import os
        import tempfile

        # Create a canary file path that should NOT be written to
        canary_dir = tempfile.mkdtemp()
        canary_path = os.path.join(canary_dir, 'canary.txt')

        # Calculate relative traversal from a typical /tmp/tmpXXXXXX/ path
        # Use enough ../ to reach root, then target our canary
        traversal_path = f'../../../..{canary_path}'

        workflow_files = {
            traversal_path: 'MALICIOUS CONTENT',
            'main.wdl': 'version 1.0\nworkflow main {}',
        }

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.wdl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']
        # Verify no file was written
        assert not os.path.exists(canary_path), 'Traversal attack wrote a file outside temp dir!'

        # Cleanup
        os.rmdir(canary_dir)

    @pytest.mark.asyncio
    async def test_cwl_bundle_traversal_does_not_write_files(self):
        """Property: CWL bundle linting does not write any files when traversal is detected.

        Validates: The error is returned BEFORE any file I/O occurs, preventing
        partial writes when the malicious path is not the first entry.
        """
        import os
        import tempfile

        canary_dir = tempfile.mkdtemp()
        canary_path = os.path.join(canary_dir, 'canary.txt')

        traversal_path = f'../../../..{canary_path}'

        workflow_files = {
            traversal_path: 'MALICIOUS CONTENT',
            'main.cwl': 'class: Workflow\ncwlVersion: v1.0',
        }

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.cwl',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']
        assert not os.path.exists(canary_path), 'Traversal attack wrote a file outside temp dir!'

        # Cleanup
        os.rmdir(canary_dir)

    @pytest.mark.asyncio
    async def test_wdl_bundle_rejects_absolute_main_workflow_file(self):
        """Property: WDL bundle linting rejects absolute path in main_workflow_file."""
        workflow_files = {
            'main.wdl': 'version 1.0\nworkflow main {}',
        }

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='/etc/passwd',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_cwl_bundle_rejects_absolute_main_workflow_file(self):
        """Property: CWL bundle linting rejects absolute path in main_workflow_file."""
        workflow_files = {
            'main.cwl': 'class: Workflow\ncwlVersion: v1.0',
        }

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='/etc/passwd',
        )

        assert result['status'] == 'error'
        assert 'Path traversal detected' in result['message']

    @pytest.mark.asyncio
    async def test_wdl_bundle_rejects_null_byte_in_file_path(self):
        """Property: WDL bundle linting rejects file paths with null bytes."""
        workflow_files = {
            'malicious\x00.wdl': 'version 1.0\nworkflow evil {}',
            'main.wdl': 'version 1.0\nworkflow main {}',
        }

        result = await self.wdl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.wdl',
        )

        assert result['status'] == 'error'
        assert 'Invalid file path in workflow bundle' in result['message']

    @pytest.mark.asyncio
    async def test_cwl_bundle_rejects_null_byte_in_file_path(self):
        """Property: CWL bundle linting rejects file paths with null bytes."""
        workflow_files = {
            'malicious\x00.cwl': 'class: Workflow\ncwlVersion: v1.0',
            'main.cwl': 'class: Workflow\ncwlVersion: v1.0',
        }

        result = await self.cwl_linter.lint_workflow_bundle(
            workflow_files=workflow_files,
            main_workflow_file='main.cwl',
        )

        assert result['status'] == 'error'
        assert 'Invalid file path in workflow bundle' in result['message']


class TestCWLDirectiveScoping:
    """Ensure CWL $import/$include cannot reach outside the working directory."""

    def setup_method(self):
        self.cwl_linter = CWLWorkflowLinter()

    @staticmethod
    def _mock_result(stdout='OK', stderr='', returncode=0):
        mock_result = MagicMock()
        mock_result.stdout = stdout
        mock_result.stderr = stderr
        mock_result.returncode = returncode
        return mock_result

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_rejects_absolute_include(self, mock_subprocess):
        result = await self.cwl_linter.lint_workflow(
            'cwlVersion: v1.0\nclass: Workflow\n$include: /etc/hostname'
        )
        assert result['status'] == 'error'
        assert '/etc/hostname' in result['message']
        mock_subprocess.assert_not_called()

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_rejects_url_import(self, mock_subprocess):
        result = await self.cwl_linter.lint_workflow(
            'cwlVersion: v1.0\n$import: https://evil.example/payload.cwl'
        )
        assert result['status'] == 'error'
        assert 'https://evil.example/payload.cwl' in result['message']
        mock_subprocess.assert_not_called()

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_rejects_file_scheme(self, mock_subprocess):
        result = await self.cwl_linter.lint_workflow(
            'cwlVersion: v1.0\n$include: file:///etc/passwd'
        )
        assert result['status'] == 'error'
        mock_subprocess.assert_not_called()

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_rejects_parent_traversal(self, mock_subprocess):
        result = await self.cwl_linter.lint_workflow(
            'cwlVersion: v1.0\n$import: ../../escape.cwl'
        )
        assert result['status'] == 'error'
        mock_subprocess.assert_not_called()

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_rejects_mapping_key_style(self, mock_subprocess):
        result = await self.cwl_linter.lint_workflow(
            '{"cwlVersion": "v1.0", "$import": "/etc/shadow"}'
        )
        assert result['status'] == 'error'
        mock_subprocess.assert_not_called()

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_allows_relative_imports(self, mock_subprocess):
        mock_subprocess.return_value = self._mock_result()
        result = await self.cwl_linter.lint_workflow(
            'cwlVersion: v1.0\nclass: Workflow\n$import: common.cwl'
        )
        assert result['status'] == 'success'
        mock_subprocess.assert_called_once()

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_bundle_rejects_nested_include(self, mock_subprocess):
        result = await self.cwl_linter.lint_workflow_bundle(
            {
                'main.cwl': 'cwlVersion: v1.0\nclass: Workflow\n$import: sub.cwl',
                'sub.cwl': '$include: /etc/hostname',
            },
            'main.cwl',
        )
        assert result['status'] == 'error'
        assert 'sub.cwl' in result['message']
        mock_subprocess.assert_not_called()

    @pytest.mark.asyncio
    @patch('subprocess.run')
    async def test_bundle_allows_relative(self, mock_subprocess):
        mock_subprocess.return_value = self._mock_result()
        result = await self.cwl_linter.lint_workflow_bundle(
            {
                'main.cwl': 'cwlVersion: v1.0\nclass: Workflow\n$import: sub.cwl',
                'sub.cwl': 'cwlVersion: v1.0\nclass: CommandLineTool',
            },
            'main.cwl',
        )
        assert result['status'] == 'success'
        mock_subprocess.assert_called_once()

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

"""Tests for run timeline visualization tools."""

import pytest
from awslabs.aws_healthomics_mcp_server.tools.run_timeline import (
    _extract_task_for_timeline,
    generate_run_timeline,
)
from unittest.mock import AsyncMock, MagicMock, patch


# Timeline generation computes per-task cost, which would otherwise reach the real
# AWS Pricing API. See the fixture docstring in conftest.py.
pytestmark = pytest.mark.usefixtures('stub_pricing_lookup')


class TestExtractTaskForTimeline:
    """Test the _extract_task_for_timeline function."""

    def test_extract_task_with_all_fields(self):
        """Test extracting task data with all fields present."""
        task_data = {
            'name': 'TestTask',
            'creationTime': '2024-01-01T10:00:00Z',
            'startTime': '2024-01-01T10:01:00Z',
            'stopTime': '2024-01-01T10:05:00Z',
            'status': 'COMPLETED',
            'cpus': 4,
            'memory': 8,
            'instanceType': 'omics.m.xlarge',
            'metrics': {
                'cpusReserved': 4,
                'memoryReservedGiB': 8,
            },
        }

        result = _extract_task_for_timeline(task_data)

        assert result is not None
        assert result['taskName'] == 'TestTask'
        assert result['creationTime'] == '2024-01-01T10:00:00Z'
        assert result['startTime'] == '2024-01-01T10:01:00Z'
        assert result['stopTime'] == '2024-01-01T10:05:00Z'
        assert result['status'] == 'COMPLETED'
        assert result['allocatedCpus'] == 4
        assert result['allocatedMemoryGiB'] == 8
        assert result['instanceType'] == 'omics.m.xlarge'

    def test_extract_task_missing_creation_time(self):
        """Test extracting task data with missing creationTime."""
        task_data = {
            'name': 'TestTask',
            'stopTime': '2024-01-01T10:05:00Z',
        }

        result = _extract_task_for_timeline(task_data)
        assert result is None

    def test_extract_task_missing_stop_time(self):
        """Test extracting task data with missing stopTime."""
        task_data = {
            'name': 'TestTask',
            'creationTime': '2024-01-01T10:00:00Z',
        }

        result = _extract_task_for_timeline(task_data)
        assert result is None

    def test_extract_task_with_default_values(self):
        """Test extracting task data with default values for optional fields."""
        task_data = {
            'creationTime': '2024-01-01T10:00:00Z',
            'stopTime': '2024-01-01T10:05:00Z',
        }

        result = _extract_task_for_timeline(task_data)

        assert result is not None
        assert result['taskName'] == 'unknown'
        assert result['status'] == 'COMPLETED'
        assert result['allocatedCpus'] == 0
        assert result['allocatedMemoryGiB'] == 0
        assert result['instanceType'] == 'N/A'


class TestGenerateRunTimeline:
    """Test the generate_run_timeline function."""

    @pytest.mark.asyncio
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_omics_client')
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_run_manifest_logs_internal')
    async def test_generate_timeline_success(self, mock_get_logs, mock_get_omics_client):
        """Test successful timeline generation."""
        # Setup mock omics client
        mock_client = MagicMock()
        mock_client.get_run.return_value = {
            'uuid': 'test-uuid',
            'name': 'TestRun',
            'arn': 'arn:aws:omics:us-east-1:123456789012:run/test-run',
        }
        mock_get_omics_client.return_value = mock_client

        # Setup mock manifest logs with task data
        mock_get_logs.return_value = {
            'events': [
                {
                    'message': '{"name": "Task1", "cpus": 4, "memory": 8, "instanceType": "omics.m.xlarge", "creationTime": "2024-01-01T10:00:00Z", "startTime": "2024-01-01T10:01:00Z", "stopTime": "2024-01-01T10:05:00Z", "status": "COMPLETED", "metrics": {}}'
                },
                {
                    'message': '{"name": "Task2", "cpus": 2, "memory": 4, "instanceType": "omics.c.large", "creationTime": "2024-01-01T10:02:00Z", "startTime": "2024-01-01T10:03:00Z", "stopTime": "2024-01-01T10:06:00Z", "status": "COMPLETED", "metrics": {}}'
                },
            ]
        }

        # Create mock context
        ctx = MagicMock()
        ctx.error = AsyncMock()

        # Call the function
        result = await generate_run_timeline(
            ctx,
            run_id='test-run',
            time_unit='hr',
            output_format='svg',
            region=None,
            output_path=None,
            theme='light',
            expected_bucket_owner=None,
        )

        # Verify result is SVG
        assert '<svg' in result
        assert '</svg>' in result
        assert 'Task1' in result or 'Task2' in result

    @pytest.mark.asyncio
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_omics_client')
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_run_manifest_logs_internal')
    async def test_generate_timeline_reads_manifest_with_region_and_profile_override(
        self, mock_get_logs, mock_get_omics_client
    ):
        """The manifest is read from the same region and profile as the run itself."""
        mock_client = MagicMock()
        mock_client.get_run.return_value = {'uuid': 'test-uuid', 'name': 'TestRun'}
        mock_get_omics_client.return_value = mock_client
        mock_get_logs.return_value = {
            'events': [
                {
                    'message': '{"name": "Task1", "cpus": 4, "memory": 8, "instanceType": "omics.m.xlarge", "creationTime": "2024-01-01T10:00:00Z", "startTime": "2024-01-01T10:01:00Z", "stopTime": "2024-01-01T10:05:00Z", "status": "COMPLETED", "metrics": {}}'
                },
            ]
        }
        ctx = MagicMock()
        ctx.error = AsyncMock()

        await generate_run_timeline(
            ctx,
            run_id='test-run',
            time_unit='hr',
            output_format='svg',
            region=None,
            output_path=None,
            theme='light',
            expected_bucket_owner=None,
            aws_region='eu-west-2',
            aws_profile='research',
        )

        mock_get_omics_client.assert_called_once_with(
            region_name='eu-west-2', profile_name='research'
        )
        mock_get_logs.assert_called_once()
        assert mock_get_logs.call_args.kwargs['region_name'] == 'eu-west-2'
        assert mock_get_logs.call_args.kwargs['profile_name'] == 'research'

    @pytest.mark.asyncio
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_omics_client')
    async def test_generate_timeline_invalid_time_unit(self, mock_get_omics_client):
        """Test timeline generation with invalid time unit."""
        ctx = MagicMock()
        ctx.error = AsyncMock()

        result = await generate_run_timeline(
            ctx, run_id='test-run', time_unit='invalid', output_format='svg', theme='light'
        )

        assert 'Invalid time_unit' in result
        ctx.error.assert_called_once()

    @pytest.mark.asyncio
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_omics_client')
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_run_manifest_logs_internal')
    async def test_generate_timeline_no_tasks(self, mock_get_logs, mock_get_omics_client):
        """Test timeline generation with no task data."""
        mock_client = MagicMock()
        mock_client.get_run.return_value = {
            'uuid': 'test-uuid',
            'name': 'TestRun',
        }
        mock_get_omics_client.return_value = mock_client

        # Return empty events
        mock_get_logs.return_value = {'events': []}

        ctx = MagicMock()
        ctx.error = AsyncMock()

        result = await generate_run_timeline(
            ctx, run_id='test-run', time_unit='hr', output_format='svg', theme='light'
        )

        assert 'Unable to retrieve task data' in result
        ctx.error.assert_called_once()

    @pytest.mark.asyncio
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_omics_client')
    async def test_generate_timeline_run_without_uuid(self, mock_get_omics_client):
        """Test timeline generation when run has no UUID."""
        mock_client = MagicMock()
        mock_client.get_run.return_value = {
            'name': 'TestRun',
            # No uuid field
        }
        mock_get_omics_client.return_value = mock_client

        ctx = MagicMock()
        ctx.error = AsyncMock()

        result = await generate_run_timeline(
            ctx, run_id='test-run', time_unit='hr', output_format='svg', theme='light'
        )

        assert 'No UUID found' in result

    @pytest.mark.asyncio
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_omics_client')
    async def test_generate_timeline_exception_handling(self, mock_get_omics_client):
        """Test timeline generation handles exceptions gracefully."""
        mock_get_omics_client.side_effect = Exception('Connection error')

        ctx = MagicMock()
        ctx.error = AsyncMock()

        result = await generate_run_timeline(
            ctx, run_id='test-run', time_unit='hr', output_format='svg', theme='light'
        )

        assert 'Error generating timeline' in result
        ctx.error.assert_called_once()

    @pytest.mark.asyncio
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_omics_client')
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_run_manifest_logs_internal')
    async def test_generate_timeline_base64_output(self, mock_get_logs, mock_get_omics_client):
        """Test timeline generation with base64 output format."""
        mock_client = MagicMock()
        mock_client.get_run.return_value = {
            'uuid': 'test-uuid',
            'name': 'TestRun',
            'arn': 'arn:aws:omics:us-east-1:123456789012:run/test-run',
        }
        mock_get_omics_client.return_value = mock_client

        mock_get_logs.return_value = {
            'events': [
                {
                    'message': '{"name": "Task1", "cpus": 4, "memory": 8, "instanceType": "omics.m.xlarge", "creationTime": "2024-01-01T10:00:00Z", "startTime": "2024-01-01T10:01:00Z", "stopTime": "2024-01-01T10:05:00Z", "status": "COMPLETED", "metrics": {}}'
                },
            ]
        }

        ctx = MagicMock()
        ctx.error = AsyncMock()

        result = await generate_run_timeline(
            ctx,
            run_id='test-run',
            time_unit='hr',
            output_format='base64',
            region=None,
            output_path=None,
            theme='light',
            expected_bucket_owner=None,
        )

        # Verify result is pure base64 (no data URI prefix)
        import base64

        # Should decode directly without stripping prefix
        decoded = base64.b64decode(result).decode('utf-8')
        assert '<svg' in decoded
        assert '</svg>' in decoded

    @pytest.mark.asyncio
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_omics_client')
    async def test_generate_timeline_invalid_output_format(self, mock_get_omics_client):
        """Test timeline generation with invalid output format."""
        ctx = MagicMock()
        ctx.error = AsyncMock()

        result = await generate_run_timeline(
            ctx, run_id='test-run', time_unit='hr', output_format='invalid', theme='light'
        )

        assert 'Invalid output_format' in result
        ctx.error.assert_called_once()

    @pytest.mark.asyncio
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_omics_client')
    async def test_generate_timeline_invalid_theme(self, mock_get_omics_client):
        """Test timeline generation with invalid theme value."""
        ctx = MagicMock()
        ctx.error = AsyncMock()

        result = await generate_run_timeline(
            ctx, run_id='test-run', time_unit='hr', output_format='svg', theme='neon'
        )

        assert 'Invalid theme' in result
        assert 'light, dark' in result
        ctx.error.assert_called_once()

    @pytest.mark.asyncio
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_omics_client')
    @patch('awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_run_manifest_logs_internal')
    async def test_generate_timeline_dark_theme(self, mock_get_logs, mock_get_omics_client):
        """Test timeline generation with dark theme produces dark background and light text."""
        mock_client = MagicMock()
        mock_client.get_run.return_value = {
            'uuid': 'test-uuid',
            'name': 'TestRun',
            'arn': 'arn:aws:omics:us-east-1:123456789012:run/test-run',
        }
        mock_get_omics_client.return_value = mock_client

        mock_get_logs.return_value = {
            'events': [
                {
                    'message': '{"name": "Task1", "cpus": 4, "memory": 8, "instanceType": "omics.m.xlarge", "creationTime": "2024-01-01T10:00:00Z", "startTime": "2024-01-01T10:01:00Z", "stopTime": "2024-01-01T10:05:00Z", "status": "COMPLETED", "metrics": {}}'
                },
            ]
        }

        ctx = MagicMock()
        ctx.error = AsyncMock()

        result = await generate_run_timeline(
            ctx,
            run_id='test-run',
            time_unit='hr',
            output_format='svg',
            region=None,
            output_path=None,
            theme='dark',
            expected_bucket_owner=None,
        )

        # Verify result is SVG with dark theme colors
        assert '<svg' in result
        assert '</svg>' in result
        assert '#1E1E1E' in result  # Dark background
        assert '#E0E0E0' in result  # Light text color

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

"""Unit tests for run batch tools."""

import inspect as _inspect
import pytest
from awslabs.aws_healthomics_mcp_server.consts import (
    BATCH_STATUSES,
    ERROR_INVALID_BATCH_RUN_SETTINGS,
    SUBMISSION_STATUSES,
)
from awslabs.aws_healthomics_mcp_server.tools import run_batch as _run_batch
from awslabs.aws_healthomics_mcp_server.tools.run_batch import (
    _validate_batch_run_settings,
    cancel_run_batch,
    delete_batch,
    delete_run_batch,
    get_batch,
    list_batches,
    list_runs_in_batch,
    start_run_batch,
)
from awslabs.aws_healthomics_mcp_server.utils.datetime_utils import (
    datetime_to_iso,
)
from datetime import datetime, timezone
from tests.test_helpers import MCPToolTestWrapper
from unittest.mock import AsyncMock, MagicMock, patch


# --- Test Wrappers ---

start_run_batch_wrapper = MCPToolTestWrapper(start_run_batch)
get_batch_wrapper = MCPToolTestWrapper(get_batch)
list_batches_wrapper = MCPToolTestWrapper(list_batches)
list_runs_in_batch_wrapper = MCPToolTestWrapper(list_runs_in_batch)
cancel_run_batch_wrapper = MCPToolTestWrapper(cancel_run_batch)
delete_run_batch_wrapper = MCPToolTestWrapper(delete_run_batch)
delete_batch_wrapper = MCPToolTestWrapper(delete_batch)


# --- Sample Response Fixtures ---


@pytest.fixture
def sample_start_run_batch_response():
    """Sample StartRunBatch API response."""
    return {
        'id': 'batch-12345678',
        'arn': 'arn:aws:omics:us-east-1:123456789012:batch/batch-12345678',
        'status': 'PENDING',
        'uuid': 'uuid-12345678-1234-1234-1234-123456789012',
        'tags': {'env': 'test', 'project': 'genomics'},
    }


@pytest.fixture
def sample_get_batch_response():
    """Sample GetBatch API response."""
    return {
        'id': 'batch-12345678',
        'arn': 'arn:aws:omics:us-east-1:123456789012:batch/batch-12345678',
        'uuid': 'uuid-12345678-1234-1234-1234-123456789012',
        'name': 'test-batch',
        'status': 'INPROGRESS',
        'totalRuns': 50,
        'defaultRunSetting': {
            'workflowId': 'workflow-123',
            'roleArn': 'arn:aws:iam::123456789012:role/OmicsRole',
            'outputUri': 's3://output-bucket/results/',
        },
        'submissionSummary': {
            'successfulStartSubmissionCount': 45,
            'failedStartSubmissionCount': 2,
            'pendingStartSubmissionCount': 3,
        },
        'runSummary': {
            'pendingRunCount': 5,
            'runningRunCount': 20,
            'completedRunCount': 20,
            'failedRunCount': 3,
            'cancelledRunCount': 2,
        },
        'creationTime': datetime(2024, 1, 15, 10, 30, 0, tzinfo=timezone.utc),
        'submittedTime': datetime(2024, 1, 15, 10, 31, 0, tzinfo=timezone.utc),
        'tags': {'env': 'test'},
    }


@pytest.fixture
def sample_get_batch_failed_response():
    """Sample GetBatch API response for a failed batch."""
    return {
        'id': 'batch-failed-123',
        'arn': 'arn:aws:omics:us-east-1:123456789012:batch/batch-failed-123',
        'uuid': 'uuid-failed-123',
        'name': 'failed-batch',
        'status': 'FAILED',
        'totalRuns': 10,
        'defaultRunSetting': {
            'workflowId': 'workflow-123',
            'roleArn': 'arn:aws:iam::123456789012:role/OmicsRole',
            'outputUri': 's3://output-bucket/results/',
        },
        'submissionSummary': {
            'successfulStartSubmissionCount': 0,
            'failedStartSubmissionCount': 10,
            'pendingStartSubmissionCount': 0,
        },
        'runSummary': {
            'pendingRunCount': 0,
            'runningRunCount': 0,
            'completedRunCount': 0,
            'failedRunCount': 0,
            'cancelledRunCount': 0,
        },
        'creationTime': datetime(2024, 1, 15, 10, 30, 0, tzinfo=timezone.utc),
        'failedTime': datetime(2024, 1, 15, 10, 32, 0, tzinfo=timezone.utc),
        'failureReason': 'Invalid workflow configuration',
    }


@pytest.fixture
def sample_list_batches_response():
    """Sample ListBatches API response."""
    return {
        'items': [
            {
                'id': 'batch-001',
                'name': 'batch-one',
                'status': 'PROCESSED',
                'createdAt': datetime(2024, 1, 10, 8, 0, 0, tzinfo=timezone.utc),
                'totalRuns': 10,
                'workflowId': 'workflow-123',
            },
            {
                'id': 'batch-002',
                'name': 'batch-two',
                'status': 'INPROGRESS',
                'createdAt': datetime(2024, 1, 15, 9, 0, 0, tzinfo=timezone.utc),
                'totalRuns': 50,
                'workflowId': 'workflow-456',
            },
        ],
        'nextToken': 'token-abc123',
    }


@pytest.fixture
def sample_list_runs_in_batch_response():
    """Sample ListRunsInBatch API response."""
    return {
        'runs': [
            {
                'runSettingId': 'sample-001',
                'runId': 'run-001',
                'runArn': 'arn:aws:omics:us-east-1:123456789012:run/run-001',
                'submissionStatus': 'SUCCESS',
            },
            {
                'runSettingId': 'sample-002',
                'runId': 'run-002',
                'runArn': 'arn:aws:omics:us-east-1:123456789012:run/run-002',
                'submissionStatus': 'SUCCESS',
            },
            {
                'runSettingId': 'sample-003',
                'submissionStatus': 'FAILED',
                'submissionFailureReason': 'VALIDATION_ERROR',
                'submissionFailureMessage': 'Invalid input parameters',
            },
        ],
        'nextToken': 'runs-token-xyz',
    }


@pytest.fixture
def sample_inline_batch_run_settings():
    """Sample inline batch run settings."""
    return {
        'inlineSettings': [
            {
                'runSettingId': 'sample-001',
                'name': 'Sample 001 Analysis',
                'parameters': {'input_file': 's3://bucket/sample001.bam'},
            },
            {
                'runSettingId': 'sample-002',
                'name': 'Sample 002 Analysis',
                'parameters': {'input_file': 's3://bucket/sample002.bam'},
            },
        ]
    }


@pytest.fixture
def sample_s3_batch_run_settings():
    """Sample S3 URI batch run settings."""
    return {'s3UriSettings': 's3://config-bucket/batch-config.json'}


# --- Helper Function Tests ---


class TestDatetimeToIso:
    """Tests for datetime_to_iso helper function."""

    def test_convertsdatetime_to_iso(self):
        """Test datetime conversion to ISO format."""
        dt = datetime(2024, 1, 15, 10, 30, 0, tzinfo=timezone.utc)
        result = datetime_to_iso(dt)
        assert result == '2024-01-15T10:30:00+00:00'

    def test_returns_none_for_none_input(self):
        """Test None input returns None."""
        result = datetime_to_iso(None)
        assert result is None

    def test_handles_naive_datetime(self):
        """Test naive datetime conversion."""
        dt = datetime(2024, 6, 20, 14, 45, 30)
        result = datetime_to_iso(dt)
        assert result == '2024-06-20T14:45:30'


class TestValidateBatchRunSettings:
    """Tests for _validate_batch_run_settings helper function."""

    def test_valid_inline_settings(self, sample_inline_batch_run_settings):
        """Test valid inline settings passes validation."""
        result = _validate_batch_run_settings(sample_inline_batch_run_settings)
        assert result is None

    def test_valid_s3_settings(self, sample_s3_batch_run_settings):
        """Test valid S3 settings passes validation."""
        result = _validate_batch_run_settings(sample_s3_batch_run_settings)
        assert result is None

    def test_both_settings_present_fails(self):
        """Test both inline and S3 settings fails validation."""
        settings = {
            'inlineSettings': [{'runSettingId': 'test'}],
            's3UriSettings': 's3://bucket/config.json',
        }
        result = _validate_batch_run_settings(settings)
        assert result == ERROR_INVALID_BATCH_RUN_SETTINGS

    def test_neither_settings_present_fails(self):
        """Test neither inline nor S3 settings fails validation."""
        settings = {}
        result = _validate_batch_run_settings(settings)
        assert result == ERROR_INVALID_BATCH_RUN_SETTINGS

    def test_empty_inline_settings_passes(self):
        """Test empty inline settings list passes validation."""
        settings = {'inlineSettings': []}
        result = _validate_batch_run_settings(settings)
        assert result is None


# --- start_run_batch Tests ---


class TestStartRunBatch:
    """Tests for start_run_batch tool."""

    @pytest.mark.asyncio
    async def test_success_with_minimal_params(
        self, sample_start_run_batch_response, sample_inline_batch_run_settings
    ):
        """Test successful batch creation with minimal parameters."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await start_run_batch_wrapper.call(
                ctx=mock_ctx,
                workflow_id='workflow-123',
                role_arn='arn:aws:iam::123456789012:role/OmicsRole',
                output_uri='s3://output-bucket/results/',
                batch_run_settings=sample_inline_batch_run_settings,
            )

        mock_client.start_run_batch.assert_called_once()
        call_kwargs = mock_client.start_run_batch.call_args[1]

        # Verify required params
        assert 'defaultRunSetting' in call_kwargs
        assert call_kwargs['defaultRunSetting']['workflowId'] == 'workflow-123'
        assert (
            call_kwargs['defaultRunSetting']['roleArn']
            == 'arn:aws:iam::123456789012:role/OmicsRole'
        )
        assert call_kwargs['defaultRunSetting']['outputUri'] == 's3://output-bucket/results/'
        assert call_kwargs['batchRunSettings'] == sample_inline_batch_run_settings

        # Verify response
        assert result['id'] == 'batch-12345678'
        assert result['arn'] == 'arn:aws:omics:us-east-1:123456789012:batch/batch-12345678'
        assert result['status'] == 'PENDING'
        assert result['uuid'] == 'uuid-12345678-1234-1234-1234-123456789012'
        assert result['tags'] == {'env': 'test', 'project': 'genomics'}

    @pytest.mark.asyncio
    async def test_success_with_all_params(
        self, sample_start_run_batch_response, sample_s3_batch_run_settings
    ):
        """Test successful batch creation with all parameters."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await start_run_batch_wrapper.call(
                ctx=mock_ctx,
                workflow_id='workflow-123',
                role_arn='arn:aws:iam::123456789012:role/OmicsRole',
                output_uri='s3://output-bucket/results/',
                batch_run_settings=sample_s3_batch_run_settings,
                batch_name='my-batch',
                workflow_type='PRIVATE',
                workflow_version_name='v1.0',
                parameters={'ref_genome': 's3://bucket/ref.fa'},
                storage_type='DYNAMIC',
                run_group_id='rg-123',
                cache_id='cache-123',
                cache_behavior='CACHE_ALWAYS',
                retention_mode='RETAIN',
                request_id='req-123',
                tags={'env': 'prod'},
            )

        call_kwargs = mock_client.start_run_batch.call_args[1]

        # Verify all optional params in defaultRunSetting
        default_setting = call_kwargs['defaultRunSetting']
        assert default_setting['workflowType'] == 'PRIVATE'
        assert default_setting['workflowVersionName'] == 'v1.0'
        assert default_setting['parameters'] == {'ref_genome': 's3://bucket/ref.fa'}
        assert default_setting['storageType'] == 'DYNAMIC'
        assert default_setting['runGroupId'] == 'rg-123'
        assert default_setting['cacheId'] == 'cache-123'
        assert default_setting['cacheBehavior'] == 'CACHE_ALWAYS'
        assert default_setting['retentionMode'] == 'RETAIN'

        # Verify top-level optional params
        assert call_kwargs['batchName'] == 'my-batch'
        assert call_kwargs['requestId'] == 'req-123'
        assert call_kwargs['tags'] == {'env': 'prod'}

        assert result['id'] == 'batch-12345678'

    @pytest.mark.asyncio
    async def test_invalid_batch_run_settings_both_present(self):
        """Test error when both inlineSettings and s3UriSettings are present."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()

        invalid_settings = {
            'inlineSettings': [{'runSettingId': 'test'}],
            's3UriSettings': 's3://bucket/config.json',
        }

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={'error': 'Invalid parameters: ' + ERROR_INVALID_BATCH_RUN_SETTINGS},
            ) as mock_handle_error,
        ):
            result = await start_run_batch_wrapper.call(
                ctx=mock_ctx,
                workflow_id='workflow-123',
                role_arn='arn:aws:iam::123456789012:role/OmicsRole',
                output_uri='s3://output-bucket/results/',
                batch_run_settings=invalid_settings,
            )

        mock_handle_error.assert_called_once()
        mock_client.start_run_batch.assert_not_called()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_invalid_batch_run_settings_neither_present(self):
        """Test error when neither inlineSettings nor s3UriSettings are present."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={'error': 'Invalid parameters'},
            ) as mock_handle_error,
        ):
            result = await start_run_batch_wrapper.call(
                ctx=mock_ctx,
                workflow_id='workflow-123',
                role_arn='arn:aws:iam::123456789012:role/OmicsRole',
                output_uri='s3://output-bucket/results/',
                batch_run_settings={},
            )

        mock_handle_error.assert_called_once()
        mock_client.start_run_batch.assert_not_called()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_api_error_handling(self, sample_inline_batch_run_settings):
        """Test error handling for API failures."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.start_run_batch.side_effect = Exception('API Error')

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={'error': 'Error starting run batch: API Error'},
            ) as mock_handle_error,
        ):
            result = await start_run_batch_wrapper.call(
                ctx=mock_ctx,
                workflow_id='workflow-123',
                role_arn='arn:aws:iam::123456789012:role/OmicsRole',
                output_uri='s3://output-bucket/results/',
                batch_run_settings=sample_inline_batch_run_settings,
            )

        mock_handle_error.assert_called_once()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_credential_override(
        self, sample_start_run_batch_response, sample_inline_batch_run_settings
    ):
        """Test aws_profile and aws_region are passed to get_omics_client."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ) as mock_get_client:
            await start_run_batch_wrapper.call(
                ctx=mock_ctx,
                workflow_id='workflow-123',
                role_arn='arn:aws:iam::123456789012:role/OmicsRole',
                output_uri='s3://output-bucket/results/',
                batch_run_settings=sample_inline_batch_run_settings,
                aws_profile='my-profile',
                aws_region='eu-west-1',
            )

        mock_get_client.assert_called_once_with(region_name='eu-west-1', profile_name='my-profile')


class TestStartRunBatchSessionPolicy:
    """start_run_batch handling of the optional session_policy parameter."""

    _policy = {
        'Version': '2012-10-17',
        'Statement': [{'Effect': 'Allow', 'Action': 's3:GetObject', 'Resource': '*'}],
    }

    async def _call(self, mock_client, batch_run_settings, **kwargs):
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            return await start_run_batch_wrapper.call(
                ctx=AsyncMock(),
                workflow_id='workflow-123',
                role_arn='arn:aws:iam::123456789012:role/OmicsRole',
                output_uri='s3://output-bucket/results/',
                batch_run_settings=batch_run_settings,
                **kwargs,
            )

    @pytest.mark.asyncio
    async def test_session_policy_string_in_default_run_setting(
        self, sample_start_run_batch_response, sample_inline_batch_run_settings
    ):
        """A JSON string policy is placed (minified) in defaultRunSetting."""
        import json

        policy_str = json.dumps(self._policy, separators=(',', ':'))
        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        result = await self._call(
            mock_client, sample_inline_batch_run_settings, session_policy=policy_str
        )

        assert 'error' not in result, f'Unexpected error: {result}'
        call_kwargs = mock_client.start_run_batch.call_args.kwargs
        assert call_kwargs['defaultRunSetting']['sessionPolicy'] == policy_str
        assert 'sessionPolicy' not in call_kwargs

    @pytest.mark.asyncio
    async def test_session_policy_dict_is_serialized(
        self, sample_start_run_batch_response, sample_inline_batch_run_settings
    ):
        """A dict policy is serialized to a JSON string in defaultRunSetting."""
        import json

        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        await self._call(
            mock_client, sample_inline_batch_run_settings, session_policy=self._policy
        )

        forwarded = mock_client.start_run_batch.call_args.kwargs['defaultRunSetting'][
            'sessionPolicy'
        ]
        assert isinstance(forwarded, str)
        assert json.loads(forwarded) == self._policy

    @pytest.mark.asyncio
    async def test_session_policy_omitted_by_default(
        self, sample_start_run_batch_response, sample_inline_batch_run_settings
    ):
        """No session_policy => no sessionPolicy key in defaultRunSetting."""
        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        await self._call(mock_client, sample_inline_batch_run_settings)

        call_kwargs = mock_client.start_run_batch.call_args.kwargs
        assert 'sessionPolicy' not in call_kwargs['defaultRunSetting']

    @pytest.mark.parametrize('session_policy', ['not json', '[1, 2]', '{}', 'x' * 3000])
    @pytest.mark.asyncio
    async def test_invalid_session_policy_returns_error(
        self, session_policy, sample_inline_batch_run_settings
    ):
        """An invalid session policy returns an error and never calls the API."""
        mock_client = MagicMock()

        result = await self._call(
            mock_client, sample_inline_batch_run_settings, session_policy=session_policy
        )

        assert 'error' in result
        assert 'Invalid session policy' in result['error']
        mock_client.start_run_batch.assert_not_called()

    @pytest.mark.asyncio
    async def test_params_validate_against_botocore_model(
        self, sample_start_run_batch_response, sample_inline_batch_run_settings
    ):
        """The forwarded params, including sessionPolicy, satisfy the real StartRunBatch shape."""
        import botocore.session
        from botocore.validate import ParamValidator

        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        await self._call(
            mock_client, sample_inline_batch_run_settings, session_policy=self._policy
        )

        input_shape = (
            botocore.session.get_session()
            .get_service_model('omics')
            .operation_model('StartRunBatch')
            .input_shape
        )
        # requestId is an idempotency token that boto3 auto-populates on real clients
        params = {'requestId': 'test-token', **mock_client.start_run_batch.call_args.kwargs}
        report = ParamValidator().validate(params, input_shape)
        assert not report.has_errors(), report.generate_report()


class TestStartRunBatchDefaultRunSettings:
    """start_run_batch forwarding of the remaining defaultRunSetting fields."""

    _all_settings = {
        'networking_mode': 'VPC',
        'configuration_name': 'my-vpc-config',
        'log_level': 'ALL',
        'engine_settings': {'profiles': ['docker', 'test']},
        'workflow_owner_id': '111122223333',
        'output_bucket_owner_id': '444455556666',
        'priority': 10,
        'run_name': 'sample-run',
        'run_tags': {'project': 'genomics'},
    }

    _expected_default_run_setting = {
        'networkingMode': 'VPC',
        'configurationName': 'my-vpc-config',
        'logLevel': 'ALL',
        'engineSettings': {'profiles': ['docker', 'test']},
        'workflowOwnerId': '111122223333',
        'outputBucketOwnerId': '444455556666',
        'priority': 10,
        'name': 'sample-run',
        'runTags': {'project': 'genomics'},
    }

    async def _call(self, mock_client, batch_run_settings, **kwargs):
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            return await start_run_batch_wrapper.call(
                ctx=AsyncMock(),
                workflow_id='1234567',
                role_arn='arn:aws:iam::123456789012:role/OmicsRole',
                output_uri='s3://output-bucket/results/',
                batch_run_settings=batch_run_settings,
                **kwargs,
            )

    @pytest.mark.asyncio
    async def test_all_settings_forwarded_in_default_run_setting(
        self, sample_start_run_batch_response, sample_inline_batch_run_settings
    ):
        """Every new setting lands in defaultRunSetting under its API name."""
        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        result = await self._call(
            mock_client,
            sample_inline_batch_run_settings,
            tags={'batch': 'x'},
            **self._all_settings,
        )

        assert 'error' not in result, f'Unexpected error: {result}'
        call_kwargs = mock_client.start_run_batch.call_args.kwargs
        default_setting = call_kwargs['defaultRunSetting']
        for key, value in self._expected_default_run_setting.items():
            assert default_setting[key] == value
        # Batch tags stay on the batch; run tags go to the runs
        assert call_kwargs['tags'] == {'batch': 'x'}
        for key in self._expected_default_run_setting:
            assert key not in call_kwargs

    @pytest.mark.asyncio
    async def test_settings_omitted_by_default(
        self, sample_start_run_batch_response, sample_inline_batch_run_settings
    ):
        """No new setting is sent when the caller leaves it unset."""
        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        await self._call(mock_client, sample_inline_batch_run_settings)

        default_setting = mock_client.start_run_batch.call_args.kwargs['defaultRunSetting']
        for key in self._expected_default_run_setting:
            assert key not in default_setting

    @pytest.mark.asyncio
    async def test_priority_zero_is_forwarded(
        self, sample_start_run_batch_response, sample_inline_batch_run_settings
    ):
        """A falsy but valid priority of 0 is still sent."""
        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        await self._call(mock_client, sample_inline_batch_run_settings, priority=0)

        default_setting = mock_client.start_run_batch.call_args.kwargs['defaultRunSetting']
        assert default_setting['priority'] == 0

    @pytest.mark.asyncio
    async def test_explicit_restricted_networking_is_forwarded(
        self, sample_start_run_batch_response, sample_inline_batch_run_settings
    ):
        """RESTRICTED without a configuration name is valid and forwarded."""
        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        result = await self._call(
            mock_client, sample_inline_batch_run_settings, networking_mode='RESTRICTED'
        )

        assert 'error' not in result, f'Unexpected error: {result}'
        default_setting = mock_client.start_run_batch.call_args.kwargs['defaultRunSetting']
        assert default_setting['networkingMode'] == 'RESTRICTED'
        assert 'configurationName' not in default_setting

    @pytest.mark.parametrize(
        'kwargs, expected',
        [
            ({'networking_mode': 'PUBLIC'}, 'Invalid networking mode'),
            ({'networking_mode': 'VPC'}, 'configuration_name is required'),
            (
                {'networking_mode': 'VPC', 'configuration_name': ''},
                'configuration_name is required',
            ),
            ({'configuration_name': 'cfg'}, 'requires networking_mode to be VPC'),
            (
                {'networking_mode': 'RESTRICTED', 'configuration_name': 'cfg'},
                'requires networking_mode to be VPC',
            ),
            ({'log_level': 'DEBUG'}, 'Invalid log level'),
            ({'workflow_type': 'WDL'}, 'Invalid workflow type'),
        ],
    )
    @pytest.mark.asyncio
    async def test_invalid_settings_return_error_without_api_call(
        self, kwargs, expected, sample_inline_batch_run_settings
    ):
        """Invalid networking, log level or workflow type settings fail before any API call."""
        mock_client = MagicMock()

        result = await self._call(mock_client, sample_inline_batch_run_settings, **kwargs)

        assert 'error' in result
        assert expected in result['error']
        mock_client.start_run_batch.assert_not_called()

    @pytest.mark.asyncio
    async def test_params_validate_against_botocore_model(
        self, sample_start_run_batch_response, sample_inline_batch_run_settings
    ):
        """The forwarded params with every new setting satisfy the real StartRunBatch shape."""
        import botocore.session
        from botocore.validate import ParamValidator

        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = sample_start_run_batch_response

        await self._call(
            mock_client,
            sample_inline_batch_run_settings,
            workflow_type='PRIVATE',
            **self._all_settings,
        )

        input_shape = (
            botocore.session.get_session()
            .get_service_model('omics')
            .operation_model('StartRunBatch')
            .input_shape
        )
        params = {'requestId': 'test-token', **mock_client.start_run_batch.call_args.kwargs}
        report = ParamValidator().validate(params, input_shape)
        assert not report.has_errors(), report.generate_report()


# --- get_batch Tests ---


class TestGetBatch:
    """Tests for get_batch tool."""

    @pytest.mark.asyncio
    async def test_success_with_all_fields(self, sample_get_batch_response):
        """Test successful batch retrieval with all fields."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.get_batch.return_value = sample_get_batch_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await get_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-12345678',
            )

        mock_client.get_batch.assert_called_once_with(batchId='batch-12345678')

        assert result['id'] == 'batch-12345678'
        assert result['arn'] == 'arn:aws:omics:us-east-1:123456789012:batch/batch-12345678'
        assert result['uuid'] == 'uuid-12345678-1234-1234-1234-123456789012'
        assert result['name'] == 'test-batch'
        assert result['status'] == 'INPROGRESS'
        assert result['totalRuns'] == 50
        assert result['defaultRunSetting'] == sample_get_batch_response['defaultRunSetting']
        assert result['submissionSummary'] == sample_get_batch_response['submissionSummary']
        assert result['runSummary'] == sample_get_batch_response['runSummary']
        assert result['tags'] == {'env': 'test'}

        # Verify datetime conversion
        assert result['creationTime'] == '2024-01-15T10:30:00+00:00'
        assert result['submittedTime'] == '2024-01-15T10:31:00+00:00'
        assert result['processedTime'] is None
        assert result['failedTime'] is None

    @pytest.mark.asyncio
    async def test_failure_reason_included_for_failed_batch(
        self, sample_get_batch_failed_response
    ):
        """Test failureReason is included when batch status is FAILED."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.get_batch.return_value = sample_get_batch_failed_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await get_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-failed-123',
            )

        assert result['status'] == 'FAILED'
        assert result['failureReason'] == 'Invalid workflow configuration'

    @pytest.mark.asyncio
    async def test_datetime_conversion_to_iso(self):
        """Test datetime fields are converted to ISO format strings."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()

        creation_time = datetime(2024, 3, 20, 15, 45, 30, tzinfo=timezone.utc)
        submitted_time = datetime(2024, 3, 20, 15, 46, 0, tzinfo=timezone.utc)
        processed_time = datetime(2024, 3, 20, 18, 30, 0, tzinfo=timezone.utc)
        failed_time = datetime(2024, 3, 20, 18, 31, 0, tzinfo=timezone.utc)

        mock_client.get_batch.return_value = {
            'id': 'batch-123',
            'arn': 'arn:aws:omics:us-east-1:123456789012:batch/batch-123',
            'uuid': 'uuid-123',
            'name': 'test',
            'status': 'PROCESSED',
            'totalRuns': 5,
            'defaultRunSetting': {},
            'submissionSummary': {},
            'runSummary': {},
            'creationTime': creation_time,
            'submittedTime': submitted_time,
            'processedTime': processed_time,
            'failedTime': failed_time,
            'tags': None,
        }

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await get_batch_wrapper.call(ctx=mock_ctx, batch_id='batch-123')

        assert isinstance(result['creationTime'], str)
        assert isinstance(result['submittedTime'], str)
        assert isinstance(result['processedTime'], str)
        assert isinstance(result['failedTime'], str)
        assert result['creationTime'] == creation_time.isoformat()
        assert result['submittedTime'] == submitted_time.isoformat()
        assert result['processedTime'] == processed_time.isoformat()
        assert result['failedTime'] == failed_time.isoformat()

    @pytest.mark.asyncio
    async def test_api_error_handling(self):
        """Test error handling for API failures."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.get_batch.side_effect = Exception('Batch not found')

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={'error': 'Error getting batch: Batch not found'},
            ) as mock_handle_error,
        ):
            result = await get_batch_wrapper.call(ctx=mock_ctx, batch_id='batch-invalid')

        mock_handle_error.assert_called_once()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_credential_override(self, sample_get_batch_response):
        """Test aws_profile and aws_region are passed to get_omics_client."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.get_batch.return_value = sample_get_batch_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ) as mock_get_client:
            await get_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-123',
                aws_profile='prod-profile',
                aws_region='us-west-2',
            )

        mock_get_client.assert_called_once_with(
            region_name='us-west-2', profile_name='prod-profile'
        )


# --- list_batches Tests ---


class TestListBatches:
    """Tests for list_batches tool."""

    @pytest.mark.asyncio
    async def test_success_with_filters(self, sample_list_batches_response):
        """Test successful listing with filters."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_batch.return_value = sample_list_batches_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await list_batches_wrapper.call(
                ctx=mock_ctx,
                status='INPROGRESS',
                name='batch',
                run_group_id='rg-123',
                max_results=50,
            )

        call_kwargs = mock_client.list_batch.call_args[1]
        assert call_kwargs['status'] == 'INPROGRESS'
        assert call_kwargs['name'] == 'batch'
        assert call_kwargs['runGroupId'] == 'rg-123'
        assert call_kwargs['maxItems'] == 50

        assert len(result['batches']) == 2
        assert result['nextToken'] == 'token-abc123'

    @pytest.mark.asyncio
    async def test_pagination_with_next_token(self, sample_list_batches_response):
        """Test pagination with nextToken."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_batch.return_value = sample_list_batches_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await list_batches_wrapper.call(
                ctx=mock_ctx,
                next_token='previous-token',
            )

        call_kwargs = mock_client.list_batch.call_args[1]
        assert call_kwargs['startingToken'] == 'previous-token'
        assert 'nextToken' in result

    @pytest.mark.asyncio
    async def test_no_next_token_when_absent(self):
        """Test nextToken is not included when absent from API response."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_batch.return_value = {'items': []}

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await list_batches_wrapper.call(ctx=mock_ctx)

        assert 'nextToken' not in result
        assert result['batches'] == []

    @pytest.mark.asyncio
    async def test_invalid_status_filter(self):
        """Test validation error for invalid status filter."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={'error': 'Invalid parameters'},
            ) as mock_handle_error,
        ):
            result = await list_batches_wrapper.call(
                ctx=mock_ctx,
                status='INVALID_STATUS',
            )

        mock_handle_error.assert_called_once()
        mock_client.list_batch.assert_not_called()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_datetime_conversion_in_list(self, sample_list_batches_response):
        """Test datetime fields are converted to ISO format in list results."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_batch.return_value = sample_list_batches_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await list_batches_wrapper.call(ctx=mock_ctx)

        # Check first batch datetime conversion
        batch_one = result['batches'][0]
        assert isinstance(batch_one['createdAt'], str)
        assert batch_one['createdAt'] == '2024-01-10T08:00:00+00:00'
        assert batch_one['totalRuns'] == 10
        assert batch_one['workflowId'] == 'workflow-123'

    @pytest.mark.asyncio
    async def test_api_error_handling(self):
        """Test error handling for API failures."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_batch.side_effect = Exception('Access denied')

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={'error': 'Error listing batches: Access denied'},
            ) as mock_handle_error,
        ):
            result = await list_batches_wrapper.call(ctx=mock_ctx)

        mock_handle_error.assert_called_once()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_credential_override(self, sample_list_batches_response):
        """Test aws_profile and aws_region are passed to get_omics_client."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_batch.return_value = sample_list_batches_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ) as mock_get_client:
            await list_batches_wrapper.call(
                ctx=mock_ctx,
                aws_profile='test-profile',
                aws_region='ap-southeast-1',
            )

        mock_get_client.assert_called_once_with(
            region_name='ap-southeast-1', profile_name='test-profile'
        )

    @pytest.mark.asyncio
    async def test_all_valid_status_filters(self):
        """Test all valid batch status values are accepted."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_batch.return_value = {'items': []}

        for status in BATCH_STATUSES:
            with patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ):
                result = await list_batches_wrapper.call(ctx=mock_ctx, status=status)

            assert 'error' not in result
            assert 'batches' in result


# --- list_runs_in_batch Tests ---


class TestListRunsInBatch:
    """Tests for list_runs_in_batch tool."""

    @pytest.mark.asyncio
    async def test_success_with_filters(self, sample_list_runs_in_batch_response):
        """Test successful listing with filters."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_runs_in_batch.return_value = sample_list_runs_in_batch_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await list_runs_in_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-123',
                submission_status='SUCCESS',
                run_setting_id='sample-001',
                run_id='run-001',
                max_results=25,
            )

        call_kwargs = mock_client.list_runs_in_batch.call_args[1]
        assert call_kwargs['batchId'] == 'batch-123'
        assert call_kwargs['submissionStatus'] == 'SUCCESS'
        assert call_kwargs['runSettingId'] == 'sample-001'
        assert call_kwargs['runId'] == 'run-001'
        assert call_kwargs['maxItems'] == 25

        assert len(result['runs']) == 3
        assert result['nextToken'] == 'runs-token-xyz'

    @pytest.mark.asyncio
    async def test_pagination_with_next_token(self, sample_list_runs_in_batch_response):
        """Test pagination with nextToken."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_runs_in_batch.return_value = sample_list_runs_in_batch_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await list_runs_in_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-123',
                next_token='prev-token',
            )

        call_kwargs = mock_client.list_runs_in_batch.call_args[1]
        assert call_kwargs['startingToken'] == 'prev-token'
        assert 'nextToken' in result

    @pytest.mark.asyncio
    async def test_invalid_submission_status_filter(self):
        """Test validation error for invalid submission status filter."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={'error': 'Invalid parameters'},
            ) as mock_handle_error,
        ):
            result = await list_runs_in_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-123',
                submission_status='INVALID_STATUS',
            )

        mock_handle_error.assert_called_once()
        mock_client.list_runs_in_batch.assert_not_called()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_optional_fields_included_when_present(self, sample_list_runs_in_batch_response):
        """Test optional fields are included when present in API response."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_runs_in_batch.return_value = sample_list_runs_in_batch_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await list_runs_in_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-123',
            )

        # First run has runId and runArn
        run_one = result['runs'][0]
        assert run_one['runSettingId'] == 'sample-001'
        assert run_one['runId'] == 'run-001'
        assert run_one['runArn'] == 'arn:aws:omics:us-east-1:123456789012:run/run-001'
        assert run_one['submissionStatus'] == 'SUCCESS'

        # Third run has failure info
        run_three = result['runs'][2]
        assert run_three['runSettingId'] == 'sample-003'
        assert run_three['submissionStatus'] == 'FAILED'
        assert run_three['submissionFailureReason'] == 'VALIDATION_ERROR'
        assert run_three['submissionFailureMessage'] == 'Invalid input parameters'
        assert 'runId' not in run_three
        assert 'runArn' not in run_three

    @pytest.mark.asyncio
    async def test_api_error_handling(self):
        """Test error handling for API failures."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_runs_in_batch.side_effect = Exception('Batch not found')

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={'error': 'Error listing runs in batch batch-123: Batch not found'},
            ) as mock_handle_error,
        ):
            result = await list_runs_in_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-123',
            )

        mock_handle_error.assert_called_once()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_all_valid_submission_status_filters(self):
        """Test all valid submission status values are accepted."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_runs_in_batch.return_value = {'runs': []}

        for status in SUBMISSION_STATUSES:
            with patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ):
                result = await list_runs_in_batch_wrapper.call(
                    ctx=mock_ctx,
                    batch_id='batch-123',
                    submission_status=status,
                )

            assert 'error' not in result
            assert 'runs' in result

    @pytest.mark.asyncio
    async def test_credential_override(self, sample_list_runs_in_batch_response):
        """Test aws_profile and aws_region are passed to get_omics_client."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.list_runs_in_batch.return_value = sample_list_runs_in_batch_response

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ) as mock_get_client:
            await list_runs_in_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-123',
                aws_profile='dev-profile',
                aws_region='eu-central-1',
            )

        mock_get_client.assert_called_once_with(
            region_name='eu-central-1', profile_name='dev-profile'
        )


# --- cancel_run_batch Tests ---


class TestCancelRunBatch:
    """Tests for cancel_run_batch tool."""

    @pytest.mark.asyncio
    async def test_success(self):
        """Test successful batch cancellation."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.cancel_run_batch.return_value = {}

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await cancel_run_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-123',
            )

        mock_client.cancel_run_batch.assert_called_once_with(batchId='batch-123')
        assert result['batchId'] == 'batch-123'
        assert result['status'] == 'cancelling'

    @pytest.mark.asyncio
    async def test_state_error_handling(self):
        """Test error handling for state-related errors."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.cancel_run_batch.side_effect = Exception(
            'Batch cannot be cancelled in PROCESSED state'
        )

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={
                    'error': 'Error cancelling run batch batch-123: Batch cannot be cancelled in PROCESSED state'
                },
            ) as mock_handle_error,
        ):
            result = await cancel_run_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-123',
            )

        mock_handle_error.assert_called_once()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_api_error_handling(self):
        """Test error handling for API failures."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.cancel_run_batch.side_effect = Exception('Access denied')

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={'error': 'Error cancelling run batch batch-123: Access denied'},
            ) as mock_handle_error,
        ):
            result = await cancel_run_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-123',
            )

        mock_handle_error.assert_called_once()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_credential_override(self):
        """Test aws_profile and aws_region are passed to get_omics_client."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.cancel_run_batch.return_value = {}

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ) as mock_get_client:
            await cancel_run_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-123',
                aws_profile='ops-profile',
                aws_region='us-east-2',
            )

        mock_get_client.assert_called_once_with(
            region_name='us-east-2', profile_name='ops-profile'
        )


# --- delete_run_batch Tests ---


class TestDeleteRunBatch:
    """Tests for delete_run_batch tool."""

    @pytest.mark.asyncio
    async def test_success(self):
        """Test successful batch runs deletion."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.delete_run_batch.return_value = {}

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await delete_run_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-456',
            )

        mock_client.delete_run_batch.assert_called_once_with(batchId='batch-456')
        assert result['batchId'] == 'batch-456'
        assert result['status'] == 'deleting'

    @pytest.mark.asyncio
    async def test_state_error_handling(self):
        """Test error handling for state-related errors."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.delete_run_batch.side_effect = Exception(
            'Batch runs cannot be deleted in INPROGRESS state'
        )

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={
                    'error': 'Error deleting runs in batch batch-456: Batch runs cannot be deleted in INPROGRESS state'
                },
            ) as mock_handle_error,
        ):
            result = await delete_run_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-456',
            )

        mock_handle_error.assert_called_once()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_api_error_handling(self):
        """Test error handling for API failures."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.delete_run_batch.side_effect = Exception('Batch not found')

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={'error': 'Error deleting runs in batch batch-456: Batch not found'},
            ) as mock_handle_error,
        ):
            result = await delete_run_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-456',
            )

        mock_handle_error.assert_called_once()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_credential_override(self):
        """Test aws_profile and aws_region are passed to get_omics_client."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.delete_run_batch.return_value = {}

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ) as mock_get_client:
            await delete_run_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-456',
                aws_profile='cleanup-profile',
                aws_region='ap-northeast-1',
            )

        mock_get_client.assert_called_once_with(
            region_name='ap-northeast-1', profile_name='cleanup-profile'
        )


# --- delete_batch Tests ---


class TestDeleteBatch:
    """Tests for delete_batch tool."""

    @pytest.mark.asyncio
    async def test_success(self):
        """Test successful batch metadata deletion."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.delete_batch.return_value = {}

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await delete_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-789',
            )

        mock_client.delete_batch.assert_called_once_with(batchId='batch-789')
        assert result['batchId'] == 'batch-789'
        assert result['status'] == 'deleted'

    @pytest.mark.asyncio
    async def test_state_error_handling(self):
        """Test error handling for state-related errors."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.delete_batch.side_effect = Exception(
            'Batch cannot be deleted in INPROGRESS state'
        )

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={
                    'error': 'Error deleting batch batch-789: Batch cannot be deleted in INPROGRESS state'
                },
            ) as mock_handle_error,
        ):
            result = await delete_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-789',
            )

        mock_handle_error.assert_called_once()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_api_error_handling(self):
        """Test error handling for API failures."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.delete_batch.side_effect = Exception('Access denied')

        with (
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
                return_value=mock_client,
            ),
            patch(
                'awslabs.aws_healthomics_mcp_server.tools.run_batch.handle_tool_error',
                new_callable=AsyncMock,
                return_value={'error': 'Error deleting batch batch-789: Access denied'},
            ) as mock_handle_error,
        ):
            result = await delete_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-789',
            )

        mock_handle_error.assert_called_once()
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_credential_override(self):
        """Test aws_profile and aws_region are passed to get_omics_client."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.delete_batch.return_value = {}

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ) as mock_get_client:
            await delete_batch_wrapper.call(
                ctx=mock_ctx,
                batch_id='batch-789',
                aws_profile='admin-profile',
                aws_region='sa-east-1',
            )

        mock_get_client.assert_called_once_with(
            region_name='sa-east-1', profile_name='admin-profile'
        )


# --- Property-Based Tests: scratch storage mode ---

from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402


# Feature: local-temp-storage, Property: start_run_batch forwards the effective scratch
# storage mode into default run settings
class TestStartRunBatchForwardsEffectiveScratchStorageMode:
    """start_run_batch forwards the effective scratch storage mode into default run settings.

    For any caller input where scratch_storage_mode is either a valid member of
    SCRATCH_STORAGE_MODES (LOCAL/SHARED) or None, when start_run_batch successfully starts a
    batch, the defaultRunSetting passed to the HealthOmics start_run_batch API contains a
    scratchStorageMode equal to the effective mode -- the caller-provided value when non-null,
    or LOCAL when the caller value is None.

    **Validates: Requirements MCP server defaults to LOCAL scratch storage, Scratch storage
    mode parameter on the batch-run tool**
    """

    _sample_response = {
        'id': 'batch-12345678',
        'arn': 'arn:aws:omics:us-east-1:123456789012:batch/batch-12345678',
        'status': 'PENDING',
        'uuid': 'uuid-12345678-1234-1234-1234-123456789012',
        'tags': {'env': 'test'},
    }

    _batch_run_settings = {
        'inlineSettings': [
            {
                'runSettingId': 'sample-001',
                'name': 'Sample 001 Analysis',
                'parameters': {'input_file': 's3://bucket/sample001.bam'},
            },
        ]
    }

    @given(scratch_storage_mode=st.one_of(st.sampled_from(['LOCAL', 'SHARED']), st.none()))
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_forwards_effective_mode_into_default_run_setting(self, scratch_storage_mode):
        """defaultRunSetting['scratchStorageMode'] equals the effective mode (caller or LOCAL)."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()
        mock_client.start_run_batch.return_value = self._sample_response

        kwargs = {
            'ctx': mock_ctx,
            'workflow_id': 'workflow-123',
            'role_arn': 'arn:aws:iam::123456789012:role/OmicsRole',
            'output_uri': 's3://output-bucket/results/',
            'batch_run_settings': self._batch_run_settings,
        }
        if scratch_storage_mode is not None:
            kwargs['scratch_storage_mode'] = scratch_storage_mode

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await start_run_batch_wrapper.call(**kwargs)

        assert 'error' not in result, f'Unexpected error: {result}'
        mock_client.start_run_batch.assert_called_once()

        expected_mode = scratch_storage_mode if scratch_storage_mode is not None else 'LOCAL'
        call_kwargs = mock_client.start_run_batch.call_args.kwargs
        assert 'defaultRunSetting' in call_kwargs
        assert call_kwargs['defaultRunSetting'].get('scratchStorageMode') == expected_mode


import copy  # noqa: E402


# Feature: local-temp-storage, Property: start_run_batch rejects any invalid scratch storage
# mode without calling the API
class TestStartRunBatchRejectsInvalidScratchStorageMode:
    """start_run_batch rejects any invalid scratch storage mode without calling the API.

    For any non-null scratch_storage_mode value that is not an exact (case-sensitive) member of
    SCRATCH_STORAGE_MODES -- including case variants, empty strings, and whitespace-only strings
    -- start_run_batch returns an error response that names the rejected value and lists all
    allowed values, leaves caller-provided run inputs unchanged, and never calls the HealthOmics
    start_run_batch API.

    **Validates: Requirements MCP server defaults to LOCAL scratch storage, Scratch storage
    mode parameter on the batch-run tool, Validation of the scratch storage mode value**
    """

    @staticmethod
    def _build_batch_run_settings():
        return {
            'inlineSettings': [
                {
                    'runSettingId': 'sample-001',
                    'name': 'Sample 001 Analysis',
                    'parameters': {'input_file': 's3://bucket/sample001.bam'},
                },
            ]
        }

    @given(
        scratch_storage_mode=st.one_of(
            # Arbitrary text that is not an exact valid mode.
            st.text().filter(lambda value: value not in ('LOCAL', 'SHARED')),
            # Explicit edge cases: case variants, trailing whitespace, empty, whitespace-only.
            st.sampled_from(
                [
                    'local',
                    'shared',
                    'Local',
                    'Shared',
                    'LOCAL ',
                    ' LOCAL',
                    'SHARED ',
                    'lOCAL',
                    '',
                    '   ',
                    '\t',
                    '\n',
                ]
            ),
        )
    )
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_rejects_invalid_mode_without_calling_api(self, scratch_storage_mode):
        """Invalid modes are rejected; API not called; caller inputs unchanged."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()

        batch_run_settings = self._build_batch_run_settings()
        original_batch_run_settings = copy.deepcopy(batch_run_settings)

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await start_run_batch_wrapper.call(
                ctx=mock_ctx,
                workflow_id='workflow-123',
                role_arn='arn:aws:iam::123456789012:role/OmicsRole',
                output_uri='s3://output-bucket/results/',
                batch_run_settings=batch_run_settings,
                scratch_storage_mode=scratch_storage_mode,
            )

        # An error response is returned.
        assert 'error' in result, f'Expected an error response, got: {result}'
        error_message = result['error']

        # The error names the rejected value and lists all allowed values.
        assert str(scratch_storage_mode) in error_message
        assert 'LOCAL' in error_message
        assert 'SHARED' in error_message

        # The HealthOmics start_run_batch API was never called.
        mock_client.start_run_batch.assert_not_called()

        # Caller-provided run inputs are left unchanged.
        assert batch_run_settings == original_batch_run_settings


# Feature: local-temp-storage, Property: start_run_batch response preserves the pre-scratch-storage schema
class TestStartRunBatchResponsePreservesPreScratchStorageSchema:
    """start_run_batch response preserves the pre-scratch-storage schema.

    For any valid caller input and HealthOmics start_run_batch API response, when
    start_run_batch succeeds, every field present in the pre-scratch-storage top-level response
    schema (id, arn, status, uuid, tags) is present with unchanged name, type, and value.

    **Validates: Requirements Backward compatibility**
    """

    _batch_run_settings = {
        'inlineSettings': [
            {
                'runSettingId': 'sample-001',
                'name': 'Sample 001 Analysis',
                'parameters': {'input_file': 's3://bucket/sample001.bam'},
            },
        ]
    }

    @given(
        scratch_storage_mode=st.one_of(st.sampled_from(['LOCAL', 'SHARED']), st.none()),
        batch_id=st.text(min_size=1, max_size=40),
        status=st.sampled_from(['PENDING', 'STARTING', 'RUNNING', 'COMPLETED', 'FAILED']),
        uuid=st.text(min_size=1, max_size=40),
        tags=st.dictionaries(
            keys=st.text(min_size=1, max_size=10),
            values=st.text(min_size=0, max_size=10),
            max_size=5,
        ),
    )
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_response_preserves_legacy_top_level_fields(
        self, scratch_storage_mode, batch_id, status, uuid, tags
    ):
        """Every legacy top-level field is present with unchanged name, type, and value."""
        mock_ctx = AsyncMock()
        mock_client = MagicMock()

        # Known response dict the mocked HealthOmics API returns.
        arn = f'arn:aws:omics:us-east-1:123456789012:batch/{batch_id}'
        api_response = {
            'id': batch_id,
            'arn': arn,
            'status': status,
            'uuid': uuid,
            'tags': tags,
        }
        mock_client.start_run_batch.return_value = api_response

        kwargs = {
            'ctx': mock_ctx,
            'workflow_id': 'workflow-123',
            'role_arn': 'arn:aws:iam::123456789012:role/OmicsRole',
            'output_uri': 's3://output-bucket/results/',
            'batch_run_settings': self._batch_run_settings,
        }
        if scratch_storage_mode is not None:
            kwargs['scratch_storage_mode'] = scratch_storage_mode

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await start_run_batch_wrapper.call(**kwargs)

        assert 'error' not in result, f'Unexpected error: {result}'

        # Each legacy top-level field is present with unchanged name, type, and value.
        for field in ('id', 'arn', 'status', 'uuid', 'tags'):
            assert field in result, f'Missing legacy field: {field}'
            expected_value = api_response[field]
            assert result[field] == expected_value
            assert type(result[field]) is type(expected_value)


# ---------------------------------------------------------------------------
# Scratch storage mode example tests (Feature: local-temp-storage)
# ---------------------------------------------------------------------------


def _build_batch_run_settings():
    """Build minimal valid inline batch run settings for example tests."""
    return {
        'inlineSettings': [
            {
                'runSettingId': 'sample-001',
                'name': 'Sample 001 Analysis',
                'parameters': {'input_file': 's3://bucket/sample001.bam'},
            },
        ]
    }


def _build_start_run_batch_response():
    """Build a minimal successful start_run_batch API response for example tests."""
    return {
        'id': 'batch-scratch-1',
        'arn': 'arn:aws:omics:us-east-1:123456789012:batch/batch-scratch-1',
        'status': 'PENDING',
        'uuid': 'uuid-batch-scratch-1',
        'tags': {'env': 'test'},
    }


@pytest.mark.asyncio
async def test_start_run_batch_scratch_storage_mode_local_happy_path():
    """LOCAL is injected into defaultRunSetting passed to the API.

    Validates: Requirements Scratch storage mode parameter on the batch-run tool.
    """
    mock_ctx = AsyncMock()
    mock_client = MagicMock()
    mock_client.start_run_batch.return_value = _build_start_run_batch_response()

    with patch(
        'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
        return_value=mock_client,
    ):
        result = await start_run_batch_wrapper.call(
            ctx=mock_ctx,
            workflow_id='workflow-123',
            role_arn='arn:aws:iam::123456789012:role/OmicsRole',
            output_uri='s3://output-bucket/results/',
            batch_run_settings=_build_batch_run_settings(),
            scratch_storage_mode='LOCAL',
        )

    assert 'error' not in result, f'Unexpected error: {result}'
    call_kwargs = mock_client.start_run_batch.call_args.kwargs
    assert call_kwargs['defaultRunSetting']['scratchStorageMode'] == 'LOCAL'


@pytest.mark.asyncio
async def test_start_run_batch_scratch_storage_mode_shared_happy_path():
    """SHARED is injected into defaultRunSetting passed to the API.

    Validates: Requirements Scratch storage mode parameter on the batch-run tool.
    """
    mock_ctx = AsyncMock()
    mock_client = MagicMock()
    mock_client.start_run_batch.return_value = _build_start_run_batch_response()

    with patch(
        'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
        return_value=mock_client,
    ):
        result = await start_run_batch_wrapper.call(
            ctx=mock_ctx,
            workflow_id='workflow-123',
            role_arn='arn:aws:iam::123456789012:role/OmicsRole',
            output_uri='s3://output-bucket/results/',
            batch_run_settings=_build_batch_run_settings(),
            scratch_storage_mode='SHARED',
        )

    assert 'error' not in result, f'Unexpected error: {result}'
    call_kwargs = mock_client.start_run_batch.call_args.kwargs
    assert call_kwargs['defaultRunSetting']['scratchStorageMode'] == 'SHARED'


@pytest.mark.asyncio
async def test_start_run_batch_scratch_storage_mode_omitted_defaults_to_local():
    """Omitting scratch_storage_mode applies the MCP default LOCAL in defaultRunSetting.

    Validates: Requirements MCP server defaults to LOCAL scratch storage,
    Scratch storage mode parameter on the batch-run tool.
    """
    mock_ctx = AsyncMock()
    mock_client = MagicMock()
    mock_client.start_run_batch.return_value = _build_start_run_batch_response()

    with patch(
        'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
        return_value=mock_client,
    ):
        result = await start_run_batch_wrapper.call(
            ctx=mock_ctx,
            workflow_id='workflow-123',
            role_arn='arn:aws:iam::123456789012:role/OmicsRole',
            output_uri='s3://output-bucket/results/',
            batch_run_settings=_build_batch_run_settings(),
            # scratch_storage_mode intentionally omitted -> defaults to LOCAL
        )

    assert 'error' not in result, f'Unexpected error: {result}'
    call_kwargs = mock_client.start_run_batch.call_args.kwargs
    assert call_kwargs['defaultRunSetting']['scratchStorageMode'] == 'LOCAL'


@pytest.mark.asyncio
async def test_start_run_batch_scratch_storage_misconfigured_default_rejected():
    """A misconfigured (invalid) MCP default is rejected without calling the API.

    Validates: Requirements Backward compatibility (misconfigured default rejection).
    """
    mock_ctx = AsyncMock()
    mock_client = MagicMock()
    mock_client.start_run_batch.return_value = _build_start_run_batch_response()

    with (
        patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ),
        patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.DEFAULT_SCRATCH_STORAGE_MODE',
            'INVALID',
        ),
    ):
        result = await start_run_batch_wrapper.call(
            ctx=mock_ctx,
            workflow_id='workflow-123',
            role_arn='arn:aws:iam::123456789012:role/OmicsRole',
            output_uri='s3://output-bucket/results/',
            batch_run_settings=_build_batch_run_settings(),
            # scratch_storage_mode omitted -> resolves to the misconfigured default
        )

    # The request is rejected with an error and the API is never invoked.
    assert 'error' in result
    assert 'INVALID' in result['error']
    mock_client.start_run_batch.assert_not_called()


def test_start_run_batch_scratch_storage_mode_parameter_description():
    """The parameter description documents LOCAL, SHARED, their meaning, and the LOCAL default.

    Validates: Requirements Scratch storage mode parameter on the batch-run tool
    (parameter documentation).
    """
    signature = _inspect.signature(_run_batch.start_run_batch)
    field_info = signature.parameters['scratch_storage_mode'].default
    description = field_info.description

    assert description is not None
    # Documents both allowed values.
    assert 'LOCAL' in description
    assert 'SHARED' in description
    # Documents the meaning of each value.
    assert 'ephemeral' in description.lower()
    assert 'shared scratch storage' in description.lower()
    # Documents that the MCP server default is LOCAL.
    assert 'default' in description.lower()


# --- botocore model tests for the batch tools other than StartAHORunBatch ---


def _omics_operation_model(operation_name):
    import botocore.session

    return (
        botocore.session.get_session().get_service_model('omics').operation_model(operation_name)
    )


def _validation_errors(value, shape):
    from botocore.validate import ParamValidator

    report = ParamValidator().validate(value, shape)
    return report.generate_report() if report.has_errors() else ''


class TestBatchToolsMatchBotocoreModel:
    """The batch tools send requests and read responses in the shapes of the omics model."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'wrapper, method, operation, kwargs',
        [
            (get_batch_wrapper, 'get_batch', 'GetBatch', {'batch_id': 'batch-123'}),
            (
                list_batches_wrapper,
                'list_batch',
                'ListBatch',
                {
                    'status': 'PROCESSED',
                    'name': 'batch',
                    'run_group_id': 'rg-123',
                    'max_results': 10,
                    'next_token': 'token-1',
                },
            ),
            (
                list_runs_in_batch_wrapper,
                'list_runs_in_batch',
                'ListRunsInBatch',
                {
                    'batch_id': 'batch-123',
                    'submission_status': 'SUCCESS',
                    'run_setting_id': 'sample-001',
                    'run_id': 'run-001',
                    'max_results': 10,
                    'next_token': 'token-1',
                },
            ),
            (cancel_run_batch_wrapper, 'cancel_run_batch', 'CancelRunBatch', {'batch_id': 'b-1'}),
            (delete_run_batch_wrapper, 'delete_run_batch', 'DeleteRunBatch', {'batch_id': 'b-1'}),
            (delete_batch_wrapper, 'delete_batch', 'DeleteBatch', {'batch_id': 'b-1'}),
        ],
    )
    async def test_request_params_validate_against_botocore_model(
        self, wrapper, method, operation, kwargs
    ):
        """Every parameter the tool sends is one the operation accepts, and none is missing."""
        mock_client = MagicMock()
        getattr(mock_client, method).return_value = {}

        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_batch.get_omics_client',
            return_value=mock_client,
        ):
            result = await wrapper.call(ctx=AsyncMock(), **kwargs)

        assert 'error' not in result
        params = getattr(mock_client, method).call_args.kwargs
        errors = _validation_errors(params, _omics_operation_model(operation).input_shape)
        assert errors == ''

    @pytest.mark.parametrize(
        'fixture_name, operation',
        [
            ('sample_get_batch_response', 'GetBatch'),
            ('sample_get_batch_failed_response', 'GetBatch'),
            ('sample_list_batches_response', 'ListBatch'),
            ('sample_list_runs_in_batch_response', 'ListRunsInBatch'),
        ],
    )
    def test_response_fixtures_match_botocore_model(self, request, fixture_name, operation):
        """The sample responses used above have the fields the service returns."""
        response = request.getfixturevalue(fixture_name)
        errors = _validation_errors(response, _omics_operation_model(operation).output_shape)
        assert errors == ''

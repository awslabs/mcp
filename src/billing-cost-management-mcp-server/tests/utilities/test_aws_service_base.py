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

"""Tests for AWS service utilities.

This module contains unit tests for the aws_service_base.py module, including:
- Creating AWS clients with proper configuration
- JSON parsing and validation
- Date range calculations and validations
- AWS error handling and response formatting
- Response formatting utilities
"""

import pytest
from awslabs.billing_cost_management_mcp_server.utilities.aws_service_base import (
    __version__,
    create_aws_client,
    format_response,
    get_date_range,
    handle_aws_error,
    parse_json,
    parse_metrics,
    validate_date_format,
)
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch


class TestCreateAwsClient:
    """Tests for create_aws_client function."""

    @patch('boto3.Session')
    def test_client_creation_default_region(self, mock_session):
        """Test client creation with default region."""
        # Setup proper mocks
        mock_client = MagicMock()
        mock_session_instance = MagicMock()
        mock_session_instance.client.return_value = mock_client
        mock_session.return_value = mock_session_instance

        with patch.dict('os.environ', {'AWS_REGION': 'us-east-1'}, clear=True):
            create_aws_client('ce')

        # Assert with detailed validation
        mock_session.assert_called_once_with(region_name='us-east-1')
        mock_session_instance.client.assert_called_once()

        # Verify config parameters
        call_kwargs = mock_session_instance.client.call_args.kwargs
        assert 'config' in call_kwargs
        assert (
            call_kwargs['config'].user_agent_extra
            == f'md/awslabs#mcp#billing-cost-management-mcp-server#{__version__}'
        )

        # Verify service name
        service_arg = mock_session_instance.client.call_args.args[0]
        assert service_arg == 'ce'

    @patch('boto3.Session')
    def test_client_creation_custom_region(self, mock_session):
        """Test client creation with custom region."""
        # Setup
        mock_client = MagicMock()
        mock_session_instance = MagicMock()
        mock_session_instance.client.return_value = mock_client
        mock_session.return_value = mock_session_instance

        # Execute
        # Use one of the allowed services from aws_service_base.py
        create_aws_client('pricing', 'us-west-2')

        # Assert with detailed validation
        mock_session.assert_called_once_with(region_name='us-west-2')
        mock_session_instance.client.assert_called_once()

        # Verify service name
        service_arg = mock_session_instance.client.call_args.args[0]
        assert service_arg == 'pricing'

    @patch('boto3.Session')
    def test_client_creation_with_aws_profile(self, mock_session):
        """Test client creation with AWS_PROFILE environment variable."""
        # Setup
        mock_client = MagicMock()
        mock_session_instance = MagicMock()
        mock_session_instance.client.return_value = mock_client
        mock_session.return_value = mock_session_instance

        # Test with AWS_PROFILE set
        with patch.dict('os.environ', {'AWS_PROFILE': 'test-profile', 'AWS_REGION': 'us-east-1'}):
            # Use one of the allowed services from aws_service_base.py
            create_aws_client('sts')

        # Assert with detailed validation
        mock_session.assert_called_once_with(profile_name='test-profile', region_name='us-east-1')
        mock_session_instance.client.assert_called_once()

    @patch('boto3.Session')
    def test_client_sets_short_connect_timeout(self, mock_session):
        """The client caps the TCP connect at 5 s, leaving the read timeout and retries alone.

        botocore's 60 s default connect timeout, times 4 attempts and 2 endpoint IPs, made
        an unreachable regional endpoint hang a call for 480 s.
        """
        mock_session_instance = MagicMock()
        mock_session.return_value = mock_session_instance

        create_aws_client('compute-optimizer', 'us-east-1')

        config = mock_session_instance.client.call_args.kwargs['config']
        assert config.connect_timeout == 5
        assert config.read_timeout == 60
        assert config.retries == {'max_attempts': 3, 'mode': 'standard'}


class TestParseJson:
    """Tests for parse_json function."""

    def test_parse_valid_json(self):
        """Test parsing valid JSON string."""
        # Setup
        json_str = '{"name": "test", "value": 42}'

        # Execute
        result = parse_json(json_str, 'test_param')

        # Assert
        assert result == {'name': 'test', 'value': 42}

    def test_parse_none_json(self):
        """Test parsing None JSON string."""
        # Execute
        result = parse_json(None, 'test_param')

        # Assert
        assert result is None

    def test_parse_empty_json(self):
        """Test parsing empty JSON string."""
        # Execute
        result = parse_json('', 'test_param')

        # Assert
        assert result is None

    def test_parse_invalid_json(self):
        """Test parsing invalid JSON string."""
        # Setup
        json_str = '{"name": "test", value: 42}'

        # Execute and Assert
        with pytest.raises(ValueError) as excinfo:
            parse_json(json_str, 'test_param')

        assert 'Invalid JSON format for test_param parameter' in str(excinfo.value)

    def test_parse_list_passthrough(self):
        """Test that an already-parsed list is returned unchanged."""
        value = [{'Type': 'DIMENSION', 'Key': 'SERVICE'}]

        assert parse_json(value, 'test_param') is value

    def test_parse_dict_passthrough(self):
        """Test that an already-parsed dict is returned unchanged."""
        value = {'Dimensions': {'Key': 'SERVICE', 'Values': ['Amazon S3']}}

        assert parse_json(value, 'test_param') is value


class TestParseMetrics:
    """Tests for parse_metrics function."""

    @pytest.mark.parametrize(
        'metrics, expected',
        [
            (['UnblendedCost', 'UsageQuantity'], ['UnblendedCost', 'UsageQuantity']),
            ('["UnblendedCost", "UsageQuantity"]', ['UnblendedCost', 'UsageQuantity']),
            (None, ['UnblendedCost']),
            ('', ['UnblendedCost']),
            ([], ['UnblendedCost']),
            ('[]', ['UnblendedCost']),
        ],
    )
    def test_valid_metrics(self, metrics, expected):
        """Lists and JSON array strings parse to a list; unset is the default."""
        assert parse_metrics(metrics) == expected

    def test_default_is_a_fresh_list(self):
        """Mutating a returned default does not change the next default."""
        parse_metrics(None).append('UsageQuantity')

        assert parse_metrics(None) == ['UnblendedCost']

    @pytest.mark.parametrize(
        'metrics',
        [
            5,
            {'UnblendedCost': True},
            ['UnblendedCost', 1],
            [''],
            '[""]',
            '{"UnblendedCost": true}',
            '"UnblendedCost"',
        ],
    )
    def test_invalid_metrics_raise(self, metrics):
        """Anything but a list of non-empty metric names is rejected."""
        with pytest.raises(ValueError, match='metrics must be a list of metric names'):
            parse_metrics(metrics)

    @pytest.mark.parametrize('metrics', ['[UnblendedCost', 'UnblendedCost'])
    def test_invalid_json_raises(self, metrics):
        """A string that is not valid JSON is rejected."""
        with pytest.raises(ValueError, match='Invalid JSON format for metrics parameter'):
            parse_metrics(metrics)


class TestDateFunctions:
    """Tests for date-related functions."""

    def test_get_date_range_with_defaults(self):
        """Test getting date range with defaults."""
        # Setup
        today = datetime.now().strftime('%Y-%m-%d')
        days_ago = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')

        # Execute
        start, end = get_date_range()

        # Assert
        assert start == days_ago
        assert end == today

    def test_get_date_range_with_custom_dates(self):
        """Test getting date range with custom dates."""
        # Execute
        start, end = get_date_range('2023-01-01', '2023-12-31')

        # Assert
        assert start == '2023-01-01'
        assert end == '2023-12-31'

    def test_get_date_range_with_custom_start_only(self):
        """Test getting date range with custom start date only."""
        # Setup
        today = datetime.now().strftime('%Y-%m-%d')

        # Execute
        start, end = get_date_range('2023-01-01')

        # Assert
        assert start == '2023-01-01'
        assert end == today

    def test_get_date_range_with_custom_days_ago(self):
        """Test getting date range with custom days ago."""
        # Setup
        today = datetime.now().strftime('%Y-%m-%d')
        days_ago = (datetime.now() - timedelta(days=10)).strftime('%Y-%m-%d')

        # Execute
        start, end = get_date_range(default_days_ago=10)

        # Assert
        assert start == days_ago
        assert end == today

    def test_validate_date_format_valid(self):
        """Test validating valid date format."""
        # Execute and Assert
        assert validate_date_format('2023-01-01') is True

    def test_validate_date_format_invalid_format(self):
        """Test validating invalid date format."""
        # Execute and Assert
        assert validate_date_format('01/01/2023') is False

    def test_validate_date_format_invalid_date(self):
        """Test validating invalid date."""
        # Execute and Assert
        assert validate_date_format('2023-02-30') is False

    def test_validate_date_format_none(self):
        """Test validating None date."""
        # Execute and Assert
        assert validate_date_format(None) is False

    def test_validate_date_format_empty(self):
        """Test validating empty date."""
        # Execute and Assert
        assert validate_date_format('') is False


class TestHandleAwsError:
    """Tests for handle_aws_error function."""

    @pytest.mark.asyncio
    async def test_handle_client_error(self):
        """Test handling AWS client error."""
        # Setup
        ctx = AsyncMock()

        # Properly create a ClientError with correct structure
        from botocore.exceptions import ClientError

        error_response = {
            'Error': {'Code': 'ResourceNotFoundException', 'Message': 'Resource not found'}
        }
        error = ClientError(error_response, 'ListItems')

        # Execute
        result = await handle_aws_error(ctx, error, 'ListItems', 'DynamoDB')

        # Assert with detailed validation
        ctx.error.assert_called_once()
        error_msg = ctx.error.call_args.args[0]
        assert "Error in DynamoDB operation 'ListItems'" in error_msg
        assert 'ResourceNotFoundException' in error_msg

        # Verify response structure
        assert result['status'] == 'error'
        assert result['error_type'] == 'ResourceNotFoundException'
        assert result['service'] == 'DynamoDB'
        assert result['operation'] == 'ListItems'
        assert result['message'] == 'Resource not found'

    @pytest.mark.asyncio
    async def test_handle_client_error_returns_service_fields(self):
        """The service's per-field detail ('fields') is returned, not only its message."""
        from botocore.exceptions import ClientError

        fields = [
            {
                'fieldName': 'resourceTypes',
                'message': 'Member must satisfy constraint: [Member must satisfy enum value '
                'set: [EcsService, Ec2Instance]]',
            }
        ]
        error = ClientError(
            {
                'Error': {
                    'Code': 'ValidationException',
                    'Message': 'Input validation failed. Please check the field list for more details.',
                },
                'reason': 'FieldValidationFailed',
                'fields': fields,
            },
            'ListRecommendations',
        )

        result = await handle_aws_error(
            AsyncMock(), error, 'list_recommendations', 'Cost Optimization Hub'
        )

        assert result['error_type'] == 'ValidationException'
        assert result['fields'] == fields

    @pytest.mark.asyncio
    @pytest.mark.parametrize('extra', [{}, {'fields': []}, {'fields': 'not a list'}])
    async def test_handle_client_error_without_fields(self, extra):
        """No 'fields' key when the service sent none, an empty list, or a non-list."""
        from botocore.exceptions import ClientError

        error = ClientError(
            {'Error': {'Code': 'ValidationException', 'Message': 'bad'}, **extra}, 'Op'
        )

        result = await handle_aws_error(AsyncMock(), error, 'op', 'Service')

        assert 'fields' not in result

    @pytest.mark.asyncio
    async def test_handle_client_error_with_empty_message(self):
        """An empty AWS Message falls back to the default text rather than ''."""
        from botocore.exceptions import ClientError

        error = ClientError(
            {'Error': {'Code': 'InternalErrorException', 'Message': ''}}, 'DescribeBudgets'
        )

        result = await handle_aws_error(AsyncMock(), error, 'DescribeBudgets', 'Budgets')

        assert result['message'] == 'No error message provided'

    @pytest.mark.asyncio
    async def test_data_unavailable_with_empty_message_says_no_data(self):
        """Cost Explorer's empty-message DataUnavailableException is reported as no data."""
        from awslabs.billing_cost_management_mcp_server.utilities.error_contract import (
            add_retry_guidance,
        )
        from botocore.exceptions import ClientError

        error = ClientError(
            {
                'Error': {'Code': 'DataUnavailableException', 'Message': ''},
                'ResponseMetadata': {'HTTPStatusCode': 400},
            },
            'GetSavingsPlansUtilization',
        )

        result = add_retry_guidance(
            await handle_aws_error(
                AsyncMock(), error, 'get_savings_plans_utilization', 'Cost Explorer'
            )
        )

        assert result['error_type'] == 'DataUnavailableException'
        assert result['message'] == (
            'Cost Explorer has no data for this request '
            '(DataUnavailableException; the service sent no message).'
        )
        assert result['retry_strategy'] == 'do_not_retry'
        assert 'The service has no data for this request' in result['hint']

    @pytest.mark.asyncio
    async def test_data_unavailable_without_message_key_says_no_data(self):
        """A DataUnavailableException with no Message key at all is reported the same way."""
        from botocore.exceptions import ClientError

        error = ClientError({'Error': {'Code': 'DataUnavailableException'}}, 'GetCostForecast')

        result = await handle_aws_error(AsyncMock(), error, 'getCostForecast', 'Cost Explorer')

        assert result['message'] == (
            'Cost Explorer has no data for this request '
            '(DataUnavailableException; the service sent no message).'
        )

    @pytest.mark.asyncio
    async def test_data_unavailable_keeps_a_service_message(self):
        """A DataUnavailableException that carries a message passes it through unchanged."""
        from botocore.exceptions import ClientError

        error = ClientError(
            {'Error': {'Code': 'DataUnavailableException', 'Message': 'No data yet.'}},
            'GetCostAndUsage',
        )

        result = await handle_aws_error(AsyncMock(), error, 'getCostAndUsage', 'Cost Explorer')

        assert result['message'] == 'No data yet.'

    @pytest.mark.asyncio
    async def test_handle_value_error(self):
        """Test handling ValueError."""
        # Setup
        ctx = AsyncMock()
        error = ValueError('Invalid parameter')

        # Execute
        result = await handle_aws_error(ctx, error, 'ParseInput', 'InputProcessor')

        # Assert with detailed validation
        ctx.warning.assert_called_once()
        error_msg = ctx.warning.call_args.args[0]
        assert "Error in InputProcessor operation 'ParseInput'" in error_msg
        assert 'Invalid parameter' in error_msg

        # Verify response structure
        assert result['status'] == 'error'
        assert result['error_type'] == 'validation_error'
        assert result['service'] == 'InputProcessor'
        assert result['operation'] == 'ParseInput'
        assert result['message'] == 'Invalid parameter'

    @pytest.mark.asyncio
    async def test_handle_generic_error(self):
        """Test handling generic error."""
        # Setup
        ctx = AsyncMock()
        error = Exception('Unexpected error')

        # Execute
        result = await handle_aws_error(ctx, error, 'ProcessData', 'DataService')

        # Assert with detailed validation
        ctx.error.assert_called_once()
        error_msg = ctx.error.call_args.args[0]
        assert "Error in DataService operation 'ProcessData'" in error_msg
        assert 'Unexpected error' in error_msg

        # Verify response structure
        assert result['status'] == 'error'
        assert result['error_type'] == 'unknown_exception'
        assert result['service'] == 'DataService'
        assert result['operation'] == 'ProcessData'
        assert result['message'] == 'Unexpected error'

    @pytest.mark.asyncio
    async def test_handle_boto_core_error(self):
        """Test handling BotoCoreError."""
        # Setup
        ctx = AsyncMock()
        from botocore.exceptions import BotoCoreError

        error = BotoCoreError()
        error.fmt = 'Connection error'

        # Execute
        result = await handle_aws_error(ctx, error, 'Connect', 'EC2')

        # Assert with detailed validation
        ctx.error.assert_called_once()
        error_msg = ctx.error.call_args.args[0]
        assert "Error in EC2 operation 'Connect'" in error_msg

        # Verify response structure
        assert result['status'] == 'error'
        assert result['error_type'] == 'aws_connection_error'
        assert result['service'] == 'EC2'
        assert result['operation'] == 'Connect'
        # The base class is not a connection failure, so it is not retryable
        assert result['message'] == 'AWS SDK error (not a connection failure): BotoCoreError'
        assert result['retry_strategy'] == 'do_not_retry'

    @pytest.mark.asyncio
    async def test_handle_param_validation_error(self):
        """Classify ParamValidationError as validation_error, not aws_connection_error.

        ParamValidationError is a client-side botocore validation failure (a BotoCoreError
        subclass). It must surface as a parameter-shape problem rather than a transient
        connection failure. The `boto_error_type` field is preserved for diagnostics.
        """
        # Setup
        ctx = AsyncMock()
        from botocore.exceptions import ParamValidationError

        error = ParamValidationError(
            report='Unknown parameter in filter.Tags: "MatchValue", must be one of: Key, Values, MatchOptions'
        )

        # Execute
        result = await handle_aws_error(ctx, error, 'GetCostAndUsage', 'Cost Explorer')

        # Assert — logged as a warning (validation), not an error (connection)
        ctx.warning.assert_called_once()
        warning_msg = ctx.warning.call_args.args[0]
        assert 'ParamValidationError' in warning_msg
        assert "Error in Cost Explorer operation 'GetCostAndUsage'" in warning_msg

        # Verify response structure
        assert result['status'] == 'error'
        assert result['error_type'] == 'validation_error'
        assert result['boto_error_type'] == 'ParamValidationError'
        assert result['service'] == 'Cost Explorer'
        assert result['operation'] == 'GetCostAndUsage'
        assert 'Unknown parameter in filter.Tags' in result['message']
        assert 'MatchValue' in result['details']

    @pytest.mark.asyncio
    async def test_param_validation_error_is_modify_request(self):
        """ParamValidationError maps to modify_request, so the caller fixes the request."""
        from awslabs.billing_cost_management_mcp_server.utilities.error_contract import (
            MODIFY_REQUEST,
            add_retry_guidance,
        )
        from botocore.exceptions import ParamValidationError

        error = ParamValidationError(report='Missing required parameter in input: "TimePeriod"')
        result = await handle_aws_error(AsyncMock(), error, 'GetCostAndUsage', 'Cost Explorer')

        assert 'retry_strategy' not in result
        assert add_retry_guidance(result)['retry_strategy'] == MODIFY_REQUEST

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'error_factory',
        [
            lambda e: e.NoCredentialsError(),
            lambda e: e.PartialCredentialsError(provider='env', cred_var='AWS_SECRET_ACCESS_KEY'),
            lambda e: e.NoRegionError(),
            lambda e: e.ProfileNotFound(profile='missing'),
            lambda e: e.UnknownServiceError(service_name='nope', known_service_names='ce'),
        ],
        ids=[
            'NoCredentialsError',
            'PartialCredentialsError',
            'NoRegionError',
            'ProfileNotFound',
            'UnknownServiceError',
        ],
    )
    async def test_configuration_botocore_errors_are_do_not_retry(self, error_factory):
        """Credential/configuration BotoCoreErrors keep error_type but are not retryable."""
        import botocore.exceptions as boto_exceptions
        from awslabs.billing_cost_management_mcp_server.utilities.error_contract import (
            DO_NOT_RETRY,
            add_retry_guidance,
        )

        error = error_factory(boto_exceptions)
        result = await handle_aws_error(AsyncMock(), error, 'GetCostAndUsage', 'Cost Explorer')

        # error_type stays stable; retry_strategy is set explicitly and survives the middleware
        assert result['error_type'] == 'aws_connection_error'
        assert result['boto_error_type'] == type(error).__name__
        assert result['retry_strategy'] == DO_NOT_RETRY
        assert 'Do not retry' in result['hint']
        assert add_retry_guidance(result)['retry_strategy'] == DO_NOT_RETRY

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'error_factory',
        [
            lambda e: e.EndpointConnectionError(endpoint_url='https://ce.us-east-1.amazonaws.com'),
            lambda e: e.ConnectTimeoutError(endpoint_url='https://ce.us-east-1.amazonaws.com'),
            lambda e: e.ReadTimeoutError(endpoint_url='https://ce.us-east-1.amazonaws.com'),
            lambda e: e.ConnectionClosedError(endpoint_url='https://ce.us-east-1.amazonaws.com'),
        ],
        ids=[
            'EndpointConnectionError',
            'ConnectTimeoutError',
            'ReadTimeoutError',
            'ConnectionClosedError',
        ],
    )
    async def test_connection_botocore_errors_stay_retryable(self, error_factory):
        """Real connection failures are still retry_same_request."""
        import botocore.exceptions as boto_exceptions
        from awslabs.billing_cost_management_mcp_server.utilities.error_contract import (
            RETRY_SAME_REQUEST,
            add_retry_guidance,
        )

        error = error_factory(boto_exceptions)
        result = await handle_aws_error(AsyncMock(), error, 'GetCostAndUsage', 'Cost Explorer')

        assert result['error_type'] == 'aws_connection_error'
        assert 'retry_strategy' not in result
        assert add_retry_guidance(result)['retry_strategy'] == RETRY_SAME_REQUEST

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'error_factory, hint_start',
        [
            # credential_process failed (e.g. an expired SSO or federation session)
            (
                lambda e: e.CredentialRetrievalError(provider='custom-process', error_msg=''),
                'AWS credentials or client configuration',
            ),
            (
                lambda e: e.TokenRetrievalError(provider='sso', error_msg='expired'),
                'AWS credentials or client configuration',
            ),
            (
                lambda e: e.SSOTokenLoadError(error_msg='token expired'),
                'AWS credentials or client configuration',
            ),
            (
                lambda e: e.UnauthorizedSSOTokenError(),
                'AWS credentials or client configuration',
            ),
            (
                lambda e: e.OperationNotPageableError(operation_name='get_cost_forecast'),
                'The AWS SDK raised a client-side error',
            ),
            (
                lambda e: e.DataNotFoundError(data_path='ce/2017-10-25'),
                'The AWS SDK raised a client-side error',
            ),
            (
                lambda e: e.WaiterError(name='Done', reason='Max attempts', last_response={}),
                'The AWS SDK raised a client-side error',
            ),
        ],
        ids=[
            'CredentialRetrievalError',
            'TokenRetrievalError',
            'SSOTokenLoadError',
            'UnauthorizedSSOTokenError',
            'OperationNotPageableError',
            'DataNotFoundError',
            'WaiterError',
        ],
    )
    async def test_non_connection_botocore_errors_are_do_not_retry(
        self, error_factory, hint_start
    ):
        """A BotoCoreError outside botocore's transient classes is not a connection failure."""
        import botocore.exceptions as boto_exceptions
        from awslabs.billing_cost_management_mcp_server.utilities.error_contract import (
            DO_NOT_RETRY,
            add_retry_guidance,
        )

        error = error_factory(boto_exceptions)
        result = await handle_aws_error(AsyncMock(), error, 'GetCostAndUsage', 'Cost Explorer')

        assert result['error_type'] == 'aws_connection_error'
        assert result['boto_error_type'] == type(error).__name__
        assert result['message'].startswith('AWS SDK error (not a connection failure): ')
        assert result['hint'].startswith(hint_start)
        assert 'Do not retry' in result['hint']
        assert add_retry_guidance(result)['retry_strategy'] == DO_NOT_RETRY

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'error_factory',
        [
            lambda e: e.UnknownParameterError(
                name='Foo', operation='GetCostAndUsage', choices='TimePeriod'
            ),
            lambda e: e.UnknownKeyError(value='x', param='Filter', choices='And, Or'),
            lambda e: e.RangeError(value=0, param='MaxResults', min_value=1, max_value=100),
        ],
        ids=['UnknownParameterError', 'UnknownKeyError', 'RangeError'],
    )
    async def test_botocore_validation_errors_are_modify_request(self, error_factory):
        """Botocore's ValidationError family means the arguments are wrong, like ParamValidationError."""
        import botocore.exceptions as boto_exceptions
        from awslabs.billing_cost_management_mcp_server.utilities.error_contract import (
            MODIFY_REQUEST,
            add_retry_guidance,
        )

        error = error_factory(boto_exceptions)
        result = await handle_aws_error(AsyncMock(), error, 'GetCostAndUsage', 'Cost Explorer')

        # error_type stays stable for callers that key on it; retry_strategy is explicit
        assert result['error_type'] == 'aws_connection_error'
        assert result['boto_error_type'] == type(error).__name__
        assert result['details'] == str(error)
        assert 'Correct them' in result['hint']
        assert add_retry_guidance(result)['retry_strategy'] == MODIFY_REQUEST

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'error_factory',
        [
            lambda e: e.IncompleteReadError(actual_bytes=1, expected_bytes=2),
            lambda e: e.FlexibleChecksumError(error_msg='Expected checksum did not match'),
        ],
        ids=['IncompleteReadError', 'FlexibleChecksumError'],
    )
    async def test_body_read_failures_are_retryable(self, error_factory):
        """A response body cut short or corrupted in transit is transient."""
        import botocore.exceptions as boto_exceptions
        from awslabs.billing_cost_management_mcp_server.utilities.error_contract import (
            RETRY_SAME_REQUEST,
            add_retry_guidance,
        )

        error = error_factory(boto_exceptions)
        result = await handle_aws_error(AsyncMock(), error, 'GetObject', 'S3')

        assert 'retry_strategy' not in result
        assert add_retry_guidance(result)['retry_strategy'] == RETRY_SAME_REQUEST

    @pytest.mark.asyncio
    async def test_capacity_not_available_stays_retryable(self):
        """CapacityNotAvailableError (no client-side request capacity) stays retryable."""
        from awslabs.billing_cost_management_mcp_server.utilities.error_contract import (
            RETRY_SAME_REQUEST,
            add_retry_guidance,
        )
        from botocore.exceptions import CapacityNotAvailableError

        result = await handle_aws_error(
            AsyncMock(), CapacityNotAvailableError(), 'GetCostAndUsage', 'Cost Explorer'
        )

        assert result['message'] == 'AWS service connection error: CapacityNotAvailableError'
        assert add_retry_guidance(result)['retry_strategy'] == RETRY_SAME_REQUEST

    @pytest.mark.asyncio
    async def test_every_botocore_error_class_is_classified(self):
        """Only botocore's transient classes are retryable; every other BotoCoreError is not.

        Walks the installed botocore, so a class added by a botocore upgrade is covered.
        """
        import botocore.exceptions as boto_exceptions
        import inspect
        from awslabs.billing_cost_management_mcp_server.utilities.error_contract import (
            DO_NOT_RETRY,
            MODIFY_REQUEST,
            RETRY_SAME_REQUEST,
            add_retry_guidance,
        )

        transient = (
            boto_exceptions.ConnectionError,
            boto_exceptions.HTTPClientError,
            boto_exceptions.CapacityNotAvailableError,
            boto_exceptions.IncompleteReadError,
            boto_exceptions.ChecksumError,
            boto_exceptions.FlexibleChecksumError,
        )
        # Pinned by name, so the check does not just mirror the implementation's tuple
        assert {
            cls.__name__
            for _, cls in inspect.getmembers(boto_exceptions, inspect.isclass)
            if issubclass(cls, transient)
        } >= {
            'EndpointConnectionError',
            'ConnectTimeoutError',
            'ReadTimeoutError',
            'ConnectionClosedError',
            'ProxyConnectionError',
            'SSLError',
            'ResponseStreamingError',
            'IncompleteReadError',
            'ChecksumError',
            'FlexibleChecksumError',
            'CapacityNotAvailableError',
        }
        # Fixable by the user's AWS profile or credentials, pinned by name
        CONFIGURATION = tuple(
            getattr(boto_exceptions, name)
            for name in (
                'NoCredentialsError',
                'PartialCredentialsError',
                'CredentialRetrievalError',
                'TokenRetrievalError',
                'SSOError',
                'LoginError',
                'MetadataRetrievalError',
                'NoAuthTokenError',
                'RefreshWithMFAUnsupportedError',
                'UnknownCredentialError',
                'NoRegionError',
                'ProfileNotFound',
                'ConfigNotFound',
                'ConfigParseError',
                'InvalidConfigError',
                'UnknownServiceError',
            )
        )
        classes = [
            cls
            for _, cls in inspect.getmembers(boto_exceptions, inspect.isclass)
            if issubclass(cls, boto_exceptions.BotoCoreError)
        ]
        assert len(classes) > 50

        for cls in classes:
            error = cls.__new__(cls)  # skip __init__: each class needs different kwargs
            result = add_retry_guidance(await handle_aws_error(AsyncMock(), error, 'Op', 'Svc'))
            if issubclass(cls, transient):
                expected = RETRY_SAME_REQUEST
            elif issubclass(cls, (boto_exceptions.ValidationError, ValueError)) or (
                cls is boto_exceptions.ParamValidationError
            ):
                expected = MODIFY_REQUEST
            else:
                expected = DO_NOT_RETRY
            assert result['retry_strategy'] == expected, cls.__name__
            if expected == DO_NOT_RETRY:
                is_config = issubclass(cls, CONFIGURATION)
                assert result['hint'].startswith(
                    'AWS credentials or client configuration'
                    if is_config
                    else 'The AWS SDK raised a client-side error'
                ), cls.__name__


class TestFormatResponse:
    """Tests for format_response function."""

    def test_format_success_response(self):
        """Test formatting success response."""
        # Setup
        data = {'items': [1, 2, 3]}

        # Execute
        result = format_response('success', data)

        # Assert with comprehensive validation
        assert result['status'] == 'success'
        assert result['data'] == data
        assert 'message' not in result
        assert len(result.keys()) == 2  # Only status and data keys should be present

    def test_format_success_response_with_message(self):
        """Test formatting success response with message."""
        # Setup
        data = {'items': [1, 2, 3]}
        message = 'Operation completed successfully'

        # Execute
        result = format_response('success', data, message)

        # Assert with comprehensive validation
        assert result['status'] == 'success'
        assert result['data'] == data
        assert result['message'] == message
        assert len(result.keys()) == 3  # status, data, and message keys should be present

    def test_format_error_response(self):
        """Test formatting error response."""
        # Setup
        data = {'error_details': 'Invalid input'}
        message = 'Operation failed'

        # Execute
        result = format_response('error', data, message)

        # Assert with comprehensive validatio
        assert result['status'] == 'error'
        assert result['data'] == data
        assert result['message'] == message
        assert len(result.keys()) == 3  # status, data, and message keys should be present

    def test_format_error_response_with_classification(self):
        """Test error_type/operation/service are added at the top level."""
        result = format_response(
            'error',
            {'error_details': 'Invalid input'},
            'Operation failed',
            error_type='validation_error',
            operation='getCostAndUsage',
            service='Cost Explorer',
        )

        assert result == {
            'status': 'error',
            'data': {'error_details': 'Invalid input'},
            'message': 'Operation failed',
            'error_type': 'validation_error',
            'operation': 'getCostAndUsage',
            'service': 'Cost Explorer',
        }

    def test_error_lifts_data_message_to_top_level_message(self):
        """Test an error whose text is only in data['message'] still gets a top-level message."""
        data = {'message': 'billing_period must be in YYYY-MM format', 'error_code': 'X'}

        result = format_response('error', data, error_type='validation_error')

        assert result['message'] == 'billing_period must be in YYYY-MM format'
        assert result['data'] == data  # left unchanged for existing readers

    def test_error_does_not_lift_data_error(self):
        """Test only data['message'] is lifted, not other keys such as data['error']."""
        result = format_response('error', {'error': 'some text'})

        assert 'message' not in result

    def test_error_explicit_message_wins_over_nested(self):
        """Test an explicit message is not replaced by the nested text."""
        result = format_response('error', {'message': 'nested'}, 'explicit')

        assert result['message'] == 'explicit'

    @pytest.mark.parametrize(
        'data',
        [{'message': {'not': 'a string'}}, {'details': 'x'}, ['message'], 'message', None],
    )
    def test_error_without_nested_string_text_has_no_message(self, data):
        """Test non-dict data or non-string nested text adds no message."""
        result = format_response('error', data)

        assert 'message' not in result

    def test_success_does_not_lift_nested_message(self):
        """Test success responses keep their shape when data has a message key."""
        result = format_response('success', {'message': 'No results'})

        assert result == {'status': 'success', 'data': {'message': 'No results'}}

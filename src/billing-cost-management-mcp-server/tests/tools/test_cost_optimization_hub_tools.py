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

"""Unit tests for the cost_optimization_hub_tools module.

These tests verify the functionality of AWS Cost Optimization Hub tools, including:
- Retrieving optimization recommendations across multiple AWS services
- Getting cost and savings estimates for recommended actions
- Handling recommendation filters by implementation effort and savings potential
- Processing recommendations for EC2, RDS, Lambda, and storage resources
- Error handling for invalid recommendation filters and hub configuration
"""

import fastmcp
import importlib
import json
import pytest
from datetime import date
from fastmcp import Context
from unittest.mock import AsyncMock, MagicMock, patch


# Create a mock implementation for testing
async def cost_optimization_hub(ctx, operation, **kwargs):
    """Mock implementation of cost_optimization_hub for testing."""
    from awslabs.billing_cost_management_mcp_server.utilities.aws_service_base import (
        format_response,
    )

    if operation == 'list_recommendation_summaries':
        # Check for required group_by parameter
        if 'group_by' not in kwargs or not kwargs['group_by']:
            return format_response(
                'error',
                {},
                'group_by parameter is required for list_recommendation_summaries operation',
            )

        return {
            'status': 'success',
            'data': {
                'summaries': [
                    {
                        'resource_type': 'EC2_INSTANCE',
                        'count': 10,
                        'estimated_monthly_savings': 500.0,
                        'currency': 'USD',
                    },
                    {
                        'resource_type': 'RDS_INSTANCE',
                        'count': 5,
                        'estimated_monthly_savings': 300.0,
                        'currency': 'USD',
                    },
                ],
                'total_recommendations': 15,
                'total_estimated_monthly_savings': 800.0,
            },
        }

    elif operation == 'list_recommendations':
        return {
            'status': 'success',
            'data': {
                'recommendations': [
                    {
                        'id': 'rec-1',
                        'resource_id': 'i-12345',
                        'resource_type': 'EC2_INSTANCE',
                        'current_instance_type': 't3.xlarge',
                        'recommended_instance_type': 't3.large',
                        'estimated_monthly_savings': 50.0,
                    }
                ],
                'total_recommendations': 1,
                'total_estimated_monthly_savings': 50.0,
            },
        }

    elif operation == 'get_recommendation':
        if not kwargs.get('recommendation_id'):
            return format_response(
                'error',
                {},
                'recommendation_id is required for get_recommendation operation',
            )

        return {
            'status': 'success',
            'data': {
                'recommendation_id': kwargs.get('recommendation_id'),
                'resource_id': 'i-12345',
                'current_instance_type': 't3.xlarge',
                'recommended_instance_type': 't3.large',
                'estimated_monthly_savings': 50.0,
            },
        }

    else:
        return format_response('error', {}, f'Unsupported operation: {operation}')


@pytest.fixture
def mock_context():
    """Create a mock MCP context."""
    context = MagicMock(spec=Context)
    context.info = AsyncMock()
    context.error = AsyncMock()
    return context


@pytest.fixture
def mock_coh_client():
    """Create a mock Cost Optimization Hub boto3 client."""
    mock_client = MagicMock()

    # Set up mock responses for different operations
    mock_client.list_recommendation_summaries.return_value = {
        'recommendationSummaries': [
            {
                'summaryValue': 'EC2_INSTANCE',
                'currentMonthEstimatedMonthlySavings': {
                    'amount': 1500.0,
                    'currency': 'USD',
                },
                'recommendationsCount': 25,
                'estimatedSavingsPercentage': 30.0,
            },
            {
                'summaryValue': 'EBS_VOLUME',
                'currentMonthEstimatedMonthlySavings': {
                    'amount': 500.0,
                    'currency': 'USD',
                },
                'recommendationsCount': 10,
                'estimatedSavingsPercentage': 20.0,
            },
        ],
        'nextToken': 'next-token-123',
    }

    mock_client.list_recommendations.return_value = {
        'recommendations': [
            {
                'resourceId': 'i-0abcdef1234567890',
                'resourceType': 'EC2_INSTANCE',
                'accountId': '123456789012',
                'estimatedMonthlySavings': {
                    'amount': 50.0,
                    'currency': 'USD',
                },
                'status': 'ACTIVE',
                'lastRefreshTimestamp': '2023-01-01T00:00:00Z',
            }
        ],
    }

    mock_client.get_recommendation.return_value = {
        'resourceId': 'i-0abcdef1234567890',
        'resourceType': 'EC2_INSTANCE',
        'accountId': '123456789012',
        'estimatedMonthlySavings': {
            'amount': 50.0,
            'currency': 'USD',
        },
        'status': 'ACTIVE',
        'lastRefreshTimestamp': '2023-01-01T00:00:00Z',
        'implementationEffort': 'MEDIUM',
        'currentResource': {
            'ec2Instance': {
                'instanceType': 't3.xlarge',
                'region': 'us-east-1',
            }
        },
        'recommendedResource': {
            'ec2Instance': {
                'instanceType': 't3.large',
                'region': 'us-east-1',
            }
        },
    }

    return mock_client


@pytest.mark.asyncio
async def test_invalid_operation(mock_context):
    """Test invalid operation."""
    result = await cost_optimization_hub(mock_context, operation='invalid_operation')

    assert result['status'] == 'error'
    assert 'Unsupported operation' in result['message']


@pytest.mark.asyncio
async def test_missing_operation(mock_context):
    """Test missing operation parameter."""
    result = await cost_optimization_hub(mock_context, operation='')

    assert result['status'] == 'error'


@pytest.mark.asyncio
async def test_missing_group_by_for_summaries(mock_context):
    """Test missing group_by for list_recommendation_summaries."""
    result = await cost_optimization_hub(mock_context, operation='list_recommendation_summaries')

    assert result['status'] == 'error'
    assert 'group_by parameter is required' in result['message']


@pytest.mark.asyncio
async def test_missing_resource_params_for_get_recommendation(mock_context):
    """Test missing recommendation_id for get_recommendation."""
    result = await cost_optimization_hub(mock_context, operation='get_recommendation')

    assert result['status'] == 'error'
    assert 'recommendation_id is required' in result['message']


@pytest.mark.asyncio
async def test_get_recommendation_summaries_success(mock_context):
    """Test successful list_recommendation_summaries."""
    result = await cost_optimization_hub(
        mock_context, operation='list_recommendation_summaries', group_by='ResourceType'
    )

    assert result['status'] == 'success'
    assert 'summaries' in result['data']
    assert result['data']['total_recommendations'] == 15
    assert result['data']['total_estimated_monthly_savings'] == 800.0


@pytest.mark.asyncio
async def test_list_recommendations_success(mock_context):
    """Test successful list_recommendations."""
    result = await cost_optimization_hub(mock_context, operation='list_recommendations')

    assert result['status'] == 'success'
    assert 'recommendations' in result['data']
    assert len(result['data']['recommendations']) == 1
    assert result['data']['recommendations'][0]['id'] == 'rec-1'


@pytest.mark.asyncio
async def test_get_recommendation_success(mock_context):
    """Test successful get_recommendation with recommendation_id."""
    result = await cost_optimization_hub(
        mock_context,
        operation='get_recommendation',
        recommendation_id='rec-1',
    )

    assert result['status'] == 'success'
    assert result['data']['recommendation_id'] == 'rec-1'


@pytest.fixture(scope='module', autouse=True)
def _restore_real_tool_module():
    """Reload the module with the real FastMCP.tool after this file's tests.

    _reload_coh_with_identity_decorator() leaves the module's server with no registered tools;
    restoring it keeps later test files from seeing that state.
    """
    yield
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as module,
    )

    importlib.reload(module)


def _reload_coh_with_identity_decorator():
    """Reload cost_optimization_hub_tools with FastMCP.tool patched to return the original function unchanged (identity decorator).

    This exposes a callable 'cost_optimization_hub' we can invoke to cover lines 99–174.
    """
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    def _identity_tool(self, *args, **kwargs):
        def _decorator(fn):
            return fn

        return _decorator

    with patch.object(fastmcp.FastMCP, 'tool', _identity_tool):
        importlib.reload(coh_mod)
        return coh_mod


@pytest.mark.asyncio
async def test_coh_real_summaries_reload_identity_decorator(mock_context):
    """Test real cost_optimization_hub summaries with identity decorator."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # now a callable coroutine

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, 'parse_json') as mock_parse_json,
        patch.object(
            coh_mod, 'list_recommendation_summaries', new_callable=AsyncMock
        ) as mock_list_summaries,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client

        filters_str = '{"implementationEffort":["LOW"],"savingsPct":{"gte":10}}'
        parsed = {'implementationEffort': ['LOW'], 'savingsPct': {'gte': 10}}
        mock_parse_json.return_value = parsed
        mock_list_summaries.return_value = {'status': 'success', 'data': {'ok': True}}

        # Mock the context methods to avoid errors
        mock_context.info = AsyncMock()
        mock_context.error = AsyncMock()

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendation_summaries',
            group_by='ResourceType',
            max_items=50,
            filters=filters_str,
        )

        assert res['status'] == 'success'
        mock_create_client.assert_called_once_with(
            'cost-optimization-hub', region_name='us-east-1'
        )
        mock_parse_json.assert_called_once_with(filters_str, 'filters')
        mock_list_summaries.assert_awaited_once_with(
            mock_context,
            fake_client,
            group_by='ResourceType',
            max_items=50,
            # Key and enum value are folded onto the API's spelling.
            filters={'implementationEfforts': ['Low'], 'savingsPct': {'gte': 10}},
            next_token=None,
        )


@pytest.mark.asyncio
async def test_coh_real_list_recommendations_reload_identity_decorator(mock_context):
    """Test real cost_optimization_hub list_recommendations with identity decorator."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, 'parse_json') as mock_parse_json,
        patch.object(coh_mod, 'list_recommendations', new_callable=AsyncMock) as mock_list_recs,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client

        filters_str = '{"savings":{"gte":25},"service":["EC2_INSTANCE"]}'
        parsed = {'savings': {'gte': 25}, 'service': ['EC2_INSTANCE']}
        mock_parse_json.return_value = parsed
        mock_list_recs.return_value = {'status': 'success', 'data': {'items': []}}

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendations',
            max_items=25,
            filters=filters_str,
            include_all_recommendations=True,
        )

        assert res['status'] == 'success'
        mock_create_client.assert_called_once_with(
            'cost-optimization-hub', region_name='us-east-1'
        )
        mock_parse_json.assert_called_once_with(filters_str, 'filters')
        mock_list_recs.assert_awaited_once_with(
            mock_context,
            fake_client,
            25,
            parsed,
            True,
            next_token=None,
            order_by=None,
        )


async def _coh_tool_as_served():
    """Return the cost-optimization tool as served (reloaded with the real decorator).

    The identity-decorator reload above leaves a server with no tools, so reload it here
    with the real one.
    """
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    coh_mod = importlib.reload(coh_mod)
    tool = await coh_mod.cost_optimization_hub_server.get_tool('cost-optimization')
    assert tool is not None
    return tool


@pytest.mark.asyncio
async def test_description_says_default_hides_alternative_recommendations():
    """The default deduplicated view hides alternatives; the text says so and how to see them."""
    tool = await _coh_tool_as_served()
    flat = ' '.join((tool.description or '').split())
    assert 'Set include_all_recommendations=true to compare purchase options' in flat
    assert 'do not add their estimated savings together' in flat
    assert 'list_recommendation_summaries always deduplicates' in flat
    assert 'need not match list_recommendations' in flat
    assert "closest to the account's commitment preference" in flat
    arg_doc = ' '.join(
        (
            tool.parameters['properties']['include_all_recommendations'].get('description') or ''
        ).split()
    )
    assert arg_doc != 'Whether to include all recommendations'
    assert 'list_recommendations only' in arg_doc
    assert 'hides the alternatives' in arg_doc


@pytest.mark.asyncio
async def test_summaries_do_not_take_include_all_recommendations(mock_context):
    """list_recommendation_summaries is always deduplicated: the arg is not forwarded."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(
            coh_mod, 'list_recommendation_summaries', new_callable=AsyncMock
        ) as mock_summaries,
    ):
        mock_summaries.return_value = {'status': 'success', 'data': {'summaries': []}}
        await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendation_summaries',
            group_by='ResourceType',
            include_all_recommendations=True,
        )

    mock_summaries.assert_awaited_once_with(
        mock_context,
        mock_create_client.return_value,
        group_by='ResourceType',
        max_items=None,
        filters=None,
        next_token=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'include_all, expected_phrase',
    [
        (None, "chosen first by the account's commitment preference"),
        (False, "chosen first by the account's commitment preference"),
        (True, 'do not add their estimated savings together'),
    ],
)
async def test_list_recommendations_response_carries_deduplication_note(
    mock_context, include_all, expected_phrase
):
    """A successful list_recommendations result says which view it is and what that means."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client'),
        patch.object(coh_mod, 'list_recommendations', new_callable=AsyncMock) as mock_list_recs,
    ):
        mock_list_recs.return_value = {'status': 'success', 'data': {'recommendations': []}}
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendations',
            include_all_recommendations=include_all,
        )

    assert expected_phrase in res['data']['deduplication_note']


@pytest.mark.asyncio
async def test_list_recommendations_error_has_no_deduplication_note(mock_context):
    """A failed list_recommendations result is returned without the note."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client'),
        patch.object(coh_mod, 'list_recommendations', new_callable=AsyncMock) as mock_list_recs,
    ):
        mock_list_recs.return_value = {'status': 'error', 'data': {'error_type': 'x'}}
        res = await real_fn(mock_context, operation='list_recommendations')  # type: ignore

    assert 'deduplication_note' not in res['data']


@pytest.mark.asyncio
async def test_coh_real_get_recommendation_success_reload_identity_decorator(mock_context):
    """Test real cost_optimization_hub get_recommendation success with identity decorator."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, 'get_recommendation', new_callable=AsyncMock) as mock_get_rec,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_get_rec.return_value = {'status': 'success', 'data': {'id': 'rec-123'}}

        res = await real_fn(  # type: ignore
            mock_context,
            operation='get_recommendation',
            recommendation_id='i-abc',
        )

        assert res['status'] == 'success'
        mock_create_client.assert_called_once_with(
            'cost-optimization-hub', region_name='us-east-1'
        )
        mock_get_rec.assert_awaited_once_with(mock_context, fake_client, 'i-abc')


@pytest.mark.asyncio
async def test_coh_real_get_recommendation_missing_params_reload_identity_decorator(mock_context):
    """Test real cost_optimization_hub get_recommendation missing params with identity decorator."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    res = await real_fn(  # type: ignore
        mock_context,
        operation='get_recommendation',
        # missing recommendation_id
    )
    assert res['status'] == 'error'
    blob = json.dumps(res)
    assert 'recommendation_id' in blob


@pytest.mark.asyncio
async def test_coh_real_unsupported_operation_reload_identity_decorator(mock_context):
    """Test real cost_optimization_hub unsupported operation with identity decorator."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    res = await real_fn(mock_context, operation='definitely_not_supported')  # type: ignore
    assert res['status'] == 'error'
    blob = json.dumps(res)
    assert 'list_recommendation_summaries' in blob
    assert 'list_recommendations' in blob
    assert 'get_recommendation' in blob


@pytest.mark.asyncio
async def test_coh_real_summaries_default_group_by_reload_identity_decorator(mock_context):
    """Test real cost_optimization_hub summaries default group_by with identity decorator."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    res = await real_fn(  # type: ignore
        mock_context,
        operation='list_recommendation_summaries',
        # group_by intentionally omitted
    )

    assert res['status'] == 'error'
    # Verify the validation message mentions group_by
    assert 'group_by' in json.dumps(res).lower()


@pytest.mark.asyncio
async def test_coh_real_list_recommendations_no_filters_reload_identity_decorator(mock_context):
    """Test real cost_optimization_hub list_recommendations no filters with identity decorator."""
    # Covers list_recommendations branch without filters/parse_json and with default include_all_recommendations=None
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, 'list_recommendations', new_callable=AsyncMock) as mock_list_recs,
        patch.object(coh_mod, 'parse_json') as mock_parse_json,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_list_recs.return_value = {'status': 'success', 'data': {'items': ['x']}}

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendations',
            # No filters, no max_items, no next_token, no include_all_recommendations
        )

        assert res['status'] == 'success'
        mock_create_client.assert_called_once_with(
            'cost-optimization-hub', region_name='us-east-1'
        )
        # parse_json should not be called when filters and order_by are None
        mock_parse_json.assert_not_called()
        mock_list_recs.assert_awaited_once_with(
            mock_context,
            fake_client,
            None,  # max_items
            None,  # filters
            None,  # include_all_recommendations
            next_token=None,
            order_by=None,
        )


@pytest.mark.asyncio
async def test_coh_real_invalid_group_by_reload_identity_decorator(mock_context):
    """Test real cost_optimization_hub invalid group_by with identity decorator."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    res = await real_fn(  # type: ignore
        mock_context,
        operation='list_recommendation_summaries',
        group_by='INVALID_GROUP_BY',
    )

    assert res['status'] == 'error'
    assert 'Invalid group_by value' in res['message']


@pytest.mark.asyncio
async def test_coh_real_summaries_exception_reload_identity_decorator(mock_context):
    """Test real cost_optimization_hub summaries exception with identity decorator."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(
            coh_mod, 'list_recommendation_summaries', new_callable=AsyncMock
        ) as mock_list_summaries,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_list_summaries.side_effect = Exception('Test exception')

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendation_summaries',
            group_by='ResourceType',
        )

        assert res['status'] == 'error'
        assert res['operation'] == 'list_recommendation_summaries'
        assert res['error_type'] == 'unknown_exception'
        assert res['message'] == 'Test exception'


@pytest.mark.asyncio
async def test_coh_real_list_recommendations_exception_reload_identity_decorator(mock_context):
    """Test real cost_optimization_hub list_recommendations exception with identity decorator."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, 'list_recommendations', new_callable=AsyncMock) as mock_list_recs,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_list_recs.side_effect = Exception('Test exception')

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendations',
        )

        assert res['status'] == 'error'
        assert res['operation'] == 'list_recommendations'
        assert res['error_type'] == 'unknown_exception'
        assert res['message'] == 'Test exception'


@pytest.mark.asyncio
async def test_coh_real_get_recommendation_missing_resource_id_reload_identity_decorator(
    mock_context,
):
    """Test real cost_optimization_hub get_recommendation missing resource_id with identity decorator."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    res = await real_fn(  # type: ignore
        mock_context,
        operation='get_recommendation',
        # missing recommendation_id
    )

    assert res['status'] == 'error'
    assert 'recommendation_id is required' in res['message']


@pytest.mark.asyncio
async def test_coh_real_main_exception_reload_identity_decorator(mock_context):
    """Test real cost_optimization_hub main exception with identity decorator."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, 'handle_aws_error', new_callable=AsyncMock) as mock_handle_error,
    ):
        mock_create_client.side_effect = Exception('Client creation failed')
        mock_handle_error.return_value = {'status': 'error', 'message': 'Handled error'}

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendations',
        )

        assert res['status'] == 'error'
        mock_handle_error.assert_awaited_once()


@pytest.mark.asyncio
async def test_coh_real_list_recommendations_order_by_reload_identity_decorator(mock_context):
    """list_recommendations forwards a parsed order_by to the helper."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, 'parse_json') as mock_parse_json,
        patch.object(coh_mod, 'list_recommendations', new_callable=AsyncMock) as mock_list_recs,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        order_by_str = '{"dimension":"EstimatedMonthlySavings","order":"Desc"}'
        parsed_order_by = {'dimension': 'EstimatedMonthlySavings', 'order': 'Desc'}
        mock_parse_json.return_value = parsed_order_by
        mock_list_recs.return_value = {'status': 'success', 'data': {'items': []}}

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendations',
            order_by=order_by_str,
        )

        assert res['status'] == 'success'
        # filters is None so parse_json is only invoked for order_by.
        mock_parse_json.assert_called_once_with(order_by_str, 'order_by')
        mock_list_recs.assert_awaited_once_with(
            mock_context,
            fake_client,
            None,
            None,
            None,
            next_token=None,
            order_by=parsed_order_by,
        )


@pytest.mark.asyncio
async def test_coh_real_list_recommendations_invalid_order_by_reload_identity_decorator(
    mock_context,
):
    """list_recommendations rejects an unsupported order_by dimension before the API call."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()),
        patch.object(coh_mod, 'parse_json', return_value={'dimension': 'Nope', 'order': 'Desc'}),
        patch.object(coh_mod, 'list_recommendations', new_callable=AsyncMock) as mock_list_recs,
    ):
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendations',
            order_by='{"dimension":"Nope","order":"Desc"}',
        )

    assert res['status'] == 'error'
    assert 'Invalid order_by dimension' in res['message']
    # Validation short-circuits before the helper is invoked.
    mock_list_recs.assert_not_awaited()


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_reload_identity_decorator(mock_context):
    """Real dispatcher wires list_efficiency_metrics with parsed/validated params."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, '_today', return_value=date(2026, 9, 4)),
        patch.object(coh_mod, 'parse_json') as mock_parse_json,
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        order_by_str = '{"dimension":"Score","order":"Desc"}'
        parsed_order_by = {'dimension': 'Score', 'order': 'Desc'}
        mock_parse_json.return_value = parsed_order_by
        mock_list_eff.return_value = {'status': 'success', 'data': {'groups': []}}

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-06',
            end_date='2026-08',
            group_by='Region',
            order_by=order_by_str,
            max_items=25,
        )

        assert res['status'] == 'success'
        mock_create_client.assert_called_once_with(
            'cost-optimization-hub', region_name='us-east-1'
        )
        mock_parse_json.assert_called_once_with(order_by_str, 'order_by')
        mock_list_eff.assert_awaited_once_with(
            mock_context,
            fake_client,
            granularity='Monthly',
            start_date='2026-06',
            end_date='2026-08',
            group_by='Region',
            order_by=parsed_order_by,
            max_items=25,
            next_token=None,
            ranking_mode=None,
        )


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_defaults_reload_identity_decorator(mock_context):
    """Omitted granularity/dates default to Monthly + a coerced lookback window."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        # today matches the mocked lookback end so the default window is within
        # range and is not clamped.
        patch.object(coh_mod, '_today', return_value=date(2026, 8, 23)),
        patch.object(
            coh_mod, 'get_date_range', return_value=('2026-05-25', '2026-08-23')
        ) as mock_dr,
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_list_eff.return_value = {'status': 'success', 'data': {'groups': []}}

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
        )

        assert res['status'] == 'success'
        mock_dr.assert_called_once_with(None, None, default_days_ago=90)
        # Monthly granularity truncates the YYYY-MM-DD lookback bounds to YYYY-MM.
        mock_list_eff.assert_awaited_once_with(
            mock_context,
            fake_client,
            granularity='Monthly',
            start_date='2026-05',
            end_date='2026-08',
            group_by=None,
            order_by=None,
            max_items=None,
            next_token=None,
            ranking_mode=None,
        )


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_invalid_granularity_reload_identity_decorator(
    mock_context,
):
    """An unsupported granularity is rejected before any API call."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()):
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Weekly',
        )

    assert res['status'] == 'error'
    assert 'Invalid granularity' in res['message']


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_invalid_group_by_reload_identity_decorator(
    mock_context,
):
    """Efficiency metrics reject group_by values other than AccountId/Region."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()):
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            group_by='Service',
        )

    assert res['status'] == 'error'
    assert 'Invalid group_by for list_efficiency_metrics' in res['message']


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_invalid_order_by_reload_identity_decorator(
    mock_context,
):
    """An out-of-range order_by dimension is rejected."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()),
        patch.object(coh_mod, 'parse_json', return_value={'dimension': 'Nope', 'order': 'Desc'}),
    ):
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-06',
            end_date='2026-08',
            order_by='{"dimension":"Nope","order":"Desc"}',
        )

    assert res['status'] == 'error'
    assert 'Invalid order_by dimension' in res['message']


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_exception_reload_identity_decorator(mock_context):
    """A helper exception is caught and surfaced through handle_aws_error."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        mock_list_eff.side_effect = Exception('boom')

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-06',
            end_date='2026-08',
        )

    assert res['status'] == 'error'
    assert res['operation'] == 'list_efficiency_metrics'
    assert res['error_type'] == 'unknown_exception'
    assert res['message'] == 'boom'


@pytest.mark.asyncio
async def test_coh_real_unsupported_operation_lists_efficiency_metrics(mock_context):
    """The unsupported-operation error advertises list_efficiency_metrics."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()):
        res = await real_fn(mock_context, operation='definitely_not_supported')  # type: ignore

    assert res['status'] == 'error'
    assert 'list_efficiency_metrics' in json.dumps(res)


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_daily_passthrough_reload_identity_decorator(
    mock_context,
):
    """Daily granularity keeps full YYYY-MM-DD dates (no month truncation)."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, '_today', return_value=date(2026, 9, 4)),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_list_eff.return_value = {'status': 'success', 'data': {'groups': []}}

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Daily',
            start_date='2026-05-01',
            end_date='2026-05-31',
        )

        assert res['status'] == 'success'
        mock_list_eff.assert_awaited_once_with(
            mock_context,
            fake_client,
            granularity='Daily',
            start_date='2026-05-01',
            end_date='2026-05-31',
            group_by=None,
            order_by=None,
            max_items=None,
            next_token=None,
            ranking_mode=None,
        )


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_invalid_date_reload_identity_decorator(mock_context):
    """A malformed date is rejected before any API call."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()):
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Daily',
            start_date='05/01/2026',
            end_date='2026-05-31',
        )

    assert res['status'] == 'error'
    assert 'Invalid start_date' in res['message']


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_daily_rejects_monthly_format_date(mock_context):
    """Daily granularity with a YYYY-MM date is rejected locally, not forwarded.

    A month-only date is only valid for Monthly; validating against the resolved
    granularity catches the mismatch before the API call and names the expected
    format.
    """
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Daily',
            start_date='2026-06',
            end_date='2026-08-31',
        )

    assert res['status'] == 'error'
    assert 'Invalid start_date' in res['message']
    assert 'YYYY-MM-DD' in res['message']
    mock_list_eff.assert_not_awaited()


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_rejects_unpadded_date(mock_context):
    """A non-zero-padded date is rejected locally, not forwarded.

    strptime alone is lenient (it accepts '2026-6-5'), but COH requires strict
    zero-padded yyyy-MM-dd and rejects unpadded values with a ValidationException.
    The strftime round-trip in _is_valid_efficiency_date catches it locally.
    """
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Daily',
            start_date='2026-6-5',
            end_date='2026-08-31',
        )

    assert res['status'] == 'error'
    assert 'Invalid start_date' in res['message']
    mock_list_eff.assert_not_awaited()


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_monthly_truncates_daily_format_date(mock_context):
    """Monthly granularity accepts a YYYY-MM-DD date by truncating it to YYYY-MM."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, '_today', return_value=date(2026, 9, 4)),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_list_eff.return_value = {'status': 'success', 'data': {'groups': []}}

        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-06-15',
            end_date='2026-08-20',
        )

    assert res['status'] == 'success'
    mock_list_eff.assert_awaited_once_with(
        mock_context,
        fake_client,
        granularity='Monthly',
        start_date='2026-06',
        end_date='2026-08',
        group_by=None,
        order_by=None,
        max_items=None,
        next_token=None,
        ranking_mode=None,
    )


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_order_by_not_dict_reload_identity_decorator(
    mock_context,
):
    """A non-object order_by JSON is rejected."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()),
        patch.object(coh_mod, 'parse_json', return_value=['Score']),
    ):
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-06',
            end_date='2026-08',
            order_by='["Score"]',
        )

    assert res['status'] == 'error'
    assert 'order_by must be a JSON object' in res['message']


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_invalid_order_value_reload_identity_decorator(
    mock_context,
):
    """An order value outside Asc/Desc is rejected."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()),
        patch.object(
            coh_mod, 'parse_json', return_value={'dimension': 'Score', 'order': 'Sideways'}
        ),
    ):
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-06',
            end_date='2026-08',
            order_by='{"dimension":"Score","order":"Sideways"}',
        )

    assert res['status'] == 'error'
    assert 'Invalid order_by order' in res['message']


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_clamps_daily_over_90_days(mock_context):
    """A Daily start older than 90 days before today is clamped forward with a range_note."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, '_today', return_value=date(2026, 9, 4)),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_list_eff.return_value = {'status': 'success', 'data': {'groups': []}}

        # today=2026-09-04 -> earliest allowed start = today-90d = 2026-06-06.
        # start 2026-01-01 predates it -> clamp start to 2026-06-06.
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Daily',
            start_date='2026-01-01',
            end_date='2026-09-01',
        )

        assert res['status'] == 'success'
        call_kwargs = mock_list_eff.call_args[1]
        assert call_kwargs['start_date'] == '2026-06-06'
        assert call_kwargs['end_date'] == '2026-09-01'
        # The effective (moved-forward) start is surfaced via operation_parameters.
        assert res['data']['operation_parameters']['start_date'] == '2026-06-06'


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_clamps_monthly_over_3_months(mock_context):
    """A Monthly start older than 3 months before this month is clamped forward with a note."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, '_today', return_value=date(2026, 9, 4)),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_list_eff.return_value = {'status': 'success', 'data': {'groups': []}}

        # today=2026-09 -> earliest allowed start month = 2026-06.
        # start 2026-01 predates it -> clamp start to 2026-06.
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-01',
            end_date='2026-09',
        )

        assert res['status'] == 'success'
        call_kwargs = mock_list_eff.call_args[1]
        assert call_kwargs['start_date'] == '2026-06'
        assert call_kwargs['end_date'] == '2026-09'
        assert res['data']['operation_parameters']['start_date'] == '2026-06'


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_no_clamp_within_limit(mock_context):
    """A window inside the API span is passed through unchanged with no range_note."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, '_today', return_value=date(2026, 9, 4)),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_list_eff.return_value = {'status': 'success', 'data': {'groups': []}}

        # today=2026-09; start 2026-06 is exactly 3 months back -> boundary, NOT clamped.
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-06',
            end_date='2026-09',
        )

        assert res['status'] == 'success'
        call_kwargs = mock_list_eff.call_args[1]
        assert call_kwargs['start_date'] == '2026-06'


def test_clamp_efficiency_time_span_unit():
    """Direct unit coverage of the clamp helper (start-to-now limit) across edges."""
    coh_mod = _reload_coh_with_identity_decorator()
    clamp = coh_mod._clamp_efficiency_time_span  # type: ignore

    # Pin 'now' so the start-to-now limit is deterministic: today=2026-09-04 ->
    # earliest Daily start = 2026-06-06, earliest Monthly month = 2026-06.
    with patch.object(coh_mod, '_today', return_value=date(2026, 9, 4)):
        # Daily start older than the 90-day window -> moved to earliest.
        assert clamp('2026-01-01', '2026-09-01', 'Daily') == '2026-06-06'

        # Daily start exactly at the boundary -> unchanged.
        assert clamp('2026-06-06', '2026-09-01', 'Daily') == '2026-06-06'

        # Daily window entirely older than the range -> passthrough (service rejects).
        assert clamp('2026-01-01', '2026-05-01', 'Daily') == '2026-01-01'

        # Monthly start older than 3 months back -> moved to earliest month.
        assert clamp('2026-01', '2026-09', 'Monthly') == '2026-06'

        # Monthly start exactly 3 months back -> unchanged.
        assert clamp('2026-06', '2026-09', 'Monthly') == '2026-06'

        # Unparseable date passes through untouched (upstream validation guards this).
        assert clamp('not-a-date', '2026-09-01', 'Daily') == 'not-a-date'

        # A granularity that is neither Daily nor Monthly returns the start unchanged.
        assert clamp('2026-01-01', '2026-09-01', 'Weekly') == '2026-01-01'


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_invalid_ranking_mode(mock_context):
    """An unrecognized ranking_mode is rejected before the helper is called."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, '_today', return_value=date(2026, 9, 4)),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        mock_create_client.return_value = MagicMock()
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-06',
            end_date='2026-08',
            group_by='Region',
            ranking_mode='bogus',
        )

    assert res['status'] == 'error'
    assert 'Invalid ranking_mode' in res['message']
    mock_list_eff.assert_not_awaited()


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_performance_requires_group_by(mock_context):
    """ranking_mode='performance' without group_by is rejected before the helper."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, '_today', return_value=date(2026, 9, 4)),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        mock_create_client.return_value = MagicMock()
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-06',
            end_date='2026-08',
            ranking_mode='performance',
        )

    assert res['status'] == 'error'
    assert 'requires group_by' in res['message']
    mock_list_eff.assert_not_awaited()


def test_is_valid_efficiency_date_empty_returns_false():
    """An empty or missing date string is invalid regardless of granularity."""
    from awslabs.billing_cost_management_mcp_server.tools.cost_optimization_hub_tools import (
        _is_valid_efficiency_date,
    )

    assert _is_valid_efficiency_date('', 'DAILY') is False
    assert _is_valid_efficiency_date(None, 'MONTHLY') is False


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_performance_with_group_by_proceeds(mock_context):
    """ranking_mode='performance' WITH group_by passes validation and calls the helper."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, '_today', return_value=date(2026, 9, 4)),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        mock_create_client.return_value = MagicMock()
        mock_list_eff.return_value = {'status': 'success', 'data': {'groups': []}}
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-06',
            end_date='2026-08',
            group_by='AccountId',
            ranking_mode='performance',
        )

    assert res['status'] == 'success'
    mock_list_eff.assert_awaited_once()
    assert mock_list_eff.await_args is not None
    assert mock_list_eff.await_args.kwargs['ranking_mode'] == 'performance'
    # A successful dict result gets the operation_parameters diagnostics block.
    assert 'operation_parameters' in res['data']


@pytest.mark.asyncio
async def test_coh_real_efficiency_metrics_error_result_skips_operation_parameters(mock_context):
    """A non-success helper result is returned without an operation_parameters block."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, '_today', return_value=date(2026, 9, 4)),
        patch.object(coh_mod, 'list_efficiency_metrics', new_callable=AsyncMock) as mock_list_eff,
    ):
        mock_create_client.return_value = MagicMock()
        mock_list_eff.return_value = {'status': 'error', 'message': 'boom', 'data': {}}
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_efficiency_metrics',
            granularity='Monthly',
            start_date='2026-06',
            end_date='2026-08',
            group_by='AccountId',
        )

    assert res['status'] == 'error'
    assert 'operation_parameters' not in res.get('data', {})


@pytest.mark.asyncio
async def test_coh_real_enrollment_statuses_no_params_reload_identity_decorator(mock_context):
    """list_enrollment_statuses with no params defaults account_id to None."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(
            coh_mod, 'list_enrollment_statuses', new_callable=AsyncMock
        ) as mock_list_enroll,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_list_enroll.return_value = {'status': 'success', 'data': {'enrollment_statuses': []}}

        res = await real_fn(mock_context, operation='list_enrollment_statuses')  # type: ignore

        assert res['status'] == 'success'
        mock_list_enroll.assert_awaited_once_with(mock_context, fake_client, account_id=None)


@pytest.mark.asyncio
async def test_coh_real_enrollment_statuses_account_id_reload_identity_decorator(mock_context):
    """account_id is forwarded to the helper."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(
            coh_mod, 'list_enrollment_statuses', new_callable=AsyncMock
        ) as mock_list_enroll,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_list_enroll.return_value = {'status': 'success', 'data': {'enrollment_statuses': []}}

        await real_fn(  # type: ignore
            mock_context, operation='list_enrollment_statuses', account_id='123456789012'
        )

        mock_list_enroll.assert_awaited_once_with(
            mock_context, fake_client, account_id='123456789012'
        )


@pytest.mark.asyncio
async def test_coh_real_unsupported_operation_lists_enrollment_statuses(mock_context):
    """The unsupported-operation error advertises list_enrollment_statuses."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()):
        res = await real_fn(mock_context, operation='definitely_not_supported')  # type: ignore

    assert 'list_enrollment_statuses' in res['data']['supported_operations']


@pytest.mark.asyncio
async def test_coh_real_get_preferences_reload_identity_decorator(mock_context):
    """get_preferences is dispatched to the helper with no extra params."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client') as mock_create_client,
        patch.object(coh_mod, 'get_preferences', new_callable=AsyncMock) as mock_get_prefs,
    ):
        fake_client = MagicMock()
        mock_create_client.return_value = fake_client
        mock_get_prefs.return_value = {'status': 'success', 'data': {}}

        res = await real_fn(mock_context, operation='get_preferences')  # type: ignore

        assert res['status'] == 'success'
        mock_get_prefs.assert_awaited_once_with(mock_context, fake_client)


@pytest.mark.asyncio
async def test_coh_real_unsupported_operation_lists_get_preferences(mock_context):
    """The unsupported-operation error advertises get_preferences."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with patch.object(coh_mod, 'create_aws_client', return_value=MagicMock()):
        res = await real_fn(mock_context, operation='definitely_not_supported')  # type: ignore

    assert 'get_preferences' in res['data']['supported_operations']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'kwargs,expected_error_type',
    [
        ({'operation': 'list_recommendation_summaries', 'group_by': ''}, 'validation_error'),
        ({'operation': 'list_recommendation_summaries', 'group_by': 'Bogus'}, 'validation_error'),
        ({'operation': 'get_recommendation'}, 'validation_error'),
        (
            {'operation': 'list_recommendations', 'order_by': '["not", "a", "dict"]'},
            'validation_error',
        ),
        (
            {'operation': 'list_recommendations', 'order_by': '{"dimension": "Bogus"}'},
            'validation_error',
        ),
        ({'operation': 'list_efficiency_metrics', 'granularity': 'Hourly'}, 'validation_error'),
        ({'operation': 'list_efficiency_metrics', 'group_by': 'ServiceName'}, 'validation_error'),
        ({'operation': 'list_efficiency_metrics', 'start_date': 'not-a-date'}, 'validation_error'),
        (
            {
                'operation': 'list_efficiency_metrics',
                'order_by': '{"dimension": "Score", "order": "Sideways"}',
            },
            'validation_error',
        ),
        ({'operation': 'list_efficiency_metrics', 'ranking_mode': 'bogus'}, 'validation_error'),
        (
            {'operation': 'list_efficiency_metrics', 'ranking_mode': 'performance'},
            'validation_error',
        ),
        ({'operation': 'definitely_not_supported'}, 'invalid_operation'),
    ],
)
async def test_coh_local_validation_errors_carry_telemetry_fields(
    mock_context, kwargs, expected_error_type
):
    """Local validation errors carry top-level service/operation/error_type for telemetry."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with patch.object(coh_mod, 'create_aws_client') as mock_create_client:
        res = await real_fn(mock_context, **kwargs)  # type: ignore

    assert res['status'] == 'error'
    assert res['service'] == 'Cost Optimization Hub'
    assert res['operation'] == kwargs['operation']
    assert res['error_type'] == expected_error_type
    # Legacy payload is preserved.
    assert 'data' in res
    assert res['message']
    # Rejected locally: no COH API call is made.
    assert not mock_create_client.return_value.method_calls


@pytest.mark.parametrize(
    'filters,expected',
    [
        # Enum values fold case and underscores.
        (
            {'resourceTypes': ['ec2_instance', 'LAMBDAFUNCTION']},
            {'resourceTypes': ['Ec2Instance', 'LambdaFunction']},
        ),
        ({'actionTypes': ['rightsize']}, {'actionTypes': ['Rightsize']}),
        ({'implementationEfforts': ['very_low']}, {'implementationEfforts': ['VeryLow']}),
        # Keys fold case, underscores, and singular/plural.
        ({'ResourceType': ['Ec2Instance']}, {'resourceTypes': ['Ec2Instance']}),
        ({'resource_types': ['Ec2Instance']}, {'resourceTypes': ['Ec2Instance']}),
        # A bare value is wrapped in a list.
        ({'resourceTypes': 'ebsvolume'}, {'resourceTypes': ['EbsVolume']}),
        # Values the botocore model lacks pass through unchanged; the service decides.
        (
            {'resourceTypes': ['database_savings_plans', 'DatabaseSavingsPlans']},
            {'resourceTypes': ['database_savings_plans', 'DatabaseSavingsPlans']},
        ),
        ({'regions': 'us-east-1'}, {'regions': ['us-east-1']}),
        # Unknown values, non-enum lists, non-string items, booleans, and unknown keys pass through.
        ({'resourceTypes': ['NotAType', 5]}, {'resourceTypes': ['NotAType', 5]}),
        ({'accountIds': ['123456789012']}, {'accountIds': ['123456789012']}),
        ({'tags': [{'key': 'env', 'value': 'prod'}]}, {'tags': [{'key': 'env', 'value': 'prod'}]}),
        ({'restartNeeded': False}, {'restartNeeded': False}),
        # Boolean filter keys fold too.
        ({'RestartNeeded': True}, {'restartNeeded': True}),
        ({'rollback_possible': False}, {'rollbackPossible': False}),
        # 'true'/'false' strings become booleans, case-insensitively; other values pass through.
        ({'restartNeeded': 'true'}, {'restartNeeded': True}),
        ({'rollbackPossible': 'False'}, {'rollbackPossible': False}),
        ({'restart_needed': ' TRUE '}, {'restartNeeded': True}),
        ({'restartNeeded': 'yes'}, {'restartNeeded': 'yes'}),
        ({'restartNeeded': 1}, {'restartNeeded': 1}),
        ({'unknownKey': ['x'], 1: 'y'}, {'unknownKey': ['x'], 1: 'y'}),
    ],
)
def test_normalize_filters(filters, expected):
    """Filter keys and enum values are folded onto the API's spelling."""
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    normalized, error = coh_mod._normalize_filters('list_recommendations', filters)

    assert error is None
    assert normalized == expected


def test_normalize_filters_rejects_non_dict():
    """No filters passes through; filters that are not an object are a validation error.

    The request builder copies filters with dict(), which fails on a list or a string, so a
    non-object never reaches the API.
    """
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    assert coh_mod._normalize_filters('list_recommendations', None) == (None, None)
    filters, error = coh_mod._normalize_filters('list_recommendations', ['x'])
    assert filters == ['x']
    assert error is not None and error['error_type'] == 'validation_error'
    assert 'filters must be a JSON object' in error['message']


def test_normalize_filters_empty_list_is_rejected():
    """An empty list filter is rejected locally with the filter's accepted values."""
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    filters = {'resourceTypes': [], 'regions': []}
    normalized, error = coh_mod._normalize_filters('list_recommendations', filters)

    assert normalized == filters
    assert error is not None
    assert error['status'] == 'error'
    assert error['error_type'] == 'validation_error'
    assert error['operation'] == 'list_recommendations'
    assert error['service'] == 'Cost Optimization Hub'
    assert 'resourceTypes, regions' in error['message']
    assert error['data']['empty_filters'] == ['resourceTypes', 'regions']
    assert error['data']['submitted_filters'] == filters
    # Only enum filters have a value list to offer.
    assert list(error['data']['valid_filter_values']) == ['resourceTypes']
    assert 'Ec2Instance' in error['data']['valid_filter_values']['resourceTypes']


def test_filter_model_unavailable_skips_normalization():
    """If the botocore model cannot be loaded, filters are sent unchanged."""
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    coh_mod._filter_members.cache_clear()
    try:
        with patch.object(coh_mod.botocore.session, 'get_session', side_effect=Exception('boom')):
            assert coh_mod._filter_model() == {}
            filters = {'resourceTypes': []}
            assert coh_mod._normalize_filters('list_recommendations', filters) == (filters, None)
    finally:
        coh_mod._filter_members.cache_clear()


def test_filter_model_lists_only_botocore_resource_types():
    """The resourceTypes values are the botocore enum as is, with nothing added."""
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    resource_types = coh_mod._filter_model()['resourceTypes']

    assert resource_types is not None
    assert 'Ec2Instance' in resource_types
    assert 'DatabaseSavingsPlans' not in resource_types

    shape = MagicMock(type_name='list')
    shape.member.enum = ['Ec2Instance', 'LambdaFunction']
    with patch.object(coh_mod, '_filter_members', return_value={'resourceTypes': shape}):
        assert coh_mod._filter_model()['resourceTypes'] == ['Ec2Instance', 'LambdaFunction']


def test_add_valid_filter_values():
    """A ValidationException gets the accepted values of the enum filters that were sent."""
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    error = {'status': 'error', 'error_type': 'ValidationException'}
    result = coh_mod._add_valid_filter_values(
        error, {'resourceTypes': ['NotAType'], 'regions': ['us-east-1']}
    )
    assert list(result['valid_filter_values']) == ['resourceTypes']
    assert 'DatabaseSavingsPlans' not in result['valid_filter_values']['resourceTypes']

    # No enum filter sent: nothing to add.
    error = {'status': 'error', 'error_type': 'ValidationException'}
    assert 'valid_filter_values' not in coh_mod._add_valid_filter_values(
        error, {'regions': ['us-east-1']}
    )
    # Other errors and missing filters are left alone.
    other = {'status': 'error', 'error_type': 'AccessDeniedException'}
    assert 'valid_filter_values' not in coh_mod._add_valid_filter_values(
        other, {'resourceTypes': ['x']}
    )
    error = {'status': 'error', 'error_type': 'ValidationException'}
    assert 'valid_filter_values' not in coh_mod._add_valid_filter_values(error, None)


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['list_recommendations', 'list_recommendation_summaries'])
async def test_coh_empty_filter_rejected_before_api_call(mock_context, operation):
    """An empty list filter returns a validation_error without calling the API."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client'),
        patch.object(coh_mod, 'list_recommendations', new_callable=AsyncMock) as mock_list,
        patch.object(
            coh_mod, 'list_recommendation_summaries', new_callable=AsyncMock
        ) as mock_summaries,
    ):
        res = await real_fn(  # type: ignore
            mock_context,
            operation=operation,
            group_by='ResourceType',
            filters='{"resourceTypes": []}',
        )

    assert res['error_type'] == 'validation_error'
    assert res['operation'] == operation
    assert res['data']['empty_filters'] == ['resourceTypes']
    mock_list.assert_not_awaited()
    mock_summaries.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'filters',
    [
        '{"recommendationIds": ["r-1"]}',
        '{"resource_ids": ["i-1"]}',
        '{"resourceArns": ["arn:aws:ec2:us-east-1:111111111111:instance/i-1"]}',
    ],
)
async def test_coh_summaries_reject_id_filters_before_api_call(mock_context, filters):
    """The service rejects ID filters on summaries, so they fail locally with a hint."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client'),
        patch.object(
            coh_mod, 'list_recommendation_summaries', new_callable=AsyncMock
        ) as mock_summaries,
    ):
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendation_summaries',
            group_by='ActionType',
            filters=filters,
        )

    assert res['error_type'] == 'validation_error'
    assert res['operation'] == 'list_recommendation_summaries'
    assert len(res['data']['unsupported_filters']) == 1
    assert res['data']['unsupported_filters'][0] in coh_mod.SUMMARIES_UNSUPPORTED_FILTERS
    assert 'is not supported by list_recommendation_summaries' in res['message']
    supported = res['data']['supported_filters']
    assert 'resourceTypes' in supported and 'tags' in supported
    assert not set(supported) & coh_mod.SUMMARIES_UNSUPPORTED_FILTERS
    mock_summaries.assert_not_awaited()


@pytest.mark.asyncio
async def test_coh_id_filters_still_reach_list_recommendations(mock_context):
    """list_recommendations accepts the ID filters, so they pass through."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client'),
        patch.object(
            coh_mod,
            'list_recommendations',
            new_callable=AsyncMock,
            return_value={'status': 'success', 'data': {}},
        ) as mock_list,
    ):
        await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendations',
            filters='{"recommendationIds": ["r-1"]}',
        )

    mock_list.assert_awaited_once()
    assert {'recommendationIds': ['r-1']} in [
        *mock_list.call_args.args,
        *mock_list.call_args.kwargs.values(),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['list_recommendations', 'list_recommendation_summaries'])
async def test_coh_validation_exception_adds_valid_filter_values(mock_context, operation):
    """A ValidationException from the API carries the accepted filter values."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore
    api_error = {
        'status': 'error',
        'error_type': 'ValidationException',
        'message': 'Input validation failed. Please check the field list for more details.',
    }

    with (
        patch.object(coh_mod, 'create_aws_client'),
        patch.object(
            coh_mod, 'list_recommendations', new_callable=AsyncMock, return_value=dict(api_error)
        ) as mock_list,
        patch.object(
            coh_mod,
            'list_recommendation_summaries',
            new_callable=AsyncMock,
            return_value=dict(api_error),
        ) as mock_summaries,
    ):
        res = await real_fn(  # type: ignore
            mock_context,
            operation=operation,
            group_by='ResourceType',
            filters='{"resourceType": ["ec2instance", "NotAType"]}',
        )

    called = mock_list if operation == 'list_recommendations' else mock_summaries
    sent = called.await_args
    assert sent is not None
    sent_filters = sent.args[3] if operation == 'list_recommendations' else sent.kwargs['filters']
    assert sent_filters == {'resourceTypes': ['Ec2Instance', 'NotAType']}
    assert res['error_type'] == 'ValidationException'
    assert 'Ec2Instance' in res['valid_filter_values']['resourceTypes']
    assert 'DatabaseSavingsPlans' not in res['valid_filter_values']['resourceTypes']


@pytest.mark.asyncio
async def test_description_warns_that_summing_recommendation_savings_double_counts():
    """The description names the one de-duplicated total and the filters that change it."""
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    # Other tests reload the module with an identity decorator, which leaves no tool registered.
    importlib.reload(coh_mod)
    tool = await coh_mod.cost_optimization_hub_server.get_tool('cost-optimization')
    assert tool is not None
    description = ' '.join((tool.description or '').split())

    assert 'SAVINGS TOTALS:' in description
    assert 'estimated_total_deduped_savings' in description
    assert 'Never add up list_recommendations estimated_monthly_savings' in description
    for filter_name in ('actionTypes', 'resourceTypes', 'implementationEfforts'):
        assert filter_name in description.split('SAVINGS TOTALS:')[1].split('CRITICAL')[0]
    assert 'include_all_recommendations=true' in description
    totals = description.split('SAVINGS TOTALS:')[1].split('CRITICAL')[0]
    assert 'DatabaseSavingsPlans' not in totals


@pytest.mark.parametrize(
    'filters,expected',
    [
        # Tag item field names fold; tag keys and values are kept as given.
        (
            {'tags': [{'Key': 'Environment', 'VALUE': 'Prod'}]},
            {'tags': [{'key': 'Environment', 'value': 'Prod'}]},
        ),
        # A single bare tag object is wrapped in a list.
        (
            {'Tag': {'key': 'Environment', 'value': 'test'}},
            {'tags': [{'key': 'Environment', 'value': 'test'}]},
        ),
        # Non-object items and unknown fields pass through.
        (
            {'tags': ['Environment', {'name': 'x', 1: 'y'}]},
            {'tags': ['Environment', {'name': 'x', 1: 'y'}]},
        ),
    ],
)
def test_normalize_tag_filters(filters, expected):
    """Tag filter items get the API's field names; their keys and values are untouched."""
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    normalized, error = coh_mod._normalize_filters('list_recommendations', filters)

    assert error is None
    assert normalized == expected


def test_filter_item_fields_unavailable():
    """If the botocore model cannot be loaded, tag items are sent unchanged."""
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    coh_mod._filter_members.cache_clear()
    try:
        with patch.object(coh_mod.botocore.session, 'get_session', side_effect=Exception('boom')):
            assert coh_mod._filter_item_fields() == {}
            normalized, _ = coh_mod._normalize_filters(
                'list_recommendations', {'tags': [{'Key': 'Environment', 'Value': 'test'}]}
            )
            assert normalized == {'tags': [{'Key': 'Environment', 'Value': 'test'}]}
    finally:
        coh_mod._filter_members.cache_clear()
    assert coh_mod._filter_item_fields() == {'tags': ['key', 'value']}


@pytest.mark.asyncio
async def test_description_scopes_global_region_to_compute_and_sagemaker_savings_plans():
    """Only Compute and SageMaker Savings Plans are reported with the region "Global".

    EC2 Instance Savings Plans and Reserved Instances carry a region code, so a region code
    does not drop them on its own. The default deduplicated list keeps one of Compute
    Savings Plans, EC2 Instance Savings Plans and EC2 Reserved Instances by type, whatever
    the region filter, so a region code can still return none of the three.
    """
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    # Other tests reload the module with an identity decorator, which leaves no tool registered.
    importlib.reload(coh_mod)
    tool = await coh_mod.cost_optimization_hub_server.get_tool('cost-optimization')
    assert tool is not None
    description = ' '.join((tool.description or '').split())

    assert 'drops every Savings Plans recommendation' not in description
    assert 'list_recommendations reports them with the region "Global"' not in description
    global_types = (
        'list_recommendations and get_recommendation report Compute and SageMaker Savings Plans '
        'with the region "Global", so "us-east-1" drops them and regions=["Global"] returns them.'
    )
    regional_types = (
        'EC2 Instance Savings Plans and every Reserved Instances type have a region code, so '
        '"us-east-1" returns them and "Global" drops them.'
    )
    assert f'{global_types} {regional_types}' in description
    assert (
        'hides the other two in every region. Without a rollbackPossible filter, the region filter '
        'does not change which is kept, so "us-east-1" can return none of them.'
    ) in description
    assert (
        'set include_all_recommendations=true or pass resourceTypes with only one of the three'
    ) in description
    assert 'A rollbackPossible filter can also change which is kept.' in description
    assert 'it can hide all three or show more than one' not in description
    assert 'the region filter does not change which is kept. So' not in description
    assert 'a misspelled or unknown region returns no results rather than an error' in (
        description
    )


@pytest.mark.asyncio
async def test_description_documents_region_and_database_savings_plans_behavior():
    """The description covers regions in list vs summaries, and Database Savings Plans.

    It no longer lists DatabaseSavingsPlans as a resourceTypes value (the service rejects it
    for accounts without access) and points to sp-recommendation instead.
    """
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    # Other tests reload the module with an identity decorator, which leaves no tool registered.
    importlib.reload(coh_mod)
    tool = await coh_mod.cost_optimization_hub_server.get_tool('cost-optimization')
    assert tool is not None
    description = ' '.join((tool.description or '').split())

    assert 'regions=["Global"] returns them' in description
    assert '"Global" returns $0' in description
    assert 'DatabaseSavingsPlans: list_recommendations returns these recommendations' not in (
        description
    )
    assert (
        'list_recommendation_summaries accepts the filter but returns nothing' not in description
    )
    assert 'DatabaseSavingsPlans' not in description
    assert 'Database Savings Plans recommendations it hides' not in description
    assert (
        "'WorkSpaces', 'SageMakerEndpoint'] For Database Savings Plans purchase recommendations, "
        'use sp-recommendation with savings_plans_type DATABASE_SP.'
    ) in description
    assert 'One rejected value fails the whole request.' in description
    assert (
        'For a value that matches no documented type (case and underscores aside, see below), '
        "the error's 'fields' lists every type in the service's model, including types the "
        'account cannot use'
    ) in description
    assert 'choose from valid_filter_values (the documented types)' in description


@pytest.mark.parametrize(
    'group_by,expected',
    [
        ('ResourceType', 'ResourceType'),
        ('TagKey:Environment', 'TagKey:Environment'),
        # The prefix folds; the tag key keeps its case.
        ('tagkey:Environment', 'TagKey:Environment'),
        ('TAGKEY:cost center', 'TagKey:cost center'),
        # Fixed dimensions fold case onto the API's spelling.
        ('resourcetype', 'ResourceType'),
        ('ACCOUNTID', 'AccountId'),
        ('implementationeffort', 'ImplementationEffort'),
    ],
)
def test_resolve_summaries_group_by(group_by, expected):
    """Fixed dimensions and TagKey:<tag key> are accepted."""
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    assert coh_mod._resolve_summaries_group_by(group_by) == (expected, None)


@pytest.mark.parametrize(
    'group_by,message',
    [
        ('TagKey:', 'needs a tag key'),
        ('TagKey:  ', 'needs a tag key'),
        ('Tag:Environment', 'Invalid group_by value'),
        ('Service', 'Invalid group_by value'),
        (5, 'Invalid group_by value'),
        # Underscores are not ignored: the legacy upper-snake spelling is not a valid dimension.
        ('RESOURCE_TYPE', 'Invalid group_by value'),
        ('resource_type', 'Invalid group_by value'),
    ],
)
def test_resolve_summaries_group_by_rejects(group_by, message):
    """A TagKey without a key, or an unknown dimension, is rejected locally."""
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    resolved, error = coh_mod._resolve_summaries_group_by(group_by)

    assert resolved is None
    assert error is not None
    assert error['error_type'] == 'validation_error'
    assert error['operation'] == 'list_recommendation_summaries'
    assert message in error['message']
    assert 'TagKey:<tag key>' in error['data']['valid_group_by_values']


@pytest.mark.asyncio
async def test_coh_summaries_group_by_folds_case(mock_context):
    """A lower-case group_by reaches the summaries API in the API's spelling."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client'),
        patch.object(
            coh_mod,
            'list_recommendation_summaries',
            new_callable=AsyncMock,
            return_value={'status': 'success', 'data': {}},
        ) as mock_summaries,
    ):
        res = await real_fn(  # type: ignore
            mock_context, operation='list_recommendation_summaries', group_by='resourcetype'
        )

    assert res['status'] == 'success'
    sent = mock_summaries.await_args
    assert sent is not None
    assert sent.kwargs['group_by'] == 'ResourceType'
    assert res['data']['operation_parameters']['group_by'] == 'ResourceType'


@pytest.mark.asyncio
async def test_coh_missing_group_by_lists_tag_key(mock_context):
    """The missing-group_by error lists the same valid values as the invalid-group_by error."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with patch.object(coh_mod, 'create_aws_client'):
        missing = await real_fn(mock_context, operation='list_recommendation_summaries')  # type: ignore
        invalid = await real_fn(  # type: ignore
            mock_context, operation='list_recommendation_summaries', group_by='Nope'
        )

    assert missing['data']['valid_group_by_values'] == invalid['data']['valid_group_by_values']
    assert 'TagKey:<tag key>' in missing['data']['valid_group_by_values']


@pytest.mark.asyncio
async def test_coh_list_recommendations_string_boolean_filter(mock_context):
    """A 'true' string boolean filter reaches the API as a boolean."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client'),
        patch.object(
            coh_mod,
            'list_recommendations',
            new_callable=AsyncMock,
            return_value={'status': 'success', 'data': {}},
        ) as mock_list,
    ):
        await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendations',
            filters='{"restartNeeded": "true", "rollbackPossible": "false"}',
        )

    sent = mock_list.await_args
    assert sent is not None
    assert sent.args[3] == {'restartNeeded': True, 'rollbackPossible': False}


@pytest.mark.asyncio
async def test_tool_description_documents_filters_and_metrics():
    """The description documents the ID filters, the DATABASE_SP pointer and savings_percentage."""
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    # Earlier tests reload the module with an identity decorator; reload it as served.
    importlib.reload(coh_mod)
    tool = await coh_mod.cost_optimization_hub_server.get_tool('cost-optimization')
    assert tool is not None
    description = tool.description or ''
    for text in (
        'resourceIds',
        'resourceArns',
        'recommendationIds',
        'savings_plans_type DATABASE_SP',
        'savings_percentage',
        'savings_percentage_unavailable_reason',
        'AfterDiscounts',
    ):
        assert text in description, text
    flat = ' '.join(description.split())
    assert "last 30 days' net amortized cost, excluding credits and refunds" in flat
    assert 'restartNeeded: boolean' not in description


@pytest.mark.asyncio
async def test_coh_summaries_group_by_tag_key(mock_context):
    """TagKey group_by and a tag filter reach the summaries API in the API's spelling."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client'),
        patch.object(
            coh_mod,
            'list_recommendation_summaries',
            new_callable=AsyncMock,
            return_value={'status': 'success', 'data': {}},
        ) as mock_summaries,
    ):
        res = await real_fn(  # type: ignore
            mock_context,
            operation='list_recommendation_summaries',
            group_by='tagkey:Environment',
            filters='{"tags": {"Key": "Environment", "Value": "test"}}',
        )

    assert res['status'] == 'success'
    sent = mock_summaries.await_args
    assert sent is not None
    assert sent.kwargs['group_by'] == 'TagKey:Environment'
    assert sent.kwargs['filters'] == {'tags': [{'key': 'Environment', 'value': 'test'}]}
    assert res['data']['operation_parameters']['group_by'] == 'TagKey:Environment'


@pytest.mark.asyncio
async def test_coh_summaries_group_by_tag_key_without_key(mock_context):
    """TagKey: with no key is rejected without calling the API."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client'),
        patch.object(
            coh_mod, 'list_recommendation_summaries', new_callable=AsyncMock
        ) as mock_summaries,
    ):
        res = await real_fn(  # type: ignore
            mock_context, operation='list_recommendation_summaries', group_by='TagKey:'
        )

    assert res['error_type'] == 'validation_error'
    mock_summaries.assert_not_awaited()


async def _coh_served_description() -> str:
    """Return the cost-optimization description as served (reloaded with the real decorator).

    Other tests reload the module with an identity decorator, which leaves a server
    with no tools, so reload it here with the real one.
    """
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    coh_mod = importlib.reload(coh_mod)
    tool = await coh_mod.cost_optimization_hub_server.get_tool('cost-optimization')
    assert tool is not None
    return ' '.join((tool.description or '').split())


@pytest.mark.asyncio
async def test_description_does_not_route_trends_to_monthly_efficiency():
    """A Monthly efficiency point is one day's snapshot, so trend questions go to Daily."""
    flat = await _coh_served_description()
    assert 'month-over-month change' not in flat
    assert 'its trend over time' not in flat
    assert 'not a monthly average or total' in flat
    assert 'last day of the month that has data' in flat
    assert "For a trend or a change over time, use 'Daily'" in flat


@pytest.mark.asyncio
async def test_description_says_what_an_efficiency_point_covers():
    """Each point is a snapshot over trailing-30-day spend; ask Monthly only for completed months."""
    flat = await _coh_served_description()
    assert 'one-day snapshot, not a period total' in flat
    assert 'the trailing 30 days of spend' in flat
    assert 'Ask only for completed months' in flat
    assert 'a current-month point would be partial' in flat
    assert 'Only completed months are returned' not in flat


@pytest.mark.parametrize('filter_name', ['resourceTypes', 'actionTypes', 'implementationEfforts'])
def test_tool_description_filter_values_match_api_enum(filter_name):
    """Each enum filter listed in the tool description matches the API's accepted values."""
    import inspect
    import re
    from awslabs.billing_cost_management_mcp_server.tools import (
        cost_optimization_hub_tools as coh_mod,
    )

    line = next(
        line
        for line in inspect.getsource(coh_mod).splitlines()
        if line.startswith(f'- {filter_name}:')
    )

    api_values = coh_mod._filter_model()[filter_name]

    assert api_values is not None
    assert set(re.findall(r"'([A-Za-z0-9]+)'", line)) == set(api_values)


@pytest.mark.asyncio
async def test_description_states_the_summaries_group_limit():
    """Summaries stop at 1,000 groups with no token, so the description says what to do."""
    flat = await _coh_served_description()
    assert 'returns at most 1,000 groups, those with the highest estimated savings' in flat
    assert 'A result of 1,000 groups is marked complete_dataset: false' in flat
    assert 'group by a dimension with fewer values (such as Region)' in flat
    assert 'its last page is not marked' in flat
    assert '1,000 groups across all pages means the same' in flat
    assert 'use list_recommendations with the same filters' not in flat
    assert 'until fewer than 1,000 groups come back' not in flat


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['list_recommendations', 'list_recommendation_summaries'])
@pytest.mark.parametrize(
    'filters, hint',
    [
        (json.dumps(json.dumps({'resourceTypes': ['Ec2Instance']})), 'encoded twice'),
        ('["Ec2Instance"]', 'must be a JSON object'),
        ('5', 'must be a JSON object'),
        ('[]', 'must be a JSON object'),
        ('false', 'must be a JSON object'),
        ('"Ec2Instance"', 'must be a JSON object'),
    ],
    ids=['double-encoded', 'array', 'number', 'empty-array', 'false', 'quoted-string'],
)
async def test_coh_filters_that_are_not_an_object_are_rejected_clearly(
    mock_context, operation, filters, hint
):
    """Filters that decode to a non-object get a clear error, not the dict() failure."""
    coh_mod = _reload_coh_with_identity_decorator()
    real_fn = coh_mod.cost_optimization_hub  # type: ignore

    with (
        patch.object(coh_mod, 'create_aws_client'),
        patch.object(coh_mod, 'list_recommendations', new_callable=AsyncMock) as mock_list,
        patch.object(
            coh_mod, 'list_recommendation_summaries', new_callable=AsyncMock
        ) as mock_summaries,
    ):
        res = await real_fn(  # type: ignore
            mock_context, operation=operation, filters=filters, group_by='ResourceType'
        )

    assert res['status'] == 'error'
    assert res['error_type'] == 'validation_error'
    assert hint in res['message']
    assert 'dictionary update sequence' not in res['message']
    assert ('encoded twice' in res['message']) == (hint == 'encoded twice')
    mock_list.assert_not_awaited()
    mock_summaries.assert_not_awaited()

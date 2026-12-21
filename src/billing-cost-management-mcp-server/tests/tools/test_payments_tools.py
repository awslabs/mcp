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

"""Unit tests for the payments_tools module."""

import pytest
from awslabs.billing_cost_management_mcp_server.tools import payments_tools
from awslabs.billing_cost_management_mcp_server.tools.payments_tools import (
    OPERATIONS,
    _payments,
    payments,
    payments_server,
)
from unittest.mock import AsyncMock, MagicMock, patch


SUCCESS = {'status': 'success', 'data': {}}
HANDLERS = {
    'get_account_balance': '_get_account_balance',
    'list_financial_records': '_list_financial_records',
    'get_financial_record': '_get_financial_record',
    'batch_get_financial_records': '_batch_get_financial_records',
    'list_payment_instruments': '_list_payment_instruments',
    'get_payment_instrument': '_get_payment_instrument',
}


@pytest.fixture
def ctx():
    """Create a mock MCP context with async logging methods."""
    context = MagicMock()
    context.info = AsyncMock()
    return context


def test_every_operation_has_a_handler():
    """The routing table and the advertised operations agree."""
    assert set(HANDLERS) == set(OPERATIONS)


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', sorted(HANDLERS))
async def test_operation_routes_to_its_handler_only(ctx, operation):
    """Each operation calls its own handler and no other."""
    mocks = {name: AsyncMock(return_value=SUCCESS) for name in HANDLERS.values()}
    with patch.multiple(payments_tools, **mocks):
        result = await _payments(ctx, operation)
    assert result == SUCCESS
    for name, mock in mocks.items():
        assert mock.await_count == (1 if name == HANDLERS[operation] else 0)


@pytest.mark.asyncio
async def test_list_financial_records_passes_parameters(ctx):
    """Filters reach the list handler unchanged."""
    handler = AsyncMock(return_value=SUCCESS)
    with patch.object(payments_tools, '_list_financial_records', handler):
        await _payments(
            ctx,
            'list_financial_records',
            record_types=['INVOICE'],
            settlement_statuses=['OPEN'],
            issued_after='2026-01-01',
            include_details=True,
            max_items=5,
        )
    assert handler.await_args is not None
    kwargs = handler.await_args.kwargs
    assert kwargs['record_types'] == ['INVOICE']
    assert kwargs['settlement_statuses'] == ['OPEN']
    assert kwargs['issued_after'] == '2026-01-01'
    assert kwargs['include_details'] is True
    assert kwargs['max_items'] == 5


@pytest.mark.asyncio
async def test_unknown_operation(ctx):
    """An unknown operation lists the supported ones."""
    result = await _payments(ctx, 'make_payment')
    assert result['status'] == 'error'
    assert result['error_type'] == 'validation_error'
    for operation in OPERATIONS:
        assert operation in result['message']


@pytest.mark.asyncio
async def test_tool_is_registered_read_only():
    """The tool is served and its description says it cannot pay."""
    tool = await payments_server.get_tool('payments')
    assert tool is not None
    assert 'Nothing here makes or changes a payment' in (tool.description or '')


@pytest.mark.asyncio
async def test_wrapper_delegates(ctx):
    """The FastMCP wrapper forwards to the router."""
    fn = getattr(payments, 'fn', payments)
    with patch.object(payments_tools, '_payments', AsyncMock(return_value=SUCCESS)) as router:
        result = await fn(ctx, 'get_account_balance', balance_type='INVOICES_DUE')
    assert result == SUCCESS
    assert router.await_args is not None
    assert router.await_args.kwargs['balance_type'] == 'INVOICES_DUE'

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

"""Unit tests for the invoice_units_operations and invoice_units_tools modules."""

import inspect
import pytest
import re
from awslabs.billing_cost_management_mcp_server.tools.invoice_units_operations import (
    batch_get_invoice_profile,
    get_invoice_unit,
    list_invoice_units,
)
from botocore.exceptions import ClientError
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch


CREATE_CLIENT_PATH = (
    'awslabs.billing_cost_management_mcp_server.tools.invoice_units_operations.create_aws_client'
)


@pytest.fixture
def mock_context():
    """Create a mock MCP context with async logging methods."""
    context = MagicMock()
    context.info = AsyncMock()
    context.warning = AsyncMock()
    context.error = AsyncMock()
    context.debug = AsyncMock()
    return context


@pytest.fixture
def sample_unit():
    """Return a sample InvoiceUnit as the AWS API would return it."""
    return {
        'InvoiceUnitArn': 'arn:aws:invoicing::123456789012:invoice-unit/abc123',
        'InvoiceReceiver': '123456789012',
        'Name': 'Engineering',
        'Description': 'Engineering business unit',
        'TaxInheritanceDisabled': False,
        'Rule': {'LinkedAccounts': ['123456789012', '210987654321']},
        'LastModified': datetime(2026, 5, 1, tzinfo=timezone.utc),
    }


class TestListInvoiceUnits:
    """list_invoice_units filter construction, pagination, and normalization."""

    @pytest.mark.asyncio
    async def test_no_filters_success(self, mock_context, sample_unit):
        """A bare list call succeeds and sends no Filters."""
        mock_client = MagicMock()
        mock_client.list_invoice_units.return_value = {'InvoiceUnits': [sample_unit]}

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await list_invoice_units(mock_context)

        assert result['status'] == 'success'
        assert 'Filters' not in mock_client.list_invoice_units.call_args.kwargs

    @pytest.mark.asyncio
    async def test_filters_are_flattened(self, mock_context, sample_unit):
        """Flattened filter params build the nested Filters structure."""
        mock_client = MagicMock()
        mock_client.list_invoice_units.return_value = {'InvoiceUnits': [sample_unit]}

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await list_invoice_units(
                mock_context,
                names=['Engineering'],
                invoice_receivers=['123456789012'],
                accounts=['210987654321'],
                bill_source_accounts=['111122223333'],
            )

        assert result['status'] == 'success'
        filters = mock_client.list_invoice_units.call_args.kwargs['Filters']
        assert filters['Names'] == ['Engineering']
        assert filters['InvoiceReceivers'] == ['123456789012']
        assert filters['Accounts'] == ['210987654321']
        assert filters['BillSourceAccounts'] == ['111122223333']

    @pytest.mark.asyncio
    async def test_as_of_uses_epoch_seconds(self, mock_context, sample_unit):
        """as_of is converted to epoch seconds for the AsOf request field."""
        mock_client = MagicMock()
        mock_client.list_invoice_units.return_value = {'InvoiceUnits': [sample_unit]}

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await list_invoice_units(mock_context, as_of='2026-05-01')

        assert result['status'] == 'success'
        assert mock_client.list_invoice_units.call_args.kwargs['AsOf'] == int(
            datetime(2026, 5, 1, tzinfo=timezone.utc).timestamp()
        )

    @pytest.mark.asyncio
    async def test_invalid_as_of_returns_error(self, mock_context):
        """A malformed as_of returns a format error without calling the API."""
        result = await list_invoice_units(mock_context, as_of='not-a-date')

        assert result['status'] == 'error'
        assert 'YYYY-MM-DD' in result['data']['message']

    @pytest.mark.asyncio
    async def test_last_modified_normalized_to_iso(self, mock_context, sample_unit):
        """The LastModified datetime is normalized to an ISO 8601 string."""
        mock_client = MagicMock()
        mock_client.list_invoice_units.return_value = {'InvoiceUnits': [sample_unit]}

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await list_invoice_units(mock_context)

        unit = result['data']['invoice_units'][0]
        assert unit['LastModified'] == '2026-05-01T00:00:00'

    @pytest.mark.asyncio
    async def test_no_max_items_fetches_every_page(self, mock_context, sample_unit):
        """Without max_items every page is fetched at the largest page size."""
        mock_client = MagicMock()
        mock_client.list_invoice_units.side_effect = [
            {'InvoiceUnits': [sample_unit], 'NextToken': 'page-2'},
            {'InvoiceUnits': [sample_unit], 'NextToken': 'page-3'},
            {'InvoiceUnits': [sample_unit]},
        ]

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await list_invoice_units(mock_context)

        assert result['status'] == 'success'
        calls = mock_client.list_invoice_units.call_args_list
        assert len(calls) == 3
        assert all(call.kwargs['MaxResults'] == 500 for call in calls)
        assert [call.kwargs.get('NextToken') for call in calls] == [None, 'page-2', 'page-3']
        assert len(result['data']['invoice_units']) == 3
        assert result['data']['pagination'] == {
            'complete_dataset': True,
            'has_more': False,
            'next_token': None,
            'items_returned': 3,
        }
        assert 'warning' not in result['data']

    @pytest.mark.asyncio
    async def test_max_items_stops_before_exceeding(self, mock_context, sample_unit):
        """max_items sizes the page and stops once reached, returning the service token."""
        mock_client = MagicMock()
        mock_client.list_invoice_units.return_value = {
            'InvoiceUnits': [sample_unit, sample_unit],
            'NextToken': 'always-more',
        }

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await list_invoice_units(mock_context, max_items=2)

        assert mock_client.list_invoice_units.call_count == 1
        assert mock_client.list_invoice_units.call_args.kwargs['MaxResults'] == 2
        data = result['data']
        assert list(data)[:2] == ['complete_dataset', 'warning']
        assert data['complete_dataset'] is False
        assert data['pagination'] == {
            'complete_dataset': False,
            'has_more': True,
            'next_token': 'always-more',
            'items_returned': 2,
        }

    @pytest.mark.asyncio
    async def test_continuation_sends_token_and_identical_params(self, mock_context, sample_unit):
        """A continuation sends the caller's token and otherwise the same request."""
        first = MagicMock()
        first.list_invoice_units.return_value = {
            'InvoiceUnits': [sample_unit],
            'NextToken': 'page-2',
        }
        resumed = MagicMock()
        resumed.list_invoice_units.return_value = {'InvoiceUnits': [sample_unit]}

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = first
            await list_invoice_units(mock_context, max_items=1, invoice_receivers=['123456789012'])
            mock_create.return_value = resumed
            result = await list_invoice_units(
                mock_context, max_items=1, invoice_receivers=['123456789012'], next_token='page-2'
            )

        first_call = first.list_invoice_units.call_args.kwargs
        resumed_call = resumed.list_invoice_units.call_args.kwargs
        assert resumed_call['NextToken'] == 'page-2'
        assert 'NextToken' not in first_call
        assert {k: v for k, v in resumed_call.items() if k != 'NextToken'} == first_call
        assert result['data']['pagination']['complete_dataset'] is True

    @pytest.mark.asyncio
    async def test_rejected_token_is_invalid_next_token(self, mock_context):
        """A token the service rejects maps to invalid_next_token."""
        mock_client = MagicMock()
        mock_client.list_invoice_units.side_effect = ClientError(
            {'Error': {'Code': 'InvalidNextTokenException', 'Message': 'bad'}}, 'ListInvoiceUnits'
        )

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await list_invoice_units(mock_context, next_token='stale')

        assert result['status'] == 'error'
        assert result['error_type'] == 'invalid_next_token'

    @pytest.mark.asyncio
    async def test_empty_results(self, mock_context):
        """An empty result set returns success with zero items_returned."""
        mock_client = MagicMock()
        mock_client.list_invoice_units.return_value = {'InvoiceUnits': []}

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await list_invoice_units(mock_context)

        assert result['status'] == 'success'
        assert result['data']['invoice_units'] == []
        assert result['data']['pagination']['items_returned'] == 0
        assert result['data']['pagination']['complete_dataset'] is True

    @pytest.mark.asyncio
    async def test_api_client_error(self, mock_context):
        """A ClientError from the API returns an error status."""
        mock_client = MagicMock()
        mock_client.list_invoice_units.side_effect = ClientError(
            {'Error': {'Code': 'AccessDeniedException', 'Message': 'Not authorized'}},
            'ListInvoiceUnits',
        )

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await list_invoice_units(mock_context)

        assert result['status'] == 'error'


class TestGetInvoiceUnit:
    """get_invoice_unit validation and normalization."""

    @pytest.mark.asyncio
    async def test_missing_arn_returns_error(self, mock_context):
        """An empty invoice_unit_arn returns an error without calling the API."""
        result = await get_invoice_unit(mock_context, invoice_unit_arn='')

        assert result['status'] == 'error'
        assert 'invoice_unit_arn is required' in result['data']['message']

    @pytest.mark.asyncio
    async def test_success_strips_metadata_and_normalizes(self, mock_context, sample_unit):
        """A successful call strips ResponseMetadata and normalizes timestamps."""
        mock_client = MagicMock()
        response = dict(sample_unit)
        response['ResponseMetadata'] = {'RequestId': 'abc'}
        mock_client.get_invoice_unit.return_value = response

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await get_invoice_unit(
                mock_context, invoice_unit_arn=sample_unit['InvoiceUnitArn']
            )

        assert result['status'] == 'success'
        unit = result['data']['invoice_unit']
        assert 'ResponseMetadata' not in unit
        assert unit['LastModified'] == '2026-05-01T00:00:00'

    @pytest.mark.asyncio
    async def test_as_of_forwarded(self, mock_context, sample_unit):
        """as_of is converted to epoch seconds and forwarded."""
        mock_client = MagicMock()
        mock_client.get_invoice_unit.return_value = dict(sample_unit)

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await get_invoice_unit(
                mock_context, invoice_unit_arn=sample_unit['InvoiceUnitArn'], as_of='2026-05-01'
            )

        assert result['status'] == 'success'
        assert mock_client.get_invoice_unit.call_args.kwargs['AsOf'] == int(
            datetime(2026, 5, 1, tzinfo=timezone.utc).timestamp()
        )

    @pytest.mark.asyncio
    async def test_invalid_as_of_returns_error(self, mock_context, sample_unit):
        """A malformed as_of returns a format error."""
        result = await get_invoice_unit(
            mock_context, invoice_unit_arn=sample_unit['InvoiceUnitArn'], as_of='bad'
        )

        assert result['status'] == 'error'
        assert 'YYYY-MM-DD' in result['data']['message']

    @pytest.mark.asyncio
    async def test_api_client_error(self, mock_context):
        """A ClientError from the API returns an error status."""
        mock_client = MagicMock()
        mock_client.get_invoice_unit.side_effect = ClientError(
            {'Error': {'Code': 'ResourceNotFoundException', 'Message': 'Not found'}},
            'GetInvoiceUnit',
        )

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await get_invoice_unit(mock_context, invoice_unit_arn='arn:bad')

        assert result['status'] == 'error'


class TestBatchGetInvoiceProfile:
    """batch_get_invoice_profile validation and passthrough."""

    @pytest.mark.asyncio
    async def test_empty_account_ids_returns_error(self, mock_context):
        """An empty account_ids list returns an error without calling the API."""
        result = await batch_get_invoice_profile(mock_context, account_ids=[])

        assert result['status'] == 'error'
        assert 'non-empty' in result['data']['message']

    @pytest.mark.asyncio
    async def test_success_returns_profiles(self, mock_context):
        """A successful call returns the normalized profiles list."""
        mock_client = MagicMock()
        mock_client.batch_get_invoice_profile.return_value = {
            'Profiles': [
                {
                    'AccountId': '123456789012',
                    'ReceiverName': 'Example Corp',
                    'ReceiverEmail': 'ap@example.com',
                    'Issuer': 'Amazon Web Services, Inc.',
                    'TaxRegistrationNumber': 'US123',
                }
            ],
            'ResponseMetadata': {'RequestId': 'abc'},
        }

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await batch_get_invoice_profile(mock_context, account_ids=['123456789012'])

        assert result['status'] == 'success'
        assert result['data']['profiles'][0]['AccountId'] == '123456789012'
        assert mock_client.batch_get_invoice_profile.call_args.kwargs['AccountIds'] == [
            '123456789012'
        ]

    @pytest.mark.asyncio
    async def test_api_client_error(self, mock_context):
        """A ClientError from the API returns an error status."""
        mock_client = MagicMock()
        mock_client.batch_get_invoice_profile.side_effect = ClientError(
            {'Error': {'Code': 'ValidationException', 'Message': 'Bad account'}},
            'BatchGetInvoiceProfile',
        )

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await batch_get_invoice_profile(mock_context, account_ids=['x'])

        assert result['status'] == 'error'


class TestInvoiceUnitsServer:
    """FastMCP sub-server registration."""

    def test_server_name(self):
        """The invoice-units sub-server is created with the expected name."""
        from awslabs.billing_cost_management_mcp_server.tools.invoice_units_tools import (
            invoice_units_server,
        )

        assert invoice_units_server.name == 'invoice-units-tools'


class TestInvoiceUnitsRouting:
    """Operation routing for the top-level ``invoice-units`` tool."""

    @pytest.mark.asyncio
    async def test_routes_list_invoice_units(self, mock_context, sample_unit):
        """operation=list_invoice_units dispatches to the handler."""
        from awslabs.billing_cost_management_mcp_server.tools.invoice_units_tools import (
            _invoice_units,
        )

        mock_client = MagicMock()
        mock_client.list_invoice_units.return_value = {'InvoiceUnits': [sample_unit]}

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await _invoice_units(mock_context, 'list_invoice_units')

        assert result['status'] == 'success'
        assert result['data']['invoice_units'][0]['Name'] == 'Engineering'

    @pytest.mark.asyncio
    async def test_routes_get_invoice_unit(self, mock_context, sample_unit):
        """operation=get_invoice_unit dispatches to the handler."""
        from awslabs.billing_cost_management_mcp_server.tools.invoice_units_tools import (
            _invoice_units,
        )

        mock_client = MagicMock()
        mock_client.get_invoice_unit.return_value = dict(sample_unit)

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await _invoice_units(
                mock_context,
                'get_invoice_unit',
                invoice_unit_arn=sample_unit['InvoiceUnitArn'],
            )

        assert result['status'] == 'success'
        assert result['data']['invoice_unit']['Name'] == 'Engineering'

    @pytest.mark.asyncio
    async def test_routes_batch_get_invoice_profile(self, mock_context):
        """operation=batch_get_invoice_profile dispatches to the handler."""
        from awslabs.billing_cost_management_mcp_server.tools.invoice_units_tools import (
            _invoice_units,
        )

        mock_client = MagicMock()
        mock_client.batch_get_invoice_profile.return_value = {
            'Profiles': [{'AccountId': '123456789012', 'ReceiverName': 'Example Corp'}]
        }

        with patch(CREATE_CLIENT_PATH) as mock_create:
            mock_create.return_value = mock_client
            result = await _invoice_units(
                mock_context, 'batch_get_invoice_profile', account_ids=['123456789012']
            )

        assert result['status'] == 'success'
        assert result['data']['profiles'][0]['AccountId'] == '123456789012'

    @pytest.mark.asyncio
    async def test_get_invoice_unit_missing_arn_routes_error(self, mock_context):
        """Routing get_invoice_unit without an ARN returns a standardized error."""
        from awslabs.billing_cost_management_mcp_server.tools.invoice_units_tools import (
            _invoice_units,
        )

        result = await _invoice_units(mock_context, 'get_invoice_unit')

        assert result['status'] == 'error'
        assert 'invoice_unit_arn is required' in result['data']['message']

    @pytest.mark.asyncio
    async def test_batch_get_invoice_profile_missing_ids_routes_error(self, mock_context):
        """Routing batch_get_invoice_profile without account_ids returns an error."""
        from awslabs.billing_cost_management_mcp_server.tools.invoice_units_tools import (
            _invoice_units,
        )

        result = await _invoice_units(mock_context, 'batch_get_invoice_profile')

        assert result['status'] == 'error'
        assert 'account_ids is required' in result['data']['message']

    @pytest.mark.asyncio
    async def test_unknown_operation_returns_error(self, mock_context):
        """An unsupported operation returns a standardized error."""
        from awslabs.billing_cost_management_mcp_server.tools.invoice_units_tools import (
            _invoice_units,
        )

        result = await _invoice_units(mock_context, 'not_a_real_operation')

        assert result['status'] == 'error'
        assert 'not_a_real_operation' in result['data']['message']


async def _published_description():
    """The `invoice_units` tool description as an MCP client receives it."""
    import fastmcp
    from awslabs.billing_cost_management_mcp_server.tools.invoice_units_tools import (
        invoice_units_server,
    )

    async with fastmcp.Client(invoice_units_server) as client:
        published = {t.name: t for t in await client.list_tools()}
        assert 'invoice-units' in published, (
            f'the invoice-units tool is no longer published; found {sorted(published)}'
        )
        return published['invoice-units'].description or ''


def _normalized(text):
    """Lower-case, collapse whitespace, and spell bill source one way."""
    return re.sub(r'bill[-_ ]source', 'bill-source', ' '.join(text.split()).lower())


def _accounts_docstring_sources():
    """Every function docstring in the router and operation modules."""
    import ast
    from awslabs.billing_cost_management_mcp_server.tools import (
        invoice_units_operations,
        invoice_units_tools,
    )

    docstrings = []
    for module in (invoice_units_tools, invoice_units_operations):
        for node in ast.walk(ast.parse(inspect.getsource(module))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                docstrings.append(ast.get_docstring(node) or '')
    return docstrings


def _docstrings_of(module_name, *function_names):
    """Normalized docstrings of the named functions in one tools module."""
    import ast
    import importlib

    module = importlib.import_module(
        f'awslabs.billing_cost_management_mcp_server.tools.{module_name}'
    )
    found = {
        node.name: ast.get_docstring(node) or ''
        for node in ast.walk(ast.parse(inspect.getsource(module)))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    return [_normalized(found[name]) for name in function_names]


class TestAccountsFilterScopeMatchesTheService:
    """The `accounts` filter is documented with the three roles it matches.

    The service matches an `Accounts` value against a unit's receiver, its
    linked accounts and its bill-source accounts (`Rule.BillSourceAccounts`).
    Earlier text named only the receiver and linked accounts and gave that
    as the reason an empty result is not conclusive. The caution stays,
    because it holds either way: a result covers one `as_of`, and a
    separate `bill_source_accounts` call is a safe second check. Its reason
    no longer denies the bill-source match. `bill_source_accounts`
    stays documented as the filter for bill-source accounts alone.
    """

    @pytest.mark.asyncio
    async def test_the_description_names_all_three_roles(self):
        """A model needs every role the filter matches to read a hit or a miss."""
        description = await _published_description()

        assert (
            'the account is the receiver, a linked (member) account, or a bill-source account'
            in description
        )

    @pytest.mark.asyncio
    async def test_the_narrower_scope_is_gone(self):
        """The old wording and its workaround must not come back anywhere."""
        texts = [await _published_description(), *_accounts_docstring_sources()]

        for text in map(_normalized, texts):
            for old in (
                'the receiver or a linked (member) account',
                'the receiver or as a linked (member) account',
                'receiver or linked (member) account id',
                'not proof',
                'bill-source membership is filtered by',
                "an account can also be a unit's bill-source, which",
                'global search',
                'the accounts billed for them',
            ):
                assert old not in text, f'old wording is back: {old!r}'

    @pytest.mark.asyncio
    async def test_bill_source_accounts_is_the_bill_source_only_filter(self):
        """The narrower filter keeps a stated use, so the two do not read as duplicates."""
        description = await _published_description()

        assert 'To match bill-source accounts only, use `bill_source_accounts`' in description
        assert '- bill_source_accounts: match a bill-source account' in description

    @pytest.mark.asyncio
    async def test_no_denial_of_the_bill_source_match_is_added(self):
        """The service matches bill sources under `accounts`; no text may deny it.

        The positive tests pin the three roles. This one rejects a fixed list
        of denial phrases, in any case and with any spelling of bill source,
        in the description and in every function docstring of both modules.
        A new denial worded differently is not caught here.
        """
        texts = [await _published_description(), *_accounts_docstring_sources()]

        for text in map(_normalized, texts):
            for denial in (
                'does not match bill-source',
                "doesn't match bill-source",
                'bill-source accounts are not matched',
                'not against bill-source accounts',
                "receiver and the rule's linked accounts only",
            ):
                assert denial not in text, f'denies a match the service makes: {denial!r}'

    @pytest.mark.asyncio
    async def test_an_empty_result_is_not_treated_as_proof_of_no_unit(self):
        """A model must not answer "in no invoice unit" from one empty result.

        The caution is in the description, both router arg docs and the
        operation docstring. Each says to check `bill_source_accounts` in a
        separate call. The description and the operation docstring also say
        why: both filters in one call are ANDed and can drop a unit. Where the reason is given, it
        holds whether or not the service matches bill sources under
        `accounts`: one call covers one `as_of`. The text does not cite the
        API reference's narrower wording, which reads as a contradiction of
        the bill-source match stated in the same bullet.
        """
        caution = 'alone does not establish that the account belongs to no invoice unit'
        separate = 'also check bill-source_accounts in a separate call'
        description = _normalized(await _published_description())
        router, tool = _docstrings_of('invoice_units_tools', '_invoice_units', 'invoice_units')
        (operation,) = _docstrings_of('invoice_units_operations', 'list_invoice_units')

        for name, text in (
            ('description', description),
            ('_invoice_units', router),
            ('invoice_units', tool),
            ('list_invoice_units', operation),
        ):
            assert caution in text, f'{name}: the empty-result caution is gone'
            for clause in (
                'describes accounts as matching only',
                'matching only the receiver and',
            ):
                assert clause not in text.replace('`', ''), f'{name}: the narrower clause is back'
            assert separate in text.replace('`', ''), f'{name}: no separate bill-source call'
        for name, text in (('description', description), ('list_invoice_units', operation)):
            plain = text.replace('`', '')
            assert 'as of as_of' in plain, name
            assert 'filters on different keys are anded' in plain, name

    @pytest.mark.asyncio
    async def test_bill_source_accounts_are_described_as_billing_transfer(self):
        """The Rule field is defined as the AWS API reference defines it."""
        description = await _published_description()

        assert (
            'Rule.BillSourceAccounts are accounts that delegated their billing to the receiver'
            ' through billing transfer' in description
        )

    def test_the_parameter_docstrings_agree_with_the_description(self):
        """The router and operation docstrings are read by humans and must match."""
        from awslabs.billing_cost_management_mcp_server.tools import (
            invoice_units_operations,
            invoice_units_tools,
        )

        tools_source = ' '.join(inspect.getsource(invoice_units_tools).split())
        ops_source = ' '.join(inspect.getsource(invoice_units_operations).split())

        assert (
            tools_source.count(
                'accounts: Filter by receiver, linked (member), or bill-source account ID'
            )
            == 2
        )
        assert (
            'as the receiver, a linked (member) account, or a bill-source account.' in ops_source
        )

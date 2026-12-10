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

"""Unit tests for the payments_operations module."""

import pytest
from awslabs.billing_cost_management_mcp_server.tools import payments_operations as ops
from botocore.exceptions import ClientError
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch


CLIENT_PATH = (
    'awslabs.billing_cost_management_mcp_server.tools.payments_operations._create_payments_client'
)
ISSUED = datetime(2026, 11, 3, 8, 0, tzinfo=timezone.utc)


@pytest.fixture
def ctx():
    """Create a mock MCP context with async logging methods."""
    context = MagicMock()
    context.info = AsyncMock()
    context.warning = AsyncMock()
    context.error = AsyncMock()
    context.debug = AsyncMock()
    return context


def _summary(record_id='AWS-2026-1103-0001', status='OUTSTANDING'):
    """Return a FinancialRecordSummary as boto3 would."""
    return {
        'id': record_id,
        'type': 'INVOICE',
        'businessUnit': {
            'merchantOfRecord': 'AWS EMEA SARL',
            'lineOfBusiness': 'AWS_CLOUD_SERVICES',
        },
        'amount': {'value': '120.50', 'currency': 'EUR'},
        'balances': {
            'outstanding': {'value': '120.50', 'currency': 'EUR'},
            'processing': {'value': '0', 'currency': 'EUR'},
            'settled': {'value': '0', 'currency': 'EUR'},
            'canceled': {'value': '0', 'currency': 'EUR'},
        },
        'settlementStatus': 'OPEN',
        'status': status,
        'issuedAt': ISSUED,
    }


def _present(value):
    """Return value, asserting it is not None (narrows Optional for pyright)."""
    assert value is not None
    return value


def _access_denied(operation):
    """Return an AccessDeniedException ClientError."""
    return ClientError(
        {
            'Error': {'Code': 'AccessDeniedException', 'Message': 'not authorized'},
            'ResponseMetadata': {'RequestId': 'req-1', 'HTTPStatusCode': 403},
        },
        operation,
    )


class TestClient:
    """The client is pinned to the service's Region."""

    def test_client_uses_us_east_1(self):
        """AWS Payments is served from us-east-1 whatever AWS_REGION says."""
        with patch.object(ops, 'create_aws_client') as factory:
            ops._create_payments_client()
        factory.assert_called_once_with('payments', region_name='us-east-1')


class TestParseEnumList:
    """List-or-string enum parameters are normalized and validated."""

    def test_none_is_omitted(self):
        """An omitted parameter returns no values and no error."""
        assert ops._parse_enum_list(None, ops.RECORD_TYPES, 'record_types') == (None, None)

    def test_single_string_case_insensitive(self):
        """A single lower-case value is accepted and upper-cased."""
        values, error = ops._parse_enum_list('invoice', ops.RECORD_TYPES, 'record_types')
        assert (values, error) == (['INVOICE'], None)

    def test_json_array_and_dedupe(self):
        """A JSON array string is parsed and repeats are dropped."""
        values, error = ops._parse_enum_list(
            '["OPEN", "open", "CLOSED"]', ops.SETTLEMENT_STATUSES, 'settlement_statuses'
        )
        assert (values, error) == (['OPEN', 'CLOSED'], None)

    def test_unknown_values_named(self):
        """Every unknown entry is named in one validation error."""
        error = _present(
            ops._parse_enum_list(['PAID', 'X'], ops.SETTLEMENT_STATUSES, 'statuses')[1]
        )
        assert error['error_type'] == 'validation_error'
        assert 'PAID' in error['message'] and 'X' in error['message']

    def test_bad_json_and_empty_list(self):
        """Malformed JSON and an empty list are rejected."""
        assert (
            _present(ops._parse_enum_list('[bad', ops.RECORD_TYPES, 'r')[1])['status'] == 'error'
        )
        assert _present(ops._parse_enum_list([], ops.RECORD_TYPES, 'r')[1])['status'] == 'error'


class TestParseHelpers:
    """Date and ID parsing."""

    def test_parse_date_formats(self):
        """Date-only and date-time strings parse as UTC; others fail."""
        assert ops._parse_date('2026-01-01', 'd')[0] == datetime(2026, 1, 1, tzinfo=timezone.utc)
        assert _present(ops._parse_date('2026-01-01T10:00:00', 'd')[0]).hour == 10
        assert ops._parse_date(None, 'd') == (None, None)
        assert 'YYYY-MM-DD' in _present(ops._parse_date('01/01/2026', 'd')[1])

    def test_parse_id_list(self):
        """IDs come from a list, a JSON array or one string, without repeats."""
        assert ops._parse_id_list(None, 'ids') == ([], None)
        assert ops._parse_id_list('A', 'ids') == (['A'], None)
        assert ops._parse_id_list('["A", "A", "B"]', 'ids') == (['A', 'B'], None)
        assert _present(ops._parse_id_list('[bad', 'ids')[1])['status'] == 'error'
        assert _present(ops._parse_id_list(5, 'ids')[1])['status'] == 'error'


class TestGetAccountBalance:
    """get_account_balance queries each balance type."""

    @pytest.mark.asyncio
    async def test_all_types_by_default(self, ctx):
        """Omitting balance_type queries all three types and tags each row."""
        client = MagicMock()
        client.get_account_balance.return_value = {
            'accountBalances': [
                {'amount': {'value': '10', 'currency': 'USD'}, 'merchantOfRecord': 'AWS Inc.'}
            ]
        }
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.get_account_balance(ctx)

        assert result['status'] == 'success'
        assert result['data']['balance_types_queried'] == list(ops.BALANCE_TYPES)
        assert [r['balanceType'] for r in result['data']['balances']] == list(ops.BALANCE_TYPES)
        assert client.get_account_balance.call_count == 3

    @pytest.mark.asyncio
    async def test_one_type(self, ctx):
        """A single balance_type queries only that type."""
        client = MagicMock()
        client.get_account_balance.return_value = {'accountBalances': []}
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.get_account_balance(ctx, balance_type='invoices_past_due')
        assert result['data']['balance_types_queried'] == ['INVOICES_PAST_DUE']
        assert client.get_account_balance.call_args.kwargs['balanceType'] == 'INVOICES_PAST_DUE'

    @pytest.mark.asyncio
    async def test_invalid_type(self, ctx):
        """An unknown balance_type is rejected before any call."""
        result = await ops.get_account_balance(ctx, balance_type='OVERDUE')
        assert result['error_type'] == 'validation_error'

    @pytest.mark.asyncio
    async def test_access_denied_names_permissions(self, ctx):
        """Access denial names both required actions and is not 'no balance'."""
        client = MagicMock()
        client.get_account_balance.side_effect = _access_denied('GetAccountBalance')
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.get_account_balance(ctx)
        assert result['error_type'] == 'access_denied'
        assert 'payments:GetAccountBalance' in result['message']
        assert 'payments:GetPaymentStatus' in result['message']
        assert result['request_id'] == 'req-1'


class TestListFinancialRecords:
    """list_financial_records builds the request and normalizes rows."""

    @pytest.mark.asyncio
    async def test_defaults_to_invoices(self, ctx):
        """Without record_types only invoices are requested; timestamps become ISO strings."""
        client = MagicMock()
        client.list_financial_records.return_value = {'financialRecordSummaries': [_summary()]}
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.list_financial_records(ctx)

        assert result['status'] == 'success'
        sent = client.list_financial_records.call_args.kwargs
        assert sent['types'] == ['INVOICE']
        assert 'settlementStatuses' not in sent and 'sortBy' not in sent
        record = result['data']['financial_records'][0]
        assert record['issuedAt'].startswith('2026-11-03')
        assert result['data']['filters']['sort_order'] == 'DESCENDING'
        assert 'details_errors' not in result['data']

    @pytest.mark.asyncio
    async def test_filters_are_sent(self, ctx):
        """Statuses, dates and sort order map to the API request."""
        client = MagicMock()
        client.list_financial_records.return_value = {'financialRecordSummaries': []}
        with patch(CLIENT_PATH, return_value=client):
            await ops.list_financial_records(
                ctx,
                record_types=['INVOICE', 'CREDIT_MEMO'],
                settlement_statuses='open',
                issued_after='2026-01-01',
                issued_before='2026-07-01',
                sort_order='ascending',
            )
        sent = client.list_financial_records.call_args.kwargs
        assert sent['types'] == ['INVOICE', 'CREDIT_MEMO']
        assert sent['settlementStatuses'] == ['OPEN']
        assert sent['issuedAfter'] == datetime(2026, 1, 1, tzinfo=timezone.utc)
        assert sent['issuedBefore'] == datetime(2026, 7, 1, tzinfo=timezone.utc)
        assert (sent['sortBy'], sent['sortOrder']) == ('ISSUED_AT', 'ASCENDING')

    @pytest.mark.asyncio
    async def test_include_details_merges_due_status(self, ctx):
        """include_details adds each record's details from BatchGetFinancialRecord."""
        client = MagicMock()
        client.list_financial_records.return_value = {
            'financialRecordSummaries': [
                _summary('INV-0000-0000-0000-0001'),
                _summary('INV-0000-0000-0000-0002'),
            ]
        }
        due = datetime(2026, 12, 3, tzinfo=timezone.utc)
        client.batch_get_financial_record.return_value = {
            'financialRecords': [
                {
                    **_summary('INV-0000-0000-0000-0001'),
                    'details': {'invoiceDetails': {'dueStatus': 'PAST_DUE', 'dueDate': due}},
                }
            ],
            'errors': [
                {
                    'key': {'identifier': 'INV-0000-0000-0000-0002'},
                    'code': 'NOT_FOUND',
                    'message': 'x',
                }
            ],
        }
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.list_financial_records(ctx, include_details=True)

        rows = result['data']['financial_records']
        assert rows[0]['details']['invoiceDetails']['dueStatus'] == 'PAST_DUE'
        assert rows[0]['details']['invoiceDetails']['dueDate'].startswith('2026-12-03')
        assert rows[1]['details'] is None
        assert result['data']['details_errors'][0]['code'] == 'NOT_FOUND'
        keys = client.batch_get_financial_record.call_args.kwargs['keys']
        assert keys == [
            {'identifier': 'INV-0000-0000-0000-0001'},
            {'identifier': 'INV-0000-0000-0000-0002'},
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'kwargs',
        [
            {'record_types': 'RECEIPT'},
            {'settlement_statuses': 'PAID'},
            {'sort_order': 'NEWEST'},
            {'issued_after': '2026/01/01'},
            {'issued_before': 'soon'},
            {'issued_after': '2026-02-01', 'issued_before': '2026-01-01'},
            {'max_items': 0},
        ],
    )
    async def test_invalid_inputs_rejected_locally(self, ctx, kwargs):
        """Invalid inputs return a validation_error without calling the API."""
        with patch(CLIENT_PATH) as factory:
            result = await ops.list_financial_records(ctx, **kwargs)
        assert result['error_type'] == 'validation_error'
        factory.assert_not_called()

    @pytest.mark.asyncio
    async def test_access_denied(self, ctx):
        """Access denial on the list names ListFinancialRecords."""
        client = MagicMock()
        client.list_financial_records.side_effect = _access_denied('ListFinancialRecords')
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.list_financial_records(ctx)
        assert result['error_type'] == 'access_denied'
        assert 'payments:ListFinancialRecords' in result['message']


class TestGetFinancialRecord:
    """get_financial_record takes exactly one identifier."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'kwargs, expected',
        [
            (
                {'financial_record_id': 'INV-0000-0000-0000-0001'},
                {'identifier': 'INV-0000-0000-0000-0001'},
            ),
            ({'invoice_id': '123'}, {'invoiceIdentifier': '123'}),
        ],
    )
    async def test_identifier_mapping(self, ctx, kwargs, expected):
        """Each identifier maps to its request field."""
        client = MagicMock()
        client.get_financial_record.return_value = {'financialRecord': _summary()}
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.get_financial_record(ctx, **kwargs)
        assert result['status'] == 'success'
        client.get_financial_record.assert_called_once_with(**expected)
        assert result['data']['financial_record']['issuedAt'].startswith('2026-11-03')

    @pytest.mark.asyncio
    @pytest.mark.parametrize('kwargs', [{}, {'financial_record_id': 'A', 'invoice_id': 'B'}])
    async def test_exactly_one(self, ctx, kwargs):
        """Neither or both identifiers is a validation error."""
        result = await ops.get_financial_record(ctx, **kwargs)
        assert result['error_type'] == 'validation_error'

    @pytest.mark.asyncio
    async def test_not_found_uses_shared_handler(self, ctx):
        """A non-permission error goes to the shared handler."""
        client = MagicMock()
        client.get_financial_record.side_effect = ClientError(
            {'Error': {'Code': 'ResourceNotFoundException', 'Message': 'missing'}},
            'GetFinancialRecord',
        )
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.get_financial_record(ctx, invoice_id='999')
        assert result['status'] == 'error'
        assert result.get('error_type') != 'access_denied'


class TestBatchGetFinancialRecords:
    """batch_get_financial_records validates and combines keys."""

    @pytest.mark.asyncio
    async def test_mixed_keys(self, ctx):
        """Record IDs and invoice IDs are sent together."""
        client = MagicMock()
        client.batch_get_financial_record.return_value = {'financialRecords': [], 'errors': []}
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.batch_get_financial_records(
                ctx, financial_record_ids=['INV-0000-0000-0000-0001'], invoice_ids='["9"]'
            )
        assert result['status'] == 'success'
        assert client.batch_get_financial_record.call_args.kwargs['keys'] == [
            {'identifier': 'INV-0000-0000-0000-0001'},
            {'invoiceIdentifier': '9'},
        ]

    @pytest.mark.asyncio
    async def test_limits(self, ctx):
        """No keys, too many keys and malformed lists are rejected."""
        assert (await ops.batch_get_financial_records(ctx))['error_type'] == 'validation_error'
        too_many = [f'ID-{i}' for i in range(101)]
        result = await ops.batch_get_financial_records(ctx, financial_record_ids=too_many)
        assert '101' in result['message']
        result = await ops.batch_get_financial_records(ctx, invoice_ids='[bad')
        assert result['status'] == 'error'
        result = await ops.batch_get_financial_records(ctx, financial_record_ids='[bad')
        assert result['status'] == 'error'

    @pytest.mark.asyncio
    async def test_access_denied(self, ctx):
        """Access denial names BatchGetFinancialRecord."""
        client = MagicMock()
        client.batch_get_financial_record.side_effect = _access_denied('BatchGetFinancialRecord')
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.batch_get_financial_records(ctx, invoice_ids=['1'])
        assert 'payments:BatchGetFinancialRecord' in result['message']


class TestPaymentInstruments:
    """Payment instrument operations."""

    @pytest.mark.asyncio
    async def test_list(self, ctx):
        """Instruments are listed with ISO timestamps."""
        client = MagicMock()
        client.list_payment_instruments.return_value = {
            'paymentInstrumentSummaries': [
                {
                    'id': 'pi-1',
                    'arn': 'arn',
                    'paymentMethod': 'CARD',
                    'status': 'ACTIVE',
                    'createdAt': ISSUED,
                }
            ]
        }
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.list_payment_instruments(ctx)
        row = result['data']['payment_instruments'][0]
        assert row['status'] == 'ACTIVE' and row['createdAt'].startswith('2026-11-03')

    @pytest.mark.asyncio
    async def test_list_rejects_bad_max_items(self, ctx):
        """max_items below 1 is rejected."""
        result = await ops.list_payment_instruments(ctx, max_items=0)
        assert result['error_type'] == 'validation_error'

    @pytest.mark.asyncio
    async def test_list_access_denied(self, ctx):
        """Access denial names ListPaymentInstruments only."""
        client = MagicMock()
        client.list_payment_instruments.side_effect = _access_denied('ListPaymentInstruments')
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.list_payment_instruments(ctx)
        assert 'payments:ListPaymentInstruments' in result['message']
        assert 'GetPaymentStatus' not in result['message']

    @pytest.mark.asyncio
    async def test_get(self, ctx):
        """One instrument is fetched by ID."""
        client = MagicMock()
        client.get_payment_instrument.return_value = {
            'paymentInstrument': {'arn': 'arn', 'paymentMethod': 'CARD', 'status': 'ACTIVE'}
        }
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.get_payment_instrument(ctx, payment_instrument_id=' pi-1 ')
        client.get_payment_instrument.assert_called_once_with(identifier='pi-1')
        assert result['data']['payment_instrument']['status'] == 'ACTIVE'

    @pytest.mark.asyncio
    async def test_get_requires_id(self, ctx):
        """A missing or blank ID is rejected."""
        assert (await ops.get_payment_instrument(ctx))['error_type'] == 'validation_error'
        result = await ops.get_payment_instrument(ctx, payment_instrument_id='  ')
        assert result['error_type'] == 'validation_error'

    @pytest.mark.asyncio
    async def test_get_access_denied(self, ctx):
        """Access denial names GetPaymentInstrument."""
        client = MagicMock()
        client.get_payment_instrument.side_effect = _access_denied('GetPaymentInstrument')
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.get_payment_instrument(ctx, payment_instrument_id='pi-1')
        assert 'payments:GetPaymentInstrument' in result['message']


class TestLegacyRecordIds:
    """Older records are listed with the invoice number as their ``id``.

    Seen against the live service: ``INV-1234-5678-9012-3456`` alongside
    ``1234567890``. botocore rejects the short form as ``identifier`` (min length
    17), so it must be sent as ``invoiceIdentifier``.
    """

    def test_record_key_by_shape(self):
        """Payments IDs go as identifier; anything else as invoiceIdentifier."""
        assert ops._record_key('INV-1234-5678-9012-3456') == {
            'identifier': 'INV-1234-5678-9012-3456'
        }
        assert ops._record_key('AWS-2026-1103-0001-0002') == {
            'identifier': 'AWS-2026-1103-0001-0002'
        }
        assert ops._record_key('1234567890') == {'invoiceIdentifier': '1234567890'}

    def test_index_by_record_ids(self):
        """Full records are found by id or by the invoice number in details."""
        full = [
            {'id': 'INV-1234-5678-9012-3456', 'details': {'invoiceDetails': {'invoiceId': 'E-1'}}},
            {'id': 'CM-0000-0000-0000', 'details': {'creditMemoDetails': {'invoiceId': '777'}}},
            {'id': None, 'details': None},
        ]
        index = ops._index_by_record_ids(full)
        assert index['INV-1234-5678-9012-3456'] is full[0]
        assert index['E-1'] is full[0]
        assert index['777'] is full[1]

    @pytest.mark.asyncio
    async def test_include_details_with_mixed_ids(self, ctx):
        """include_details sends each ID in the form botocore accepts and merges both."""
        client = MagicMock()
        client.list_financial_records.return_value = {
            'financialRecordSummaries': [
                _summary('INV-1234-5678-9012-3456', 'SETTLED'),
                _summary('1234567890', 'SETTLED'),
            ]
        }
        client.batch_get_financial_record.return_value = {
            'financialRecords': [
                {
                    **_summary('INV-1234-5678-9012-3456'),
                    'details': {'invoiceDetails': {'invoiceId': 'X-1', 'paymentTerms': 'Net30'}},
                },
                {
                    **_summary('1234567890'),
                    'details': {'invoiceDetails': {'invoiceId': '1234567890'}},
                },
            ],
            'errors': [],
        }
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.list_financial_records(ctx, include_details=True)

        assert client.batch_get_financial_record.call_args.kwargs['keys'] == [
            {'identifier': 'INV-1234-5678-9012-3456'},
            {'invoiceIdentifier': '1234567890'},
        ]
        rows = result['data']['financial_records']
        assert rows[0]['details']['invoiceDetails']['paymentTerms'] == 'Net30'
        assert rows[1]['details']['invoiceDetails']['invoiceId'] == '1234567890'

    @pytest.mark.asyncio
    async def test_get_financial_record_with_legacy_id(self, ctx):
        """A listed legacy id passed as financial_record_id is sent as invoiceIdentifier."""
        client = MagicMock()
        client.get_financial_record.return_value = {'financialRecord': _summary('1234567890')}
        with patch(CLIENT_PATH, return_value=client):
            result = await ops.get_financial_record(ctx, financial_record_id='1234567890')
        assert result['status'] == 'success'
        client.get_financial_record.assert_called_once_with(invoiceIdentifier='1234567890')

    @pytest.mark.asyncio
    async def test_batch_get_with_legacy_id(self, ctx):
        """batch_get_financial_records routes legacy ids the same way."""
        client = MagicMock()
        client.batch_get_financial_record.return_value = {'financialRecords': [], 'errors': []}
        with patch(CLIENT_PATH, return_value=client):
            await ops.batch_get_financial_records(
                ctx, financial_record_ids=['1234567890', 'INV-1234-5678-9012-3456']
            )
        assert client.batch_get_financial_record.call_args.kwargs['keys'] == [
            {'invoiceIdentifier': '1234567890'},
            {'identifier': 'INV-1234-5678-9012-3456'},
        ]

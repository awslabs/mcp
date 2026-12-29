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

"""AWS Payments operations for the AWS Billing and Cost Management MCP server.

This module contains the read-only operation handlers for the ``payments`` tool.
Each operation validates its inputs locally, performs the AWS Payments API call,
converts timestamps to ISO 8601 UTC strings, and returns the standardized
response envelope. No operation in this module can create, change or pay
anything: only the six read-only AWS Payments APIs are called.
"""

import json
import re
from ..utilities.aws_service_base import (
    PageSpec,
    create_aws_client,
    format_response,
    handle_aws_error,
    paginate_aws_items,
    with_pagination,
)
from ..utilities.sql_utils import convert_response_if_needed
from ..utilities.time_utils import normalize_datetimes_to_iso
from botocore.exceptions import ClientError
from datetime import datetime, timezone
from fastmcp import Context
from typing import Any, Dict, List, Optional, Sequence, Tuple


# AWS Payments is served from US East (N. Virginia) for customers in every
# commercial Region, so the client is pinned there rather than following
# AWS_REGION (a client in another Region would fail to resolve the endpoint).
PAYMENTS_REGION = 'us-east-1'

RECORD_TYPES = ('INVOICE', 'CREDIT_MEMO')
SETTLEMENT_STATUSES = ('OPEN', 'CLOSED')
BALANCE_TYPES = ('INVOICES_DUE', 'INVOICES_PAST_DUE', 'OUTSTANDING_CREDIT_MEMOS')
SORT_ORDERS = ('ASCENDING', 'DESCENDING')

# BatchGetFinancialRecord accepts at most 100 keys per call.
BATCH_GET_MAX_KEYS = 100

# Shape of an AWS Payments record ID (FinancialRecordIdentifier). Older records are
# listed with the invoice number as their ``id`` (for example ``1234567890``),
# which botocore rejects as an ``identifier`` (min length 17), so such IDs are sent
# as ``invoiceIdentifier`` instead.
_FINANCIAL_RECORD_ID = re.compile(r'^[A-Z]{2,3}-[0-9]{4}-[0-9]{4}-[0-9]{4}(-[0-9]{4})?$')


def _record_key(record_id: str) -> Dict[str, str]:
    """Build a FinancialRecordKey for an ID taken from a record's ``id``.

    Args:
        record_id: A record ``id``: an AWS Payments record ID or, for older
            records, the invoice number.

    Returns:
        ``{'identifier': ...}`` for an AWS Payments record ID, otherwise
        ``{'invoiceIdentifier': ...}``.
    """
    if _FINANCIAL_RECORD_ID.match(record_id):
        return {'identifier': record_id}
    return {'invoiceIdentifier': record_id}


def _index_by_record_ids(records: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Index full records by their ``id`` and by the invoice number in ``details``.

    Args:
        records: Full financial records from BatchGetFinancialRecord.

    Returns:
        Mapping from each ID a listed record may carry to its full record.
    """
    index: Dict[str, Dict[str, Any]] = {}
    for record in records:
        details = record.get('details') or {}
        for value in (
            record.get('id'),
            (details.get('invoiceDetails') or {}).get('invoiceId'),
            (details.get('creditMemoDetails') or {}).get('invoiceId'),
        ):
            if value and value not in index:
                index[value] = record
    return index


LIST_FINANCIAL_RECORDS_PAGE_SPEC = PageSpec(
    result_key='financialRecordSummaries',
    token_param='nextToken',
    token_key_in_response='nextToken',
    page_max=100,
    page_size_param='maxResults',
    # The service reports a bad caller next_token as ValidationException.
    caller_token_error_codes=frozenset({'ValidationException'}),
)

GET_ACCOUNT_BALANCE_PAGE_SPEC = PageSpec(
    result_key='accountBalances',
    token_param='nextToken',
    token_key_in_response='nextToken',
    page_max=100,
    page_size_param='maxResults',
    caller_token_error_codes=frozenset({'ValidationException'}),
)

LIST_PAYMENT_INSTRUMENTS_PAGE_SPEC = PageSpec(
    result_key='paymentInstrumentSummaries',
    token_param='nextToken',
    token_key_in_response='nextToken',
    page_max=25,
    page_size_param='maxResults',
    caller_token_error_codes=frozenset({'ValidationException'}),
)

# IAM actions each operation needs, from the Service Authorization Reference.
# The financial-record and balance APIs also require payments:GetPaymentStatus.
_REQUIRED_IAM_ACTIONS = {
    'GetAccountBalance': ('payments:GetAccountBalance', 'payments:GetPaymentStatus'),
    'ListFinancialRecords': ('payments:ListFinancialRecords', 'payments:GetPaymentStatus'),
    'GetFinancialRecord': ('payments:GetFinancialRecord', 'payments:GetPaymentStatus'),
    'BatchGetFinancialRecord': ('payments:BatchGetFinancialRecord', 'payments:GetPaymentStatus'),
    'ListPaymentInstruments': ('payments:ListPaymentInstruments',),
    'GetPaymentInstrument': ('payments:GetPaymentInstrument',),
}


def _create_payments_client() -> Any:
    """Create an AWS Payments client in the service's Region.

    Returns:
        boto3.client: AWS Payments client.
    """
    return create_aws_client('payments', region_name=PAYMENTS_REGION)


def _validation_error(message: str) -> Dict[str, Any]:
    """Return a standardized validation error.

    Args:
        message: What is wrong with the request and how to fix it.

    Returns:
        Dict containing the standardized error response.
    """
    return format_response(
        'error', {'message': message}, error_type='validation_error', service='Payments'
    )


def _parse_enum_list(
    value: Any, allowed: Sequence[str], parameter: str
) -> Tuple[Optional[List[str]], Optional[Dict[str, Any]]]:
    """Normalize a list-or-string enum parameter.

    Accepts a list, a JSON array string, or a single string. Entries are matched
    case-insensitively, repeats are dropped, and every unknown entry is named in
    one error.

    Args:
        value: The raw parameter value, or None.
        allowed: The valid enum values.
        parameter: Parameter name, for the error message.

    Returns:
        Tuple of (values, error). ``values`` is None when the parameter was omitted.
    """
    if value is None:
        return None, None

    items: Any = value
    if isinstance(value, str):
        text = value.strip()
        if text.startswith('['):
            try:
                items = json.loads(text)
            except ValueError:
                return None, _validation_error(f'{parameter} is not a valid JSON array: {value}')
        else:
            items = [text]

    if not isinstance(items, list) or not items:
        return None, _validation_error(
            f'{parameter} must be one value or a non-empty list of: {", ".join(allowed)}.'
        )

    normalized: List[str] = []
    unknown: List[str] = []
    for item in items:
        candidate = str(item).strip().upper()
        if candidate not in allowed:
            unknown.append(str(item))
        elif candidate not in normalized:
            normalized.append(candidate)

    if unknown:
        return None, _validation_error(
            f'Unknown {parameter} value(s): {", ".join(unknown)}. '
            f'Valid values: {", ".join(allowed)}.'
        )
    return normalized, None


def _parse_date(value: Optional[str], parameter: str) -> Tuple[Optional[datetime], Optional[str]]:
    """Parse a ``YYYY-MM-DD`` (or ``YYYY-MM-DDTHH:MM:SS``) UTC date.

    Args:
        value: The raw date string, or None.
        parameter: Parameter name, for the error message.

    Returns:
        Tuple of (moment, error_message).
    """
    if value is None:
        return None, None
    for fmt in ('%Y-%m-%d', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(value.strip(), fmt).replace(tzinfo=timezone.utc), None
        except ValueError:
            continue
    return None, f'{parameter} must be YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS (UTC), got "{value}".'


def _parse_id_list(value: Any, parameter: str) -> Tuple[List[str], Optional[Dict[str, Any]]]:
    """Normalize a list-or-string identifier parameter.

    Args:
        value: A list, a JSON array string, a single ID, or None.
        parameter: Parameter name, for the error message.

    Returns:
        Tuple of (ids, error). Repeats are dropped and order is kept.
    """
    if value is None:
        return [], None
    items: Any = value
    if isinstance(value, str):
        text = value.strip()
        if text.startswith('['):
            try:
                items = json.loads(text)
            except ValueError:
                return [], _validation_error(f'{parameter} is not a valid JSON array: {value}')
        else:
            items = [text]
    if not isinstance(items, list):
        return [], _validation_error(f'{parameter} must be an ID or a list of IDs.')
    ids: List[str] = []
    for item in items:
        text = str(item).strip()
        if text and text not in ids:
            ids.append(text)
    return ids, None


async def _handle_payments_error(ctx: Context, error: Exception, api_name: str) -> Dict[str, Any]:
    """Handle an AWS Payments error, naming the missing permission on access denial.

    An access denial must not read as "no invoices" or "nothing due", so it names
    the IAM actions the operation needs. Every other failure falls through to the
    shared handler.

    Args:
        ctx: The MCP context object.
        error: The exception that was raised.
        api_name: The AWS API operation name (for example ``"ListFinancialRecords"``).

    Returns:
        Dict containing the standardized error response.
    """
    if isinstance(error, ClientError):
        error_code = error.response.get('Error', {}).get('Code', '')
        if error_code in ('AccessDeniedException', 'AccessDenied'):
            actions = ', '.join(_REQUIRED_IAM_ACTIONS.get(api_name, (f'payments:{api_name}',)))
            metadata = error.response.get('ResponseMetadata', {})
            return {
                'status': 'error',
                'service': 'Payments',
                'operation': api_name,
                'error_type': 'access_denied',
                'message': (
                    f'Access denied for AWS Payments {api_name}. Ensure you have {actions}. '
                    'This is a permission failure, not an absence of invoices, balances or '
                    'payment methods.'
                ),
                'resolution': f'Add {actions} to the caller IAM policy.',
                'request_id': metadata.get('RequestId', 'Unknown'),
                'http_status': metadata.get('HTTPStatusCode', 0),
            }

    return await handle_aws_error(ctx, error, api_name, 'Payments')


async def _finalize_response(
    ctx: Context, response: Dict[str, Any], api_name: str, **conversion_kwargs: Any
) -> Dict[str, Any]:
    """Offload an oversized response to session SQL and wrap it in the envelope.

    Args:
        ctx: The MCP context object.
        response: The assembled response body.
        api_name: Conversion key identifying the operation.
        **conversion_kwargs: Query context passed through to the converter.

    Returns:
        The standardized success envelope.
    """
    converted = await convert_response_if_needed(ctx, response, api_name, **conversion_kwargs)
    return format_response('success', converted)


async def _batch_get_details(
    ctx: Context, client: Any, keys: List[Dict[str, str]]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Fetch full financial records in chunks of ``BATCH_GET_MAX_KEYS``.

    Args:
        ctx: The MCP context object.
        client: The AWS Payments client.
        keys: ``FinancialRecordKey`` dicts (``identifier`` or ``invoiceIdentifier``).

    Returns:
        Tuple of (records, errors) with timestamps normalized.
    """
    records: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    for start in range(0, len(keys), BATCH_GET_MAX_KEYS):
        chunk = keys[start : start + BATCH_GET_MAX_KEYS]
        response = client.batch_get_financial_record(keys=chunk)
        records.extend(normalize_datetimes_to_iso(response.get('financialRecords', [])))
        errors.extend(response.get('errors', []))
    await ctx.info(f'Fetched {len(records)} full financial records ({len(errors)} errors)')
    return records, errors


async def get_account_balance(ctx: Context, balance_type: Optional[Any] = None) -> Dict[str, Any]:
    """Get the account's balances of invoices due, past due, and unapplied credit memos.

    Each balance is one amount per merchant of record and currency; amounts are
    never added across merchants of record or currencies.

    Args:
        ctx: The MCP context object.
        balance_type: One of ``BALANCE_TYPES`` (or a list of them). Omit to get all three.

    Returns:
        Dict containing ``balances`` (one row per balance type, merchant of record
        and currency) and ``balance_types_queried``, or a standardized error.
    """
    types, error = _parse_enum_list(balance_type, BALANCE_TYPES, 'balance_type')
    if error:
        return error
    types = types or list(BALANCE_TYPES)

    try:
        client = _create_payments_client()
        balances: List[Dict[str, Any]] = []
        for kind in types:
            rows, _pages, _pagination = await paginate_aws_items(
                ctx,
                'GetAccountBalance',
                client.get_account_balance,
                {'balanceType': kind},
                GET_ACCOUNT_BALANCE_PAGE_SPEC,
            )
            balances.extend({'balanceType': kind, **row} for row in rows)

        await ctx.info(f'Retrieved {len(balances)} balance rows for {", ".join(types)}')
        response = {'balances': balances, 'balance_types_queried': types}
        return await _finalize_response(ctx, response, 'payments_get_account_balance')

    except Exception as e:
        return await _handle_payments_error(ctx, e, 'GetAccountBalance')


async def list_financial_records(
    ctx: Context,
    record_types: Optional[Any] = None,
    settlement_statuses: Optional[Any] = None,
    issued_after: Optional[str] = None,
    issued_before: Optional[str] = None,
    sort_order: Optional[str] = None,
    include_details: Optional[bool] = None,
    max_items: Optional[int] = None,
    next_token: Optional[str] = None,
) -> Dict[str, Any]:
    """List invoices and/or credit memos with their settlement state.

    Args:
        ctx: The MCP context object.
        record_types: ``INVOICE`` and/or ``CREDIT_MEMO``. Defaults to ``INVOICE``.
        settlement_statuses: ``OPEN`` and/or ``CLOSED``. Omit for both.
        issued_after: Only records issued on or after this UTC date (YYYY-MM-DD).
        issued_before: Only records issued before this UTC date (YYYY-MM-DD).
        sort_order: ``DESCENDING`` (default, newest first) or ``ASCENDING`` by issue date.
        include_details: Also fetch each record's type-specific details (due status,
            due date, billing period, payment terms) with BatchGetFinancialRecord.
        max_items: Most records to return. None fetches every page.
        next_token: Pagination token from a previous response.

    Returns:
        Dict containing ``financial_records``, the ``filters`` applied and the
        pagination fields, or a standardized error.
    """
    types, error = _parse_enum_list(record_types, RECORD_TYPES, 'record_types')
    if error:
        return error
    types = types or ['INVOICE']

    statuses, error = _parse_enum_list(
        settlement_statuses, SETTLEMENT_STATUSES, 'settlement_statuses'
    )
    if error:
        return error

    order = None
    if sort_order is not None:
        order = sort_order.strip().upper()
        if order not in SORT_ORDERS:
            return _validation_error(f'sort_order must be one of: {", ".join(SORT_ORDERS)}.')

    after, message = _parse_date(issued_after, 'issued_after')
    if message:
        return _validation_error(message)
    before, message = _parse_date(issued_before, 'issued_before')
    if message:
        return _validation_error(message)
    if after and before and before <= after:
        return _validation_error('issued_before must be later than issued_after.')

    if max_items is not None and max_items < 1:
        return _validation_error('max_items must be at least 1, or omitted to fetch every page.')

    request: Dict[str, Any] = {'types': types}
    if statuses:
        request['settlementStatuses'] = statuses
    if after:
        request['issuedAfter'] = after
    if before:
        request['issuedBefore'] = before
    if order:
        request['sortBy'] = 'ISSUED_AT'
        request['sortOrder'] = order

    try:
        client = _create_payments_client()
        rows, _pages, pagination = await paginate_aws_items(
            ctx,
            'ListFinancialRecords',
            client.list_financial_records,
            request,
            LIST_FINANCIAL_RECORDS_PAGE_SPEC,
            max_items=max_items,
            next_token=next_token,
        )
        records = normalize_datetimes_to_iso(rows)
        await ctx.info(f'Listed {len(records)} financial records')

        details_errors: List[Dict[str, Any]] = []
        if include_details and records:
            full, details_errors = await _batch_get_details(
                ctx, client, [_record_key(r['id']) for r in records if r.get('id')]
            )
            by_id = _index_by_record_ids(full)
            records = [
                {**r, 'details': by_id.get(r.get('id'), {}).get('details')} for r in records
            ]

        response: Dict[str, Any] = {
            'financial_records': records,
            'filters': {
                'record_types': types,
                'settlement_statuses': statuses or list(SETTLEMENT_STATUSES),
                'issued_after': issued_after,
                'issued_before': issued_before,
                'sort_order': order or 'DESCENDING',
            },
        }
        if include_details:
            response['details_errors'] = details_errors

        response = with_pagination(response, pagination)
        return await _finalize_response(ctx, response, 'payments_list_financial_records')

    except Exception as e:
        return await _handle_payments_error(ctx, e, 'ListFinancialRecords')


async def get_financial_record(
    ctx: Context,
    financial_record_id: Optional[str] = None,
    invoice_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Get one invoice or credit memo with its type-specific details.

    Args:
        ctx: The MCP context object.
        financial_record_id: The AWS Payments record ID (the ``id`` from list_financial_records).
        invoice_id: The AWS Invoicing invoice ID printed on the invoice.

    Returns:
        Dict containing ``financial_record``, or a standardized error.
    """
    if bool(financial_record_id) == bool(invoice_id):
        return _validation_error('Provide exactly one of financial_record_id or invoice_id.')

    request = (
        _record_key(financial_record_id.strip())
        if financial_record_id
        else {'invoiceIdentifier': str(invoice_id).strip()}
    )
    try:
        client = _create_payments_client()
        response = client.get_financial_record(**request)
        record = normalize_datetimes_to_iso(response.get('financialRecord', {}))
        return format_response('success', {'financial_record': record})
    except Exception as e:
        return await _handle_payments_error(ctx, e, 'GetFinancialRecord')


async def batch_get_financial_records(
    ctx: Context,
    financial_record_ids: Optional[Any] = None,
    invoice_ids: Optional[Any] = None,
) -> Dict[str, Any]:
    """Get several invoices or credit memos with their type-specific details.

    Args:
        ctx: The MCP context object.
        financial_record_ids: AWS Payments record IDs (list or JSON array string).
        invoice_ids: AWS Invoicing invoice IDs (list or JSON array string).

    Returns:
        Dict containing ``financial_records`` and ``errors`` (keys that failed),
        or a standardized error.
    """
    record_ids, error = _parse_id_list(financial_record_ids, 'financial_record_ids')
    if error:
        return error
    inv_ids, error = _parse_id_list(invoice_ids, 'invoice_ids')
    if error:
        return error

    keys = [_record_key(i) for i in record_ids] + [{'invoiceIdentifier': i} for i in inv_ids]
    if not keys:
        return _validation_error('Provide financial_record_ids and/or invoice_ids.')
    if len(keys) > BATCH_GET_MAX_KEYS:
        return _validation_error(
            f'At most {BATCH_GET_MAX_KEYS} IDs per call; got {len(keys)}. Split the request.'
        )

    try:
        client = _create_payments_client()
        records, errors = await _batch_get_details(ctx, client, keys)
        response = {'financial_records': records, 'errors': errors}
        return await _finalize_response(ctx, response, 'payments_batch_get_financial_records')
    except Exception as e:
        return await _handle_payments_error(ctx, e, 'BatchGetFinancialRecord')


async def list_payment_instruments(
    ctx: Context, max_items: Optional[int] = None, next_token: Optional[str] = None
) -> Dict[str, Any]:
    """List the payment methods on the account and whether each is usable.

    Args:
        ctx: The MCP context object.
        max_items: Most payment instruments to return. None fetches every page.
        next_token: Pagination token from a previous response.

    Returns:
        Dict containing ``payment_instruments`` and the pagination fields, or a
        standardized error.
    """
    if max_items is not None and max_items < 1:
        return _validation_error('max_items must be at least 1, or omitted to fetch every page.')
    try:
        client = _create_payments_client()
        rows, _pages, pagination = await paginate_aws_items(
            ctx,
            'ListPaymentInstruments',
            client.list_payment_instruments,
            {},
            LIST_PAYMENT_INSTRUMENTS_PAGE_SPEC,
            max_items=max_items,
            next_token=next_token,
        )
        response = with_pagination(
            {'payment_instruments': normalize_datetimes_to_iso(rows)}, pagination
        )
        return await _finalize_response(ctx, response, 'payments_list_payment_instruments')
    except Exception as e:
        return await _handle_payments_error(ctx, e, 'ListPaymentInstruments')


async def get_payment_instrument(
    ctx: Context, payment_instrument_id: Optional[str] = None
) -> Dict[str, Any]:
    """Get one payment instrument with its method-specific details.

    Args:
        ctx: The MCP context object.
        payment_instrument_id: The payment instrument ID or ARN.

    Returns:
        Dict containing ``payment_instrument``, or a standardized error.
    """
    if not payment_instrument_id or not payment_instrument_id.strip():
        return _validation_error(
            'payment_instrument_id is required (the id or arn from list_payment_instruments).'
        )
    try:
        client = _create_payments_client()
        response = client.get_payment_instrument(identifier=payment_instrument_id.strip())
        instrument = normalize_datetimes_to_iso(response.get('paymentInstrument', {}))
        return format_response('success', {'payment_instrument': instrument})
    except Exception as e:
        return await _handle_payments_error(ctx, e, 'GetPaymentInstrument')

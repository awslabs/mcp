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

"""AWS Payments tools for the AWS Billing and Cost Management MCP server.

Exposes a single read-only ``payments`` tool that routes by ``operation``
(mirroring the credits and invoicing tools): account balances, invoices and
credit memos with their settlement and due status, and payment methods.
"""

from ..utilities.aws_service_base import format_response
from .payments_operations import batch_get_financial_records as _batch_get_financial_records
from .payments_operations import get_account_balance as _get_account_balance
from .payments_operations import get_financial_record as _get_financial_record
from .payments_operations import get_payment_instrument as _get_payment_instrument
from .payments_operations import list_financial_records as _list_financial_records
from .payments_operations import list_payment_instruments as _list_payment_instruments
from fastmcp import Context, FastMCP
from typing import Any, Dict, Optional


payments_server = FastMCP(
    name='payments-tools',
    instructions='Read-only tools for AWS Payments: balances, invoice payment status, payment methods',
)

OPERATIONS = (
    'get_account_balance',
    'list_financial_records',
    'get_financial_record',
    'batch_get_financial_records',
    'list_payment_instruments',
    'get_payment_instrument',
)


async def _payments(
    ctx: Context,
    operation: str,
    balance_type: Optional[Any] = None,
    record_types: Optional[Any] = None,
    settlement_statuses: Optional[Any] = None,
    issued_after: Optional[str] = None,
    issued_before: Optional[str] = None,
    sort_order: Optional[str] = None,
    include_details: Optional[bool] = None,
    financial_record_id: Optional[str] = None,
    invoice_id: Optional[str] = None,
    financial_record_ids: Optional[Any] = None,
    invoice_ids: Optional[Any] = None,
    payment_instrument_id: Optional[str] = None,
    max_items: Optional[int] = None,
    next_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Route an AWS Payments ``operation`` to its handler.

    Kept separate from the FastMCP-decorated wrapper so the routing can be unit
    tested directly (decorated tools cannot be invoked as plain functions).

    Args:
        ctx: The MCP context object.
        operation: One of ``OPERATIONS``.
        balance_type: Balance type(s) for get_account_balance.
        record_types: Record type(s) for list_financial_records.
        settlement_statuses: Settlement status(es) for list_financial_records.
        issued_after: Inclusive lower issue date (YYYY-MM-DD) for list_financial_records.
        issued_before: Exclusive upper issue date (YYYY-MM-DD) for list_financial_records.
        sort_order: ASCENDING or DESCENDING by issue date for list_financial_records.
        include_details: Add due status and due date to list_financial_records rows.
        financial_record_id: Record ID for get_financial_record.
        invoice_id: Invoice ID for get_financial_record.
        financial_record_ids: Record IDs for batch_get_financial_records.
        invoice_ids: Invoice IDs for batch_get_financial_records.
        payment_instrument_id: Payment instrument ID or ARN for get_payment_instrument.
        max_items: Most items to return for the list operations.
        next_token: Pagination token for the list operations.

    Returns:
        The operation's response, or a standardized error for an unknown operation.
    """
    await ctx.info(f'Payments operation: {operation}')

    if operation == 'get_account_balance':
        return await _get_account_balance(ctx, balance_type=balance_type)

    if operation == 'list_financial_records':
        return await _list_financial_records(
            ctx,
            record_types=record_types,
            settlement_statuses=settlement_statuses,
            issued_after=issued_after,
            issued_before=issued_before,
            sort_order=sort_order,
            include_details=include_details,
            max_items=max_items,
            next_token=next_token,
        )

    if operation == 'get_financial_record':
        return await _get_financial_record(
            ctx, financial_record_id=financial_record_id, invoice_id=invoice_id
        )

    if operation == 'batch_get_financial_records':
        return await _batch_get_financial_records(
            ctx, financial_record_ids=financial_record_ids, invoice_ids=invoice_ids
        )

    if operation == 'list_payment_instruments':
        return await _list_payment_instruments(ctx, max_items=max_items, next_token=next_token)

    if operation == 'get_payment_instrument':
        return await _get_payment_instrument(ctx, payment_instrument_id=payment_instrument_id)

    return format_response(
        'error',
        {
            'message': (
                f"Unsupported operation: '{operation}'. Supported operations: "
                f'{", ".join(OPERATIONS)}.'
            )
        },
        error_type='validation_error',
    )


@payments_server.tool(
    name='payments',
    description="""Read-only AWS Payments data for the calling account: what is owed, what is due or past due, how each invoice was settled, and which payment methods are usable. Nothing here makes or changes a payment. Pick an action with `operation`.

## OPERATIONS

1) get_account_balance - totals of OUTSTANDING records. Optional balance_type: INVOICES_DUE, INVOICES_PAST_DUE, OUTSTANDING_CREDIT_MEMOS (one or a list; omit for all three). Rows: balanceType, amount, merchantOfRecord.
2) list_financial_records - invoices and/or credit memos, newest first. Optional: record_types (INVOICE default, CREDIT_MEMO), settlement_statuses (OPEN, CLOSED; omit for both), issued_after / issued_before (YYYY-MM-DD UTC), sort_order (DESCENDING default, ASCENDING), include_details (true adds `details` with the due status, needed to tell DUE from PAST_DUE), max_items, next_token.
3) get_financial_record - one record. Exactly one of financial_record_id (`id`) or invoice_id (the number printed on the invoice). Older records are listed with the invoice number as `id` and may come back without `id`; identify them by details.invoiceDetails.invoiceId.
4) batch_get_financial_records - up to 100 records: financial_record_ids and/or invoice_ids. Keys that fail are returned in `errors` (code NOT_FOUND or INTERNAL_ERROR).
5) list_payment_instruments - payment methods and their status. Optional max_items, next_token.
6) get_payment_instrument - one payment method with `details`. Required payment_instrument_id (id or arn).

## RESPONSE FIELDS

Financial record: id, type (INVOICE or CREDIT_MEMO), businessUnit {merchantOfRecord, lineOfBusiness: AWS_CLOUD_SERVICES, PROSERVE_MARKETING_AND_TRAINING, AWS_MARKETPLACE}, amount {value, currency}, balances {outstanding, processing, settled, canceled}, settlementStatus (OPEN or CLOSED), status, issuedAt, closedAt (only once closed).
- status: OUTSTANDING (part unpaid, nothing in progress), PROCESSING (a payment is in progress), SETTLED (fully paid or covered by credit memos), CANCELED (voided).
- balances always add up to amount; outstanding is what remains to pay (invoice) or credit not yet applied (credit memo).
- details.invoiceDetails: invoiceId, dueStatus (DUE or PAST_DUE, present only while status is OUTSTANDING), dueDate (past due from the next day), billingPeriod {startDate, endDate}, paymentTerms (e.g. Net30), invoiceFrequency (ONE_TIME or RECURRING). details.creditMemoDetails: invoiceId, billingPeriod.
Payment instrument: id, arn, paymentMethod (CARD, US_ACH_BANK_ACCOUNT, SEPA_BANK_ACCOUNT, UK_BACS_BANK_ACCOUNT, IN_NET_BANKING, CN_BANK_REDIRECT, UPI, PIX, PAY_BY_INVOICE), status (ACTIVE, PENDING_SETUP, SETUP_IN_PROGRESS, INVALID), createdAt, updatedAt.

## IMPORTANT

- Never add amounts across currencies or merchants of record; report one total per currency.
- An empty result is a real answer: no `balances` rows means nothing is outstanding for that balance type, and no OPEN records means nothing is unpaid. It is not an error.
- "Unpaid" = status OUTSTANDING or PROCESSING. "Paid" = SETTLED. For "what is past due", use get_account_balance, then list_financial_records with settlement_statuses OPEN and include_details true.
- An access_denied error is a missing permission (payments:* plus payments:GetPaymentStatus), not an absence of invoices.
- A large list is offloaded to SQL (`table_name`); query it with the session-sql tool.

EXAMPLES
- {"operation": "get_account_balance"}
- {"operation": "list_financial_records", "settlement_statuses": ["OPEN"], "include_details": true}
- {"operation": "list_financial_records", "record_types": ["INVOICE", "CREDIT_MEMO"], "issued_after": "2026-01-01"}
- {"operation": "get_financial_record", "invoice_id": "1234567890"}
- {"operation": "list_payment_instruments"}""",
)
async def payments(
    ctx: Context,
    operation: str,
    balance_type: Optional[Any] = None,
    record_types: Optional[Any] = None,
    settlement_statuses: Optional[Any] = None,
    issued_after: Optional[str] = None,
    issued_before: Optional[str] = None,
    sort_order: Optional[str] = None,
    include_details: Optional[bool] = None,
    financial_record_id: Optional[str] = None,
    invoice_id: Optional[str] = None,
    financial_record_ids: Optional[Any] = None,
    invoice_ids: Optional[Any] = None,
    payment_instrument_id: Optional[str] = None,
    max_items: Optional[int] = None,
    next_token: Optional[str] = None,
) -> Dict[str, Any]:
    """FastMCP wrapper for AWS Payments operations.

    Args:
        ctx: The MCP context object.
        operation: One of ``OPERATIONS``.
        balance_type: Balance type(s) for get_account_balance.
        record_types: Record type(s) for list_financial_records.
        settlement_statuses: Settlement status(es) for list_financial_records.
        issued_after: Inclusive lower issue date (YYYY-MM-DD) for list_financial_records.
        issued_before: Exclusive upper issue date (YYYY-MM-DD) for list_financial_records.
        sort_order: ASCENDING or DESCENDING by issue date for list_financial_records.
        include_details: Add due status and due date to list_financial_records rows.
        financial_record_id: Record ID for get_financial_record.
        invoice_id: Invoice ID for get_financial_record.
        financial_record_ids: Record IDs for batch_get_financial_records.
        invoice_ids: Invoice IDs for batch_get_financial_records.
        payment_instrument_id: Payment instrument ID or ARN for get_payment_instrument.
        max_items: Most items to return for the list operations.
        next_token: Pagination token for the list operations.

    Returns:
        Dict containing the operation result.
    """
    return await _payments(
        ctx,
        operation,
        balance_type=balance_type,
        record_types=record_types,
        settlement_statuses=settlement_statuses,
        issued_after=issued_after,
        issued_before=issued_before,
        sort_order=sort_order,
        include_details=include_details,
        financial_record_id=financial_record_id,
        invoice_id=invoice_id,
        financial_record_ids=financial_record_ids,
        invoice_ids=invoice_ids,
        payment_instrument_id=payment_instrument_id,
        max_items=max_items,
        next_token=next_token,
    )

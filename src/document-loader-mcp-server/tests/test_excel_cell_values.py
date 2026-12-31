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
"""Tests that read_document does not change Excel cell values."""

import pytest
from awslabs.document_loader_mcp_server.server import read_document
from datetime import datetime
from openpyxl import Workbook
from tests.test_document_parsing import MockContext


async def _read_rows(tmp_path, *columns):
    """Save a one-sheet workbook with the given columns and return its table rows."""
    workbook = Workbook()
    sheet = workbook.active
    for row in zip(*columns):
        sheet.append(row)
    path = tmp_path / 'book.xlsx'
    workbook.save(path)

    result = await read_document(MockContext(), str(path), 'xlsx', 30)

    assert result.status == 'success', result.error_message
    lines = [line for line in result.content.splitlines() if line.startswith('|')]
    return [[cell.strip() for cell in line.strip('|').split('|')] for line in lines[2:]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'cells,expected',
    [
        # Text that looks like a number, such as an AWS account ID or a ZIP code.
        (['012345678901', '000000000042'], ['012345678901', '000000000042']),
        (['1E5', '+15551234567'], ['1E5', '+15551234567']),
        # Numbers next to a blank cell.
        ([123456789012, None, 7], ['123456789012', '', '7']),
        # One long number must not round the rest of its column.
        ([1234567.891234, 0.1, 250], ['1234567.891234', '0.1', '250']),
        ([0.1 + 0.2, 0.123456789, -2.5], ['0.3', '0.123456789', '-2.5']),
        # Text that pandas reads as a missing value.
        (['NA', 'None', 'n/a'], ['NA', 'None', 'n/a']),
        ([True, None, False], ['True', '', 'False']),
        # An error cell must not round the numbers below it.
        (['#N/A', 123456789012, 12], ['NaN', '123456789012', '12']),
        ([datetime(2026, 5, 6), None], ['2026-05-06', '']),
        (
            [datetime(2026, 5, 6), None, datetime(2026, 5, 6, 7, 8, 9)],
            ['2026-05-06 00:00:00', '', '2026-05-06 07:08:09'],
        ),
    ],
)
async def test_read_document_keeps_excel_cell_values(tmp_path, cells, expected):
    """Text stays text, and numbers and dates are written out in full."""
    row_numbers = list(range(1, len(cells) + 1))

    rows = await _read_rows(tmp_path, ['row', *row_numbers], ['value', *cells])

    assert rows == [[str(number), value] for number, value in zip(row_numbers, expected)]

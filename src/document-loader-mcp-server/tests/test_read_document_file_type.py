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
"""Tests for read_document when the file is not the kind file_type names."""

import pytest
from awslabs.document_loader_mcp_server.server import read_document
from tests.test_document_parsing import DocumentTestGenerator, MockContext
from unittest.mock import patch


def _touch(tmp_path, name):
    """Create an empty file; these tests never reach a parser."""
    path = tmp_path / name
    path.write_bytes(b'')
    return str(path)


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['pic.png', 'pic.JPG', 'pic.webp'])
@pytest.mark.parametrize('file_type', ['pdf', 'docx', 'xlsx', 'pptx'])
async def test_read_document_rejects_image(tmp_path, name, file_type):
    """An image is an error that points to read_image, not an empty success."""
    result = await read_document(MockContext(), _touch(tmp_path, name), file_type, 30)

    assert result.status == 'error'
    assert result.content == ''
    assert 'read_image' in result.error_message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'name,file_type,expected',
    [
        ('memo.docx', 'pdf', "file_type='docx'"),
        ('report.pdf', 'docx', "file_type='pdf'"),
        ('report.PDF', 'xlsx', "file_type='pdf'"),
        ('sheet.xls', 'pptx', "file_type='xls'"),
        ('deck.pptx', 'doc', "file_type='pptx'"),
    ],
)
async def test_read_document_rejects_other_document_kind(tmp_path, name, file_type, expected):
    """A document of another kind is an error that names the file_type to use."""
    result = await read_document(MockContext(), _touch(tmp_path, name), file_type, 30)

    assert result.status == 'error'
    assert 'does not match' in result.error_message
    assert expected in result.error_message


@pytest.mark.asyncio
async def test_read_document_mismatch_does_not_start_a_parser(tmp_path):
    """A mismatched file is rejected before any conversion work starts."""
    path = _touch(tmp_path, 'pic.png')
    with patch('awslabs.document_loader_mcp_server.server._run_with_timeout') as run:
        result = await read_document(MockContext(), path, 'docx', 30)

    assert result.status == 'error'
    run.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'name,file_type',
    [('memo.doc', 'docx'), ('memo.docx', 'doc'), ('sheet.xls', 'xlsx'), ('deck.ppt', 'pptx')],
)
async def test_read_document_accepts_legacy_and_current_extension(tmp_path, name, file_type):
    """The .doc/.docx style pairs of one application stay interchangeable."""
    path = _touch(tmp_path, name)
    with patch(
        'awslabs.document_loader_mcp_server.server._run_with_timeout', return_value='text'
    ) as run:
        result = await read_document(MockContext(), path, file_type, 30)

    assert result.status == 'success'
    run.assert_called_once()


@pytest.mark.asyncio
async def test_read_document_matching_pdf_is_still_read(tmp_path):
    """A PDF read with file_type='pdf' returns its text as before."""
    path = DocumentTestGenerator(str(tmp_path)).generate_sample_pdf()
    result = await read_document(MockContext(), path, 'pdf', 30)

    assert result.status == 'success'
    assert result.content


@pytest.mark.asyncio
async def test_read_document_missing_file_is_reported_before_mismatch(tmp_path):
    """A missing file is still reported as not found, whatever its extension."""
    result = await read_document(MockContext(), str(tmp_path / 'missing.png'), 'docx', 30)

    assert result.status == 'error'
    assert 'File not found' in result.error_message


@pytest.mark.asyncio
async def test_read_document_outside_base_directory_is_reported_before_mismatch(tmp_path):
    """A path outside DOCUMENT_BASE_DIR is denied without a file-type message."""
    base = tmp_path / 'base'
    base.mkdir()
    outside = _touch(tmp_path, 'pic.png')
    with patch.dict('os.environ', {'DOCUMENT_BASE_DIR': str(base)}):
        result = await read_document(MockContext(), outside, 'docx', 30)

    assert result.status == 'error'
    assert 'Access denied' in result.error_message

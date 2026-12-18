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
"""Tests for read_document with legacy binary Word (.doc) and PowerPoint (.ppt) files."""

import os
import pytest
import shutil
from awslabs.document_loader_mcp_server import server
from awslabs.document_loader_mcp_server.server import (
    _OLE2_SIGNATURE,
    _convert_with_soffice,
    _find_soffice,
    _legacy_office_target,
    read_document,
)
from tests.test_document_parsing import DocumentTestGenerator, MockContext
from unittest.mock import patch


def _ole2_file(tmp_path, name):
    """Create a file that starts like a legacy binary Office file."""
    path = tmp_path / name
    path.write_bytes(_OLE2_SIGNATURE + b'\x00' * 504)
    return str(path)


@pytest.mark.parametrize(
    'name,expected',
    [('memo.doc', 'docx'), ('MEMO.DOC', 'docx'), ('deck.ppt', 'pptx'), ('sheet.xls', None)],
)
def test_legacy_office_target_for_ole2_files(tmp_path, name, expected):
    """Binary .doc and .ppt files go to soffice; binary .xls stays with markitdown."""
    assert _legacy_office_target(_ole2_file(tmp_path, name)) == expected


@pytest.mark.parametrize('name', ['memo.doc', 'deck.ppt'])
def test_legacy_office_target_ignores_renamed_ooxml(tmp_path, name):
    """A .doc or .ppt that is really a ZIP-based OOXML file is left to markitdown."""
    path = tmp_path / name
    path.write_bytes(b'PK\x03\x04' + b'\x00' * 60)
    assert _legacy_office_target(str(path)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('name,file_type', [('memo.doc', 'doc'), ('deck.ppt', 'ppt')])
async def test_read_document_legacy_file_without_soffice(tmp_path, name, file_type):
    """Without soffice, a legacy file gets an error that says LibreOffice is needed."""
    path = _ole2_file(tmp_path, name)
    with (
        patch.object(server, '_find_soffice', return_value=None),
        patch.object(server, '_run_with_timeout') as run,
    ):
        result = await read_document(MockContext(), path, file_type, 30)

    assert result.status == 'error'
    assert 'LibreOffice' in result.error_message
    assert f'read legacy .{file_type} files' in result.error_message
    run.assert_not_called()


@pytest.mark.asyncio
async def test_read_document_unreadable_legacy_file(tmp_path):
    """A file that cannot be opened to check its format is an error response."""
    path = _ole2_file(tmp_path, 'memo.doc')
    with patch.object(server, '_legacy_office_target', side_effect=PermissionError('denied')):
        result = await read_document(MockContext(), path, 'doc', 30)

    assert result.status == 'error'
    assert 'denied' in result.error_message


@pytest.mark.asyncio
async def test_read_document_converts_legacy_doc_before_markitdown(tmp_path):
    """A legacy .doc is converted to DOCX by soffice and the DOCX is read."""
    path = _ole2_file(tmp_path, 'memo.doc')
    sample_docx = DocumentTestGenerator(str(tmp_path / 'samples')).generate_sample_docx()
    conversions = []

    def fake_soffice(file_path, temp_dir, target_format, timeout_seconds=None, cancel=None):
        conversions.append((file_path, target_format))
        converted = os.path.join(temp_dir, f'memo.{target_format}')
        shutil.copy(sample_docx, converted)
        return converted

    with (
        patch.object(server, '_find_soffice', return_value='/usr/bin/soffice'),
        patch.object(server, '_convert_with_soffice', side_effect=fake_soffice),
    ):
        result = await read_document(MockContext(), path, 'doc', 30)

    assert result.status == 'success', result.error_message
    assert 'Sample DOCX Document for Testing' in result.content
    assert conversions == [(path, 'docx')]


@pytest.mark.asyncio
async def test_read_document_removes_soffice_output(tmp_path):
    """The converted copy is removed after reading, also when the conversion fails."""
    path = _ole2_file(tmp_path, 'deck.ppt')
    temp_dirs = []

    def failing_soffice(file_path, temp_dir, target_format, timeout_seconds=None, cancel=None):
        temp_dirs.append(temp_dir)
        raise FileNotFoundError('PPTX file not found after soffice conversion')

    with (
        patch.object(server, '_find_soffice', return_value='/usr/bin/soffice'),
        patch.object(server, '_convert_with_soffice', side_effect=failing_soffice),
    ):
        result = await read_document(MockContext(), path, 'ppt', 30)

    assert result.status == 'error'
    assert len(temp_dirs) == 1
    assert not os.path.exists(temp_dirs[0])


@pytest.mark.skipif(_find_soffice() is None, reason='LibreOffice (soffice) is not installed')
@pytest.mark.asyncio
@pytest.mark.parametrize(
    'generate,legacy_format,expected',
    [
        ('generate_sample_docx', 'doc', 'Sample DOCX Document for Testing'),
        ('generate_sample_pptx', 'ppt', 'Document Loader MCP Server'),
    ],
)
async def test_read_document_reads_real_legacy_files(tmp_path, generate, legacy_format, expected):
    """A real .doc or .ppt saved by soffice is read back with its text."""
    sample = getattr(DocumentTestGenerator(str(tmp_path / 'samples')), generate)()
    legacy_dir = tmp_path / 'legacy'
    legacy_dir.mkdir()
    legacy_path = _convert_with_soffice(sample, str(legacy_dir), legacy_format)
    with open(legacy_path, 'rb') as f:
        assert f.read(len(_OLE2_SIGNATURE)) == _OLE2_SIGNATURE

    result = await read_document(MockContext(), legacy_path, legacy_format, 120)

    assert result.status == 'success', result.error_message
    assert expected in result.content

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
from pathlib import Path
from tests.test_document_parsing import DocumentTestGenerator, MockContext
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse
from urllib.request import url2pathname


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
        patch.object(server, '_convert_with_soffice') as convert,
    ):
        result = await read_document(MockContext(), path, file_type, 30)

    assert result.status == 'error'
    assert 'LibreOffice' in result.error_message
    assert f'read legacy .{file_type} files' in result.error_message
    convert.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('value', ['1', 'true', 'YES'])
async def test_read_document_legacy_conversion_disabled(tmp_path, monkeypatch, value):
    """DISABLE_LEGACY_OFFICE_CONVERSION keeps soffice off the read path."""
    monkeypatch.setenv('DISABLE_LEGACY_OFFICE_CONVERSION', value)
    path = _ole2_file(tmp_path, 'memo.doc')
    with (
        patch.object(server, '_find_soffice', return_value='/usr/bin/soffice'),
        patch.object(server, '_convert_with_soffice') as convert,
    ):
        result = await read_document(MockContext(), path, 'doc', 30)

    assert result.status == 'error'
    assert 'DISABLE_LEGACY_OFFICE_CONVERSION' in result.error_message
    convert.assert_not_called()


@pytest.mark.asyncio
async def test_read_document_legacy_conversion_disable_does_not_affect_ooxml(
    tmp_path, monkeypatch
):
    """Turning legacy conversion off still reads DOCX files."""
    monkeypatch.setenv('DISABLE_LEGACY_OFFICE_CONVERSION', 'true')
    sample_docx = DocumentTestGenerator(str(tmp_path)).generate_sample_docx()

    result = await read_document(MockContext(), sample_docx, 'docx', 30)

    assert result.status == 'success', result.error_message


@pytest.mark.asyncio
async def test_read_document_unreadable_legacy_file(tmp_path):
    """A file that cannot be opened to check its format is an error response."""
    path = _ole2_file(tmp_path, 'memo.doc')
    with patch.object(server, '_is_ole2_file', side_effect=PermissionError('denied')):
        result = await read_document(MockContext(), path, 'doc', 30)

    assert result.status == 'error'
    assert result.error_message == f'Error reading Word document {path}: denied'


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
    assert conversions == [(str(Path(path).resolve()), 'docx')]


@pytest.mark.asyncio
async def test_read_document_passes_resolved_path_to_soffice(tmp_path, monkeypatch):
    """A relative path, even one starting with '-', reaches soffice as an absolute path."""
    _ole2_file(tmp_path, '-memo.doc')
    monkeypatch.chdir(tmp_path)
    paths = []

    def failing_soffice(file_path, temp_dir, target_format, timeout_seconds=None, cancel=None):
        paths.append(file_path)
        raise FileNotFoundError('DOCX file not found after soffice conversion')

    with (
        patch.object(server, '_find_soffice', return_value='/usr/bin/soffice'),
        patch.object(server, '_convert_with_soffice', side_effect=failing_soffice),
    ):
        await read_document(MockContext(), '-memo.doc', 'doc', 30)

    assert paths == [str((tmp_path / '-memo.doc').resolve())]


def test_convert_with_soffice_uses_a_throwaway_profile(tmp_path, monkeypatch):
    """Each conversion runs with its own user profile, which is removed afterwards."""
    source = str(tmp_path / 'deck.ppt')
    commands = []

    def popen(cmd, **kwargs):
        commands.append(cmd)
        (tmp_path / 'deck.pptx').write_bytes(b'converted')
        return MagicMock(returncode=0, communicate=MagicMock(return_value=(b'', b'')))

    monkeypatch.setattr(server, '_find_soffice', lambda: '/usr/bin/soffice')
    monkeypatch.setattr(server.subprocess, 'Popen', popen)

    for _ in range(2):
        _convert_with_soffice(source, str(tmp_path), 'pptx', timeout_seconds=30)

    profiles = []
    for cmd in commands:
        assert '--norestore' in cmd and '--nolockcheck' in cmd and '--headless' in cmd
        assert cmd[cmd.index('--convert-to') + 1 : cmd.index('--outdir')] == ['pptx', source]
        [profile_flag] = [arg for arg in cmd if arg.startswith('-env:UserInstallation=')]
        profiles.append(profile_flag.removeprefix('-env:UserInstallation='))
    assert profiles[0] != profiles[1]
    for uri in profiles:
        assert uri.startswith('file:')
        assert not Path(url2pathname(urlparse(uri).path)).exists()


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

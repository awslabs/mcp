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

import io
import os
import pytest
import shutil
import subprocess
import xml.etree.ElementTree as ET
from awslabs.document_loader_mcp_server import server
from awslabs.document_loader_mcp_server.server import (
    _OLE2_SIGNATURE,
    _convert_with_soffice,
    _find_soffice,
    _has_ole2_signature,
    _open_inside_base_directory,
    _supports_fd_relative_writes,
    extract_slides_as_images,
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


def _soffice_profile_dir(cmd):
    """The profile directory a soffice command line points at."""
    [profile_flag] = [arg for arg in cmd if arg.startswith('-env:UserInstallation=')]
    return Path(url2pathname(urlparse(profile_flag.removeprefix('-env:UserInstallation=')).path))


@pytest.mark.parametrize(
    'data,expected',
    [(_OLE2_SIGNATURE + b'\x00' * 8, True), (b'PK\x03\x04' + b'\x00' * 60, False), (b'', False)],
)
def test_has_ole2_signature(data, expected):
    """Only files that start with the OLE2 signature count as legacy binary Office files."""
    assert _has_ole2_signature(io.BytesIO(data)) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize('name,file_type', [('memo.doc', 'doc'), ('deck.ppt', 'ppt')])
async def test_read_document_leaves_renamed_ooxml_to_markitdown(tmp_path, name, file_type):
    """A .doc or .ppt that is really a ZIP-based OOXML file never reaches soffice."""
    path = tmp_path / name
    path.write_bytes(b'PK\x03\x04' + b'\x00' * 60)
    with (
        patch.object(server, '_find_soffice', return_value='/usr/bin/soffice'),
        patch.object(server, '_convert_with_soffice') as convert,
    ):
        await read_document(MockContext(), str(path), file_type, 30)

    convert.assert_not_called()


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
@pytest.mark.parametrize('value', ['1', 'true', 'YES', 'on'])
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


@pytest.mark.parametrize('value', ['', '0', 'false', 'No', 'off'])
def test_legacy_conversion_stays_on_for_false_values(monkeypatch, value):
    """Empty and false-like values leave legacy conversion on, without a warning."""
    monkeypatch.setenv('DISABLE_LEGACY_OFFICE_CONVERSION', value)
    with patch.object(server.logger, 'warning') as warning:
        assert server._legacy_office_conversion_disabled() is False
    warning.assert_not_called()


def test_legacy_conversion_unrecognized_value_disables_and_warns(monkeypatch):
    """A value that is neither true nor false turns conversion off and logs a warning."""
    monkeypatch.setenv('DISABLE_LEGACY_OFFICE_CONVERSION', 'disable')
    with patch.object(server.logger, 'warning') as warning:
        assert server._legacy_office_conversion_disabled() is True
    assert 'DISABLE_LEGACY_OFFICE_CONVERSION' in warning.call_args.args[0]


@pytest.mark.asyncio
async def test_extract_slides_ppt_respects_legacy_conversion_disabled(tmp_path, monkeypatch):
    """DISABLE_LEGACY_OFFICE_CONVERSION also keeps soffice away from .ppt slide extraction."""
    monkeypatch.setenv('DISABLE_LEGACY_OFFICE_CONVERSION', 'true')
    path = _ole2_file(tmp_path, 'deck.ppt')
    with (
        patch.object(server, '_find_soffice', return_value='/usr/bin/soffice'),
        patch.object(server, '_convert_with_soffice') as convert,
    ):
        result = await extract_slides_as_images(
            MockContext(), path, str(tmp_path / 'out'), 200, 30
        )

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
    with patch.object(
        server, '_open_inside_base_directory', side_effect=PermissionError('denied')
    ):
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
        conversions.append((file_path, Path(file_path).read_bytes(), target_format))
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
    [(converted_path, converted_bytes, target_format)] = conversions
    # soffice converts a private copy of the checked bytes, not the caller's file.
    assert Path(converted_path).name == 'input.doc'
    assert Path(converted_path).parent != tmp_path
    assert converted_bytes == Path(path).read_bytes()
    assert target_format == 'docx'


@pytest.mark.asyncio
async def test_read_document_gives_soffice_an_absolute_copy(tmp_path, monkeypatch):
    """A relative path starting with '-' still reaches soffice as an absolute path to a copy."""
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

    [soffice_path] = paths
    assert Path(soffice_path).is_absolute()
    assert Path(soffice_path).name == 'input.doc'


def test_open_inside_base_directory_refuses_paths_outside(tmp_path, monkeypatch):
    """The legacy read path checks the resolved path against DOCUMENT_BASE_DIR again."""
    base = tmp_path / 'base'
    base.mkdir()
    outside = _ole2_file(tmp_path, 'memo.doc')
    monkeypatch.setenv('DOCUMENT_BASE_DIR', str(base))

    with pytest.raises(PermissionError, match='outside allowed directory'):
        _open_inside_base_directory(outside)


@pytest.fixture(params=['fd', 'path'])
def open_mode(request):
    """Run each test with the no-follow directory walk and with the plain open fallback."""
    if request.param == 'fd':
        if not _supports_fd_relative_writes():
            pytest.skip('directory-relative no-follow opens not supported here')
        yield request.param
    else:
        with patch.object(server, '_supports_fd_relative_writes', return_value=False):
            yield request.param


def _run_after_check(action):
    """Patch the base directory check to run ``action`` right after it, before the open."""
    is_within = server._is_within_base_directory

    def check(resolved_path):
        allowed = is_within(resolved_path)
        action()
        return allowed

    return patch.object(server, '_is_within_base_directory', side_effect=check)


def _symlink_or_skip(target, link):
    try:
        os.symlink(target, link, target_is_directory=Path(target).is_dir())
    except (OSError, NotImplementedError):
        pytest.skip('creating symlinks is not permitted here')


def test_open_inside_base_directory_reads_nested_file(tmp_path, monkeypatch, open_mode):
    """A file in a subdirectory opens, also through a link that stays inside the base directory."""
    nested = tmp_path / 'a' / 'b'
    nested.mkdir(parents=True)
    (nested / 'memo.doc').write_bytes(b'content')
    monkeypatch.setenv('DOCUMENT_BASE_DIR', str(tmp_path))
    with _open_inside_base_directory(str(nested / 'memo.doc')) as source:
        assert source.read() == b'content'

    _symlink_or_skip(nested, tmp_path / 'alias')
    with _open_inside_base_directory(str(tmp_path / 'alias' / 'memo.doc')) as source:
        assert source.read() == b'content'


def test_open_inside_base_directory_refuses_file_swapped_before_open(
    tmp_path, monkeypatch, open_mode
):
    """A file replaced by a link between the check and the open is refused."""
    base = tmp_path / 'base'
    base.mkdir()
    memo = base / 'memo.doc'
    memo.write_bytes(b'checked')
    secret = tmp_path / 'secret.doc'
    secret.write_bytes(b'secret')
    _symlink_or_skip(secret, tmp_path / 'probe')
    monkeypatch.setenv('DOCUMENT_BASE_DIR', str(base))

    def swap():
        memo.unlink()
        memo.symlink_to(secret)

    with _run_after_check(swap), pytest.raises(PermissionError, match='file changed'):
        _open_inside_base_directory(str(memo))


def test_open_inside_base_directory_refuses_other_file_at_path(tmp_path, monkeypatch, open_mode):
    """A file replaced right after the open is refused, because the path is now another file."""
    memo = tmp_path / 'memo.doc'
    memo.write_bytes(b'opened')
    other = tmp_path / 'other.doc'
    other.write_bytes(b'other')
    monkeypatch.setenv('DOCUMENT_BASE_DIR', str(tmp_path))
    other_stat = os.lstat(other)

    with (
        patch.object(server.os, 'lstat', return_value=other_stat),
        pytest.raises(PermissionError, match='file changed'),
    ):
        _open_inside_base_directory(str(memo))


@pytest.mark.skipif(
    not _supports_fd_relative_writes(), reason='needs directory-relative no-follow opens'
)
def test_open_inside_base_directory_refuses_parent_swapped_before_open(tmp_path, monkeypatch):
    """A parent directory replaced by a link between the check and the open is refused."""
    base = tmp_path / 'base'
    parent = base / 'docs' / 'reports'
    parent.mkdir(parents=True)
    (parent / 'memo.doc').write_bytes(b'checked')
    outside = tmp_path / 'outside'
    (outside / 'reports').mkdir(parents=True)
    (outside / 'reports' / 'memo.doc').write_bytes(b'secret')
    monkeypatch.setenv('DOCUMENT_BASE_DIR', str(base))

    def swap():
        (base / 'docs').rename(base / 'moved')
        (base / 'docs').symlink_to(outside, target_is_directory=True)

    with _run_after_check(swap), pytest.raises(PermissionError, match='file changed'):
        _open_inside_base_directory(str(parent / 'memo.doc'))


@pytest.mark.skipif(
    not (hasattr(os, 'mkfifo') and _supports_fd_relative_writes()), reason='needs POSIX FIFOs'
)
def test_open_inside_base_directory_refuses_fifo(tmp_path, monkeypatch):
    """A FIFO in place of the file is refused instead of blocking the open."""
    fifo = tmp_path / 'memo.doc'
    os.mkfifo(fifo)
    monkeypatch.setenv('DOCUMENT_BASE_DIR', str(tmp_path))

    with pytest.raises(PermissionError, match='not a regular file'):
        _open_inside_base_directory(str(fifo))


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['deck.pptx', '-deck.ppt'])
async def test_extract_slides_gives_soffice_a_copy(tmp_path, name):
    """extract_slides_as_images converts a private copy, never the caller's path."""
    deck = tmp_path / name
    deck.write_bytes(b'deck bytes')
    copies = []

    def failing_soffice(file_path, temp_dir, target_format, timeout_seconds=None, cancel=None):
        copies.append((Path(file_path), Path(file_path).read_bytes()))
        raise FileNotFoundError('PDF file not found after soffice conversion')

    with (
        patch.object(server, '_find_soffice', return_value='/usr/bin/soffice'),
        patch.object(server, '_convert_with_soffice', side_effect=failing_soffice),
    ):
        result = await extract_slides_as_images(
            MockContext(), str(deck), str(tmp_path / 'out'), 200, 30
        )

    assert result.status == 'error'
    [(copy, copied_bytes)] = copies
    assert copy.name == f'input{deck.suffix}'
    assert copy.parent != tmp_path
    assert copied_bytes == b'deck bytes'
    assert not copy.exists()


@pytest.mark.asyncio
async def test_read_document_refuses_link_swapped_in_after_validation(tmp_path, monkeypatch):
    """A file replaced by a link to outside the base directory after validation is not converted."""
    base = tmp_path / 'base'
    base.mkdir()
    secret = _ole2_file(tmp_path, 'secret.doc')
    link = base / 'memo.doc'
    try:
        os.symlink(secret, link)
    except (OSError, NotImplementedError):
        pytest.skip('creating symlinks is not permitted here')
    monkeypatch.setenv('DOCUMENT_BASE_DIR', str(base))

    with (
        # validate_file_path ran while memo.doc was still a regular file.
        patch.object(server, 'validate_file_path', return_value=None),
        patch.object(server, '_find_soffice', return_value='/usr/bin/soffice'),
        patch.object(server, '_convert_with_soffice') as convert,
    ):
        result = await read_document(MockContext(), str(link), 'doc', 30)

    assert result.status == 'error'
    assert 'outside allowed directory' in result.error_message
    convert.assert_not_called()


@pytest.mark.asyncio
async def test_read_document_stops_copy_past_size_limit(tmp_path, monkeypatch):
    """A file that grew past MAX_FILE_SIZE_MB after validation is not copied whole."""
    path = _ole2_file(tmp_path, 'memo.doc')
    with (
        patch.object(server, 'validate_file_path', return_value=None),
        patch.object(server, '_get_max_file_size', return_value=100),
        patch.object(server, '_find_soffice', return_value='/usr/bin/soffice'),
        patch.object(server, '_convert_with_soffice') as convert,
    ):
        result = await read_document(MockContext(), path, 'doc', 30)

    assert result.status == 'error'
    assert 'size limit' in result.error_message
    convert.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'error,expected',
    [
        (
            subprocess.CalledProcessError(1, ['soffice', '--outdir', '/tmp/secret-dir']),
            'soffice could not convert the file (exit 1)',
        ),
        (
            subprocess.TimeoutExpired(['soffice', '--outdir', '/tmp/secret-dir'], 120),
            'soffice did not finish converting the file within 120 seconds',
        ),
    ],
)
async def test_soffice_failures_give_short_errors(tmp_path, error, expected):
    """Both tools leave the soffice command line out of the error for a failed conversion."""
    doc = _ole2_file(tmp_path, 'memo.doc')
    deck = tmp_path / 'deck.pptx'
    deck.write_bytes(b'not really a deck')
    with (
        patch.object(server, '_find_soffice', return_value='/usr/bin/soffice'),
        patch.object(server, '_convert_with_soffice', side_effect=error),
    ):
        read_result = await read_document(MockContext(), doc, 'doc', 30)
        slides_result = await extract_slides_as_images(
            MockContext(), str(deck), str(tmp_path / 'out'), 200, 30
        )

    for result in (read_result, slides_result):
        assert result.status == 'error'
        assert result.error_message.endswith(expected)
        assert 'secret-dir' not in result.error_message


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
        assert profile_flag.removeprefix('-env:UserInstallation=').startswith('file:')
        profiles.append(_soffice_profile_dir(cmd))
    assert profiles[0] != profiles[1]
    for profile in profiles:
        assert not profile.exists()


def test_convert_with_soffice_locks_down_the_profile(tmp_path, monkeypatch):
    """The profile has macros off and link updates blocked before soffice starts."""
    settings = {}

    def popen(cmd, **kwargs):
        xcu = _soffice_profile_dir(cmd) / 'user' / 'registrymodifications.xcu'
        oor = '{http://openoffice.org/2001/registry}'
        for item in ET.parse(xcu).getroot():
            prop = item.find('prop')
            settings[(item.get(f'{oor}path'), prop.get(f'{oor}name'))] = prop.find('value').text
        (tmp_path / 'memo.docx').write_bytes(b'converted')
        return MagicMock(returncode=0, communicate=MagicMock(return_value=(b'', b'')))

    monkeypatch.setattr(server, '_find_soffice', lambda: '/usr/bin/soffice')
    monkeypatch.setattr(server.subprocess, 'Popen', popen)

    _convert_with_soffice(str(tmp_path / 'memo.doc'), str(tmp_path), 'docx', timeout_seconds=30)

    scripting = '/org.openoffice.Office.Common/Security/Scripting'
    assert settings == {
        (scripting, 'DisableMacrosExecution'): 'true',
        (scripting, 'MacroSecurityLevel'): '3',
        (scripting, 'BlockUntrustedRefererLinks'): 'true',
        ('/org.openoffice.Office.Writer/Content/Update', 'Link'): '0',
    }


def test_convert_with_soffice_removes_profile_after_timeout(tmp_path, monkeypatch):
    """The throwaway profile is removed when soffice times out too."""
    commands = []

    def popen(cmd, **kwargs):
        commands.append(cmd)
        proc = MagicMock(returncode=None)
        proc.communicate.side_effect = subprocess.TimeoutExpired(cmd, 1)
        return proc

    monkeypatch.setattr(server, '_find_soffice', lambda: '/usr/bin/soffice')
    monkeypatch.setattr(server.subprocess, 'Popen', popen)
    monkeypatch.setattr(server, '_kill_process_tree', lambda proc: None)

    with pytest.raises(subprocess.TimeoutExpired):
        _convert_with_soffice(str(tmp_path / 'deck.ppt'), str(tmp_path), 'pptx', timeout_seconds=1)

    [cmd] = commands
    assert not _soffice_profile_dir(cmd).exists()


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

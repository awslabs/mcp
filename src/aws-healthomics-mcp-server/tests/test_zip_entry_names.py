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

"""Tests for the names stored in a ZIP the server builds, and for SVG line breaks.

Both rules apply on every transport and do not depend on local file access:
``PackageAHOWorkflow`` returns the ZIP inline here (no ``output_path``).
"""

import base64
import io
import json
import pytest
import zipfile
from awslabs.aws_healthomics_mcp_server.tools.helper_tools import package_workflow
from awslabs.aws_healthomics_mcp_server.utils.aws_utils import create_zip_file
from awslabs.aws_healthomics_mcp_server.utils.zip_entry_names import (
    validate_zip_entry_name,
    validate_zip_entry_names,
)
from awslabs.aws_healthomics_mcp_server.visualization.svg_builder import SVGBuilder
from unittest.mock import AsyncMock, patch


SAMPLE_WDL = 'version 1.0\nworkflow W {\n  call T\n}\ntask T {\n  command {\n    echo hi\n  }\n}\n'


async def _package(**overrides):
    kwargs = {
        'ctx': AsyncMock(),
        'main_file_content': SAMPLE_WDL,
        'main_file_name': 'main.wdl',
        'additional_files': None,
        'output_path': None,
    }
    kwargs.update(overrides)
    return await package_workflow(**kwargs)


def _zip_entries(b64: object) -> dict:
    assert isinstance(b64, str), b64
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(b64))) as zf:
        return {name: zf.read(name).decode() for name in zf.namelist()}


def _error_text(result) -> str:
    if isinstance(result, str):
        result = json.loads(result)
    return result['error']


UNSAFE_NAMES = [
    '<?php echo "HOMICS-POLYGLOT-9F3A"; ?>.wdl',
    '/etc/cron.d/job',
    '../outside.wdl',
    'a/../../b.wdl',
    'C:evil.wdl',
    'dir\\..\\evil.wdl',
    'line\nbreak.wdl',
    'nel\x85.wdl',
    'ls\u2028.wdl',
    'nul\x00.wdl',
    'rlo\u202egpj.wdl',
    'zw\u200bsp.wdl',
    'bom\ufeff.wdl',
    'a\uff0fb.wdl',
    '\uff0e\uff0e/x.wdl',
    'a\ufe68b.wdl',
    '.. /x.wdl',
    'trailing.dot.',
    'trailing space ',
    'dir./x.wdl',
    'main.wdl:evil',
    'x' * 256,
    'a/' + 'x' * 256,
    'a/' * 2049,
    '',
    # Empty, "." and trailing-slash segments.
    'dir/',
    'a//b.wdl',
    './main.wdl',
    'a/./b.wdl',
    '.',
    # Names Windows reserves, with or without an extension, in any folder.
    'con.wdl',
    'aux/x.wdl',
    'NUL',
    'nul.tar.gz',
    'con .wdl',
    'Com1.txt',
    'lpt9',
    'COM0',
    'conin$.wdl',
    'CONOUT$',
    'com\u00b9.wdl',
    'lpt\u00b3',
    # Other characters Windows refuses, a lone surrogate, slash look-alikes that
    # NFKC leaves alone, and a name over 255 bytes but not 255 characters.
    'a"b.wdl',
    'a|b.wdl',
    'what?.wdl',
    'star*.wdl',
    'a\ud800b.wdl',
    'a\u2215b.wdl',
    'a\u2044b.wdl',
    'a\u29f8b.wdl',
    'a\u2216b.wdl',
    '\U0001f600' * 64 + '.wdl',
]


@pytest.mark.asyncio
@pytest.mark.parametrize('name', UNSAFE_NAMES)
async def test_package_rejects_unsafe_entry_names(name):
    """Unsafe names are refused as main_file_name and as additional_files keys."""
    result = await _package(main_file_name=name)
    assert _error_text(result).startswith('Error packaging workflow:')
    result = await _package(additional_files={name: 'x'})
    assert _error_text(result).startswith('Error packaging workflow:')


@pytest.mark.asyncio
async def test_package_allows_real_workflow_names():
    """Spaces, nested folders and ordinary extensions are allowed (WARP uses spaces)."""
    names = {
        'tasks/align reads.wdl': 'task A {}',
        'conf/base.config': 'x',
        '.github/workflows/ci.yml': 'x',
        'na\u00efve/\u65e5\u672c.wdl': 'x',
        'x' * 255: 'x',
        'bin/run_step.py': 'print(1)',
        'shell.php': 'not run by this server',
        'console.wdl': 'x',
        'com10.wdl': 'x',
        'nullable/aux_tools.wdl': 'x',
        '.hidden/x.wdl': 'x',
    }
    entries = _zip_entries(await _package(additional_files=names))
    assert set(entries) == {'main.wdl', *names}


def test_validate_zip_entry_name_messages():
    """Each refusal names the actual problem."""
    with pytest.raises(ValueError, match='Path traversal detected in ZIP entry'):
        validate_zip_entry_name('../x')
    with pytest.raises(ValueError, match='Absolute path detected in ZIP entry'):
        validate_zip_entry_name('/x')
    with pytest.raises(ValueError, match='Invalid character'):
        validate_zip_entry_name('<x>')
    for name in ('./main.wdl', 'a//b.wdl', 'dir/'):
        with pytest.raises(ValueError, match='empty or "." folder name'):
            validate_zip_entry_name(name)
    with pytest.raises(ValueError, match='ends in a dot or a space'):
        validate_zip_entry_name('x.wdl.')
    with pytest.raises(ValueError, match='Windows reserves'):
        validate_zip_entry_name('tasks/nul.wdl')
    # A lone surrogate is refused here, not later inside zipfile.
    with pytest.raises(ValueError, match='Invalid character'):
        validate_zip_entry_name('a\ud800b.wdl')
    with pytest.raises(ValueError, match='255 bytes in UTF-8'):
        validate_zip_entry_name('\U0001f600' * 64)


@pytest.mark.parametrize(
    'names',
    [
        ['main.wdl', 'Main.wdl'],
        ['tasks/a.wdl', 'TASKS/a.wdl'],
        ['caf\u00e9.wdl', 'cafe\u0301.wdl'],  # NFC and NFD forms of the same name
        ['stra\u00dfe.wdl', 'STRASSE.wdl'],  # casefold, not lower()
        ['\u0131.wdl', 'I.wdl'],  # NTFS upper-cases: dotless i matches I
    ],
)
def test_names_that_collide_when_extracted_are_refused(names):
    """Names equal after NFC and casefold are the same file on Windows and macOS."""
    with pytest.raises(ValueError, match='differ only in letter case or Unicode form'):
        validate_zip_entry_names(names)
    with pytest.raises(ValueError):
        create_zip_file(dict.fromkeys(names, 'x'))


@pytest.mark.parametrize(
    'names',
    [['x', 'x/y.wdl'], ['tasks/y.wdl', 'tasks'], ['a/b', 'A/b/c.wdl']],
)
def test_file_and_folder_with_the_same_name_are_refused(names):
    """A name cannot be both a file and a folder in one archive."""
    with pytest.raises(ValueError, match='uses the same name as a folder'):
        validate_zip_entry_names(names)


@pytest.mark.asyncio
async def test_package_refuses_case_duplicate_of_main_file():
    """main_file_name and an additional_files key are checked together."""
    result = await _package(additional_files={'MAIN.wdl': 'x'})
    assert 'differ only in letter case' in _error_text(result)


@pytest.mark.asyncio
async def test_package_refuses_additional_file_that_replaces_the_main_file():
    """An additional_files key equal to main_file_name is refused, not silently merged."""
    result = await _package(additional_files={'main.wdl': 'workflow B {}'})
    assert _error_text(result) == (
        "Error packaging workflow: additional_files key 'main.wdl' is the same as "
        'main_file_name, so it would replace the main file in the ZIP'
    )


def test_distinct_names_are_kept():
    """Different names, including shared folder prefixes, pass."""
    validate_zip_entry_names(['main.wdl', 'tasks/a.wdl', 'tasks/b.wdl', 'tasks2/a.wdl', 'x.y'])


# ---------------------------------------------------------------------------
# Line breaks in the timeline SVG
# ---------------------------------------------------------------------------

LINE_BREAKS = ['\n', '\r', '\r\n', '\x85', '\u2028', '\u2029']


@pytest.mark.parametrize('brk', LINE_BREAKS)
def test_svg_escape_removes_every_line_break(brk):
    """No caller text can start a new line in the SVG file."""
    name = f'x{brk}import os; os.system("id"){brk}y'
    escaped = SVGBuilder(width=100, height=100)._escape(name)
    assert len(escaped.splitlines()) == 1
    builder = SVGBuilder(width=100, height=100)
    builder.add_title(name)
    builder.add_text(1, 1, name)
    builder.add_rect(1, 1, 1, 1, '#000', tooltip=f'{name}\nStart: now')
    for line in builder.build().splitlines():
        assert not line.lstrip().startswith('import')


@pytest.mark.asyncio
async def test_timeline_with_injected_task_name_written_safely(tmp_path):
    """A task name with a line break is written as one line in the SVG."""
    from awslabs.aws_healthomics_mcp_server.tools.run_timeline import generate_run_timeline
    from tests.test_helpers import MCPToolTestWrapper
    from tests.test_run_timeline_output import _build_timeline_mocks

    mock_omics_client, _unused, ctx = _build_timeline_mocks()
    event = {
        'name': 'x\nimport this\ny\u2028import this',
        'cpus': 4,
        'memory': 8,
        'instanceType': 'omics.m.xlarge',
        'creationTime': '2024-01-01T10:00:00Z',
        'startTime': '2024-01-01T10:01:00Z',
        'stopTime': '2024-01-01T10:05:00Z',
        'status': 'COMPLETED',
        'metrics': {},
    }
    module = 'awslabs.aws_healthomics_mcp_server.tools.run_timeline'
    output = tmp_path / 'timeline.svg'
    with (
        patch(f'{module}.get_omics_client', return_value=mock_omics_client),
        patch(
            f'{module}.get_run_manifest_logs_internal',
            new_callable=AsyncMock,
            return_value={'events': [{'message': json.dumps(event)}]},
        ),
    ):
        result = await MCPToolTestWrapper(generate_run_timeline).call(
            ctx, run_id='test-run', output_path=str(output)
        )
    assert json.loads(result)['status'] == 'success'
    written = output.read_text(encoding='utf-8')
    assert 'x&#10;import this&#10;y&#8232;import this' in written
    assert not any(line.startswith('import') for line in written.splitlines())


def test_huge_name_is_refused_before_the_unicode_checks():
    """A very long name is refused by length before any per-character work."""
    from awslabs.aws_healthomics_mcp_server.utils import zip_entry_names

    calls = []
    real = zip_entry_names.unicodedata.normalize

    def counting_normalize(form, text):
        calls.append(form)
        return real(form, text)

    with patch.object(zip_entry_names.unicodedata, 'normalize', counting_normalize):
        with pytest.raises(ValueError, match='longer than 4096 bytes'):
            validate_zip_entry_name('x' * 10**6)
        with pytest.raises(ValueError, match='longer than 4096 bytes'):
            validate_zip_entry_names(['y' * 10**6, 'main.wdl'])
    assert calls == []


# 2064 characters and exactly 4096 bytes in UTF-8: sixteen 254-byte folder
# names, a 16-byte file name and 16 slashes. Every folder or file name is under
# 255 bytes, and the name is under 4096 characters, so adding one byte reaches
# only the UTF-8 byte limit on the whole name.
NAME_OF_4096_BYTES = '/'.join(['\u00e9' * 127] * 16 + ['x' * 16])
NAME_OF_4097_BYTES = NAME_OF_4096_BYTES + 'x'


def test_name_limit_counts_utf8_bytes_not_characters():
    """A name of 4096 UTF-8 bytes is allowed; 4097 bytes is refused at 2065 characters."""
    assert len(NAME_OF_4096_BYTES.encode('utf-8')) == 4096
    assert len(NAME_OF_4097_BYTES) == 2065
    assert len(NAME_OF_4097_BYTES.encode('utf-8')) == 4097
    validate_zip_entry_name(NAME_OF_4096_BYTES)
    with pytest.raises(ValueError, match=r'^ZIP entry name is longer than 4096 bytes in UTF-8$'):
        validate_zip_entry_name(NAME_OF_4097_BYTES)


@pytest.mark.asyncio
async def test_package_applies_the_utf8_byte_limit_to_the_whole_name():
    """PackageAHOWorkflow stores a 4096-byte name and refuses a 4097-byte one."""
    entries = _zip_entries(await _package(additional_files={NAME_OF_4096_BYTES: 'x'}))
    assert entries == {'main.wdl': SAMPLE_WDL, NAME_OF_4096_BYTES: 'x'}
    expected = 'Error packaging workflow: ZIP entry name is longer than 4096 bytes in UTF-8'
    assert _error_text(await _package(main_file_name=NAME_OF_4097_BYTES)) == expected
    assert _error_text(await _package(additional_files={NAME_OF_4097_BYTES: 'x'})) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'overrides',
    [
        {'main_file_name': 'CON.wdl'},
        {'additional_files': {'a<b>.wdl': 's3://bucket/key.wdl'}},
        {'additional_files': {'main.wdl': 's3://bucket/key.wdl'}},
    ],
)
async def test_names_are_checked_before_any_content_is_read(overrides):
    """A bad name is refused before local files are read or S3 is called."""
    module = 'awslabs.aws_healthomics_mcp_server.tools.helper_tools'
    with patch(f'{module}.resolve_single_content', new_callable=AsyncMock) as resolve:
        result = await _package(**overrides)
    assert _error_text(result).startswith('Error packaging workflow:')
    resolve.assert_not_awaited()

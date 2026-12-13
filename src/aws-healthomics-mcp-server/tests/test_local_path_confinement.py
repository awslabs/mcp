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

"""Tests that stdio local paths stay inside the allowed folders.

Over stdio the caller is the local user's agent, which a prompt injection can
steer, so tool arguments may name local paths only inside the allowed folders.
These tests cover the read, write and ZIP-name cases, check the SVG line-break
escape, and check that every server-side file write and read goes through the
shared guard.

Layout used by most tests: ``workdir`` is the only allowed folder; ``outside``
holds a dummy canary file the server must never read (it is not a real secret).
"""

import ast
import asyncio
import base64
import io
import json
import os
import pathlib
import pytest
import threading
import zipfile
from awslabs.aws_healthomics_mcp_server import consts
from awslabs.aws_healthomics_mcp_server.tools import workflow_linting
from awslabs.aws_healthomics_mcp_server.tools.helper_tools import package_workflow
from awslabs.aws_healthomics_mcp_server.utils import local_file_access, path_utils
from awslabs.aws_healthomics_mcp_server.utils.aws_utils import create_zip_file
from awslabs.aws_healthomics_mcp_server.utils.content_resolver import (
    ContentInputType,
    _read_local_directory,
    _read_local_file,
    detect_content_input_type,
    resolve_bundle_content,
    resolve_single_content,
)
from awslabs.aws_healthomics_mcp_server.utils.local_file_access import (
    LocalFileAccessDisabledError,
    LocalPathNotAllowedError,
    NetworkLocalPathError,
    RelativeLocalPathError,
    configure_local_file_access,
)
from awslabs.aws_healthomics_mcp_server.utils.path_utils import (
    is_network_path_form,
    resolve_allowed_path,
    write_svg_to_local,
    write_zip_to_local,
)
from awslabs.aws_healthomics_mcp_server.utils.validation_utils import validate_readme_input
from unittest.mock import AsyncMock, MagicMock, patch


CANARY = 'HOMICS-READ-CANARY-9F3A'  # dummy marker, not a secret
SAMPLE_WDL = 'version 1.0\nworkflow W {\n  call T\n}\ntask T {\n  command {\n    echo hi\n  }\n}\n'
PACKAGE_ROOT = pathlib.Path(local_file_access.__file__).resolve().parents[1]


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    """Create ``workdir`` (the only allowed folder) and ``outside`` with a canary."""
    workdir = tmp_path / 'workdir'
    outside = tmp_path / 'outside'
    workdir.mkdir()
    outside.mkdir()
    (outside / 'credentials').write_text(f'[default]\nmarker = {CANARY}\n')
    (outside / 'canary_rel.wdl').write_text(CANARY)
    (outside / 'canary_rel').write_text(CANARY)
    (workdir / 'main.wdl').write_text(SAMPLE_WDL)
    monkeypatch.setattr(local_file_access, '_allowed_dirs', (workdir.resolve(),))
    monkeypatch.setattr(local_file_access, '_allowed_dir_aliases', (workdir,))
    # As if workdir were listed in HEALTHOMICS_ALLOWED_LOCAL_DIRS.
    monkeypatch.setattr(local_file_access, '_relative_paths_allowed', True)
    monkeypatch.setattr(local_file_access, '_unrestricted', False)
    return workdir, outside


@pytest.fixture
def default_folder(tmp_path, monkeypatch):
    """Configure stdio with no settings, so only the default folder is allowed."""
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.delenv(consts.LOCAL_FILE_ACCESS_ENV, raising=False)
    monkeypatch.delenv(consts.ALLOWED_LOCAL_DIRS_ENV, raising=False)
    configure_local_file_access('stdio')
    return home / '.aws-healthomics-mcp' / 'workdir'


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


# ---------------------------------------------------------------------------
# Configuration: default folder, allowlist, modes, network gate
# ---------------------------------------------------------------------------


def test_default_folder_is_dedicated_not_cwd(tmp_path, monkeypatch):
    """With no settings the only allowed folder is ~/.aws-healthomics-mcp/workdir."""
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.delenv(consts.LOCAL_FILE_ACCESS_ENV, raising=False)
    monkeypatch.delenv(consts.ALLOWED_LOCAL_DIRS_ENV, raising=False)
    monkeypatch.chdir('/')
    configure_local_file_access('stdio')
    expected = (home / '.aws-healthomics-mcp' / 'workdir').resolve()
    assert local_file_access.get_allowed_local_dirs() == (expected,)
    assert not local_file_access.is_local_file_access_unrestricted()
    # The working directory (/ here) is not allowed.
    with pytest.raises(LocalPathNotAllowedError):
        resolve_allowed_path('/etc/hostname')
    assert resolve_allowed_path(str(expected / 'main.wdl')) == expected / 'main.wdl'
    # With only the default folder, a relative path is refused and the error asks
    # for an absolute path inside the folder.
    with pytest.raises(RelativeLocalPathError) as excinfo:
        resolve_allowed_path('main.wdl')
    assert str(excinfo.value) == consts.ERROR_LOCAL_PATH_RELATIVE.format(expected)
    # Configuring creates nothing on disk.
    assert not expected.exists()


def test_allowlist_setting(tmp_path, monkeypatch):
    """HEALTHOMICS_ALLOWED_LOCAL_DIRS lists folders; relative entries are ignored."""
    first, second = tmp_path / 'a', tmp_path / 'b'
    first.mkdir()
    second.mkdir()
    home = tmp_path / 'home'
    (home / 'wf').mkdir(parents=True)
    monkeypatch.setenv('HOME', str(home))
    value = os.pathsep.join([str(first), 'relative/dir', '', str(second), '~/wf'])
    monkeypatch.setenv(consts.ALLOWED_LOCAL_DIRS_ENV, value)
    monkeypatch.delenv(consts.LOCAL_FILE_ACCESS_ENV, raising=False)
    configure_local_file_access('stdio')
    assert local_file_access.get_allowed_local_dirs() == (
        first.resolve(),
        second.resolve(),
        (home / 'wf').resolve(),
    )
    assert resolve_allowed_path(str(second / 'x.wdl')) == second.resolve() / 'x.wdl'
    assert resolve_allowed_path('x.wdl') == first.resolve() / 'x.wdl'
    with pytest.raises(LocalPathNotAllowedError):
        resolve_allowed_path(str(tmp_path / 'x.wdl'))


def test_no_access_mode(monkeypatch):
    """no-access refuses every local path with its own message."""
    monkeypatch.setenv(consts.LOCAL_FILE_ACCESS_ENV, 'no-access')
    configure_local_file_access('stdio')
    assert local_file_access.get_allowed_local_dirs() == ()
    with pytest.raises(LocalPathNotAllowedError) as excinfo:
        resolve_allowed_path('main.wdl')
    assert str(excinfo.value) == consts.ERROR_LOCAL_FILE_ACCESS_OFF


def test_unrestricted_mode_restores_old_behavior(tmp_path, monkeypatch):
    """Unrestricted mode turns the folder check off; relative paths use the cwd again."""
    monkeypatch.setenv(consts.LOCAL_FILE_ACCESS_ENV, 'Unrestricted')
    monkeypatch.chdir(tmp_path)
    configure_local_file_access('stdio')
    assert local_file_access.is_local_file_access_unrestricted()
    assert resolve_allowed_path('/etc/hostname') == pathlib.Path('/etc/hostname').resolve()
    assert resolve_allowed_path('main.wdl') == tmp_path.resolve() / 'main.wdl'
    # Traversal and null bytes are still refused.
    with pytest.raises(ValueError, match='traversal'):
        resolve_allowed_path('../x')


@pytest.mark.parametrize('typo', ['no_access', 'unrestriced', 'true', 'off'])
def test_unknown_mode_fails_closed_and_says_why(tmp_path, monkeypatch, typo):
    """A typo in the mode refuses every local path, naming the bad value."""
    monkeypatch.setenv(consts.LOCAL_FILE_ACCESS_ENV, typo)
    monkeypatch.setenv(consts.ALLOWED_LOCAL_DIRS_ENV, str(tmp_path))
    configure_local_file_access('stdio')
    assert not local_file_access.is_local_file_access_unrestricted()
    assert local_file_access.get_allowed_local_dirs() == ()
    with pytest.raises(LocalPathNotAllowedError) as excinfo:
        resolve_allowed_path(str(tmp_path / 'main.wdl'))
    assert str(excinfo.value) == consts.ERROR_LOCAL_FILE_ACCESS_BAD_MODE.format(typo)
    assert repr(typo) in str(excinfo.value)
    # Reconfiguring with a valid value clears the error.
    monkeypatch.setenv(consts.LOCAL_FILE_ACCESS_ENV, 'workdir')
    configure_local_file_access('stdio')
    assert resolve_allowed_path(str(tmp_path / 'main.wdl')) == tmp_path.resolve() / 'main.wdl'


@pytest.mark.parametrize('transport', ['streamable-http', 'sse'])
def test_network_gate_unchanged_even_if_unrestricted(monkeypatch, transport):
    """Network transports stay disabled whatever the local settings say."""
    monkeypatch.setenv(consts.LOCAL_FILE_ACCESS_ENV, 'unrestricted')
    configure_local_file_access(transport)
    assert not local_file_access.is_local_file_access_allowed()
    assert not local_file_access.is_local_file_access_unrestricted()
    with pytest.raises(LocalFileAccessDisabledError) as excinfo:
        resolve_allowed_path('/tmp/x.zip')
    assert str(excinfo.value) == consts.ERROR_LOCAL_FILE_ACCESS_DISABLED
    assert not isinstance(excinfo.value, LocalPathNotAllowedError)


def test_error_message_names_folders_not_the_path(dirs):
    """The refusal says where files may go and how to allow more, not the path asked for."""
    workdir, outside = dirs
    with pytest.raises(LocalPathNotAllowedError) as excinfo:
        resolve_allowed_path(str(outside / 'credentials'))
    message = str(excinfo.value)
    assert message == consts.ERROR_LOCAL_PATH_NOT_ALLOWED.format(workdir.resolve())
    assert str(outside) not in message
    assert consts.ALLOWED_LOCAL_DIRS_ENV in message
    # The tool error does not tell the agent how to turn the check off.
    assert consts.LOCAL_FILE_ACCESS_ENV not in message
    assert consts.LOCAL_FILE_ACCESS_UNRESTRICTED not in message


@pytest.mark.asyncio
async def test_refused_relative_name_is_never_packaged_as_text(default_folder):
    """With only the default folder, a relative name is refused, not used as text."""
    (default_folder).mkdir(parents=True)
    (default_folder / 'main.wdl').write_text(SAMPLE_WDL)
    result = await _package(main_file_content='main.wdl')
    assert isinstance(result, dict), result
    assert _error_text(result) == (
        'Error resolving main file content: '
        + consts.ERROR_LOCAL_PATH_RELATIVE.format(default_folder.resolve())
    )
    result = await _package(additional_files={'tasks/a.wdl': 'tasks/a.wdl'})
    assert 'Relative local paths are not accepted' in _error_text(result)
    result = await _package(output_path='out.zip')
    assert 'Relative local paths are not accepted' in _error_text(result)
    assert detect_content_input_type('main.wdl') == ContentInputType.LOCAL_FILE
    # Plain inline text with no path shape stays inline.
    assert detect_content_input_type('hello world') == ContentInputType.INLINE_CONTENT
    # An absolute path inside the folder works.
    entries = _zip_entries(await _package(main_file_content=str(default_folder / 'main.wdl')))
    assert entries == {'main.wdl': SAMPLE_WDL}


# With only the default folder: values refused as relative paths, and realistic
# one-line inline content that must stay inline.
REFUSED_RELATIVE = [
    'main.wdl',
    'scripts/helper.py',
    'nextflow.config',
    'conf/base.config',
    'bin/run.sh',
    'tasks/align',
    'a.b',
]
STAYS_INLINE = [
    'version 1.0',
    '{"a": 1}',
    'key: value',
    'UEsDBBQAAAAIAA==',
    'abcd/efg+hij=',
    'workflow main {}',
    'hello world',
    '1.0',
    'README',
    'x',
    'print(1)',
]


@pytest.mark.asyncio
@pytest.mark.parametrize('value', REFUSED_RELATIVE)
async def test_relative_file_looking_values_are_refused(default_folder, value):
    """A relative value with "/" or a file name ending is refused, never packaged as text."""
    assert detect_content_input_type(value) == ContentInputType.LOCAL_FILE
    result = await _package(additional_files={'f.txt': value})
    assert 'Relative local paths are not accepted' in _error_text(result)


@pytest.mark.asyncio
@pytest.mark.parametrize('value', STAYS_INLINE)
async def test_one_line_inline_content_stays_inline(default_folder, value):
    """Ordinary one-line inline content is still packaged as content."""
    assert detect_content_input_type(value) == ContentInputType.INLINE_CONTENT
    entries = _zip_entries(await _package(additional_files={'f.txt': value}))
    assert entries['f.txt'] == value


@pytest.mark.asyncio
async def test_traversal_values_that_look_like_paths_are_refused(default_folder):
    """A ".." value that looks like a file path is an error, not inline text."""
    for value in (
        f'{default_folder}/../../x/main.wdl',
        '../x/main.wdl',
        '../x/helper.py',
        'sub/../x.py',
        '../x',
    ):
        assert detect_content_input_type(value) == ContentInputType.LOCAL_FILE
        result = await _package(main_file_content=value)
        assert _error_text(result) == (
            'Error resolving main file content: Path contains traversal sequences'
        )
    with pytest.raises(ValueError, match='Path contains traversal sequences'):
        await validate_readme_input(AsyncMock(), '../x/README.md')


@pytest.mark.asyncio
@pytest.mark.parametrize('value', ['../x/helper.py', 'sub/../x.py', '../x'])
async def test_traversal_values_are_refused_with_listed_folders(dirs, value):
    """The ".." rule is the same with HEALTHOMICS_ALLOWED_LOCAL_DIRS set."""
    result = await _package(additional_files={'f.txt': value})
    assert 'Path contains traversal sequences' in _error_text(result)


@pytest.mark.asyncio
@pytest.mark.parametrize('value', ['scripts/helper.py', 'bin/run', 'a.b'])
async def test_missing_file_looking_value_is_not_found_with_listed_folders(dirs, value):
    """With listed folders, a missing file-looking value is "File not found".

    With only the default folder the same values are refused, so both modes use one rule.
    """
    assert detect_content_input_type(value) == ContentInputType.LOCAL_FILE
    result = await _package(additional_files={'f.txt': value})
    assert 'File not found' in _error_text(result)


@pytest.mark.asyncio
@pytest.mark.parametrize('value', STAYS_INLINE)
async def test_one_line_inline_content_stays_inline_with_listed_folders(dirs, value):
    """Inline content stays inline with HEALTHOMICS_ALLOWED_LOCAL_DIRS set too."""
    assert detect_content_input_type(value) == ContentInputType.INLINE_CONTENT


@pytest.mark.asyncio
async def test_missing_config_is_not_found_with_listed_folders(dirs):
    """With HEALTHOMICS_ALLOWED_LOCAL_DIRS set, a missing nextflow.config is an error."""
    assert detect_content_input_type('nextflow.config') == ContentInputType.LOCAL_FILE
    result = await _package(additional_files={'nextflow.config': 'nextflow.config'})
    assert 'File not found' in _error_text(result)


@pytest.mark.asyncio
async def test_relative_readme_refused_with_default_folder(default_folder):
    """A relative README path is refused too, not used as the README text."""
    with pytest.raises(RelativeLocalPathError):
        await validate_readme_input(AsyncMock(), 'README.md')


@pytest.mark.asyncio
async def test_resolved_path_is_logged(dirs):
    """The log names the file actually read, not only the value given."""
    workdir, _ = dirs
    with patch('awslabs.aws_healthomics_mcp_server.utils.content_resolver.logger') as mock_logger:
        await resolve_single_content('main.wdl', mode='text')
    messages = [call.args[0] for call in mock_logger.info.call_args_list]
    assert f'Reading local file: {workdir.resolve() / "main.wdl"}' in messages


# ---------------------------------------------------------------------------
# Network (UNC) paths and symlinked allowed folders
# ---------------------------------------------------------------------------

NETWORK_FORMS = [
    '\\\\host\\share\\x.wdl',
    '//host/share/x.wdl',
    '\\/host/share/x.wdl',
    '/\\host\\share\\x.wdl',
    '\\\\?\\C:\\x.wdl',
    '\\\\.\\pipe\\x',
    '//',
]


@pytest.mark.parametrize('value', NETWORK_FORMS)
def test_network_path_form_is_a_pure_text_check(value):
    """Two leading slashes or backslashes, in any mix, are a network path form."""
    assert is_network_path_form(value)


@pytest.mark.parametrize('value', ['/x', '\\x', 'a//b', 'x\\\\y', 'C:\\x', '', '/'])
def test_ordinary_paths_are_not_network_forms(value):
    """One leading separator, or separators later in the value, are not network forms."""
    assert not is_network_path_form(value)


@pytest.mark.parametrize('unrestricted', [False, True])
@pytest.mark.parametrize('value', NETWORK_FORMS)
def test_network_paths_refused_before_resolve(dirs, monkeypatch, value, unrestricted):
    """A UNC value is refused before Path.resolve() could open the share, in every mode."""
    monkeypatch.setattr(local_file_access, '_unrestricted', unrestricted)
    with patch.object(pathlib.Path, 'resolve', side_effect=AssertionError('resolved')) as res:
        with pytest.raises(NetworkLocalPathError) as excinfo:
            resolve_allowed_path(value)
        res.assert_not_called()
    assert str(excinfo.value) == consts.ERROR_LOCAL_PATH_NETWORK
    assert 'host' not in str(excinfo.value)


@pytest.mark.asyncio
async def test_base64_starting_with_two_slashes_stays_inline(dirs):
    """Inline base64 such as '//8=' is not mistaken for a network path."""
    resolved = await resolve_single_content('//8=', mode='binary')
    assert resolved.input_type == ContentInputType.INLINE_CONTENT
    assert resolved.content == base64.b64decode('//8=')


def test_outside_path_is_not_resolved(dirs):
    """An absolute path outside the folders, as written, is refused before resolve()."""
    _, outside = dirs
    with patch.object(pathlib.Path, 'resolve', side_effect=AssertionError('resolved')) as res:
        with pytest.raises(LocalPathNotAllowedError):
            resolve_allowed_path(str(outside / 'credentials'))
        res.assert_not_called()


def test_symlinked_allowed_folder_accepts_both_spellings(tmp_path, monkeypatch):
    """A folder reached through a symlinked parent (a symlinked home) still works."""
    real_home = tmp_path / 'local' / 'home' / 'me'
    workdir = real_home / '.aws-healthomics-mcp' / 'workdir'
    workdir.mkdir(parents=True)
    (workdir / 'main.wdl').write_text(SAMPLE_WDL)
    link_home = tmp_path / 'home-me'
    link_home.symlink_to(real_home, target_is_directory=True)
    monkeypatch.setenv('HOME', str(link_home))
    monkeypatch.delenv(consts.LOCAL_FILE_ACCESS_ENV, raising=False)
    monkeypatch.delenv(consts.ALLOWED_LOCAL_DIRS_ENV, raising=False)
    configure_local_file_access('stdio')
    assert local_file_access.get_allowed_local_dirs() == (workdir.resolve(),)
    via_link = link_home / '.aws-healthomics-mcp' / 'workdir' / 'main.wdl'
    assert resolve_allowed_path(str(via_link)) == workdir.resolve() / 'main.wdl'
    assert resolve_allowed_path(str(workdir / 'main.wdl')) == workdir.resolve() / 'main.wdl'
    # The same folder listed explicitly through the link also works.
    monkeypatch.setenv(consts.ALLOWED_LOCAL_DIRS_ENV, str(link_home / '.aws-healthomics-mcp'))
    configure_local_file_access('stdio')
    assert resolve_allowed_path(str(via_link)) == workdir.resolve() / 'main.wdl'
    assert resolve_allowed_path('workdir/main.wdl') == workdir.resolve() / 'main.wdl'


# ---------------------------------------------------------------------------
# Allowed-folder settings: root refused, home warned, private folder creation
# ---------------------------------------------------------------------------


def test_root_is_not_an_allowed_folder(tmp_path, monkeypatch):
    """'/' in HEALTHOMICS_ALLOWED_LOCAL_DIRS is dropped; alone it allows nothing."""
    monkeypatch.delenv(consts.LOCAL_FILE_ACCESS_ENV, raising=False)
    monkeypatch.setenv(consts.ALLOWED_LOCAL_DIRS_ENV, '/')
    configure_local_file_access('stdio')
    assert local_file_access.get_allowed_local_dirs() == ()
    with pytest.raises(LocalPathNotAllowedError) as excinfo:
        resolve_allowed_path('/etc/hostname')
    assert str(excinfo.value) == consts.ERROR_LOCAL_FILE_ACCESS_OFF
    monkeypatch.setenv(consts.ALLOWED_LOCAL_DIRS_ENV, os.pathsep.join(['/', str(tmp_path)]))
    configure_local_file_access('stdio')
    assert local_file_access.get_allowed_local_dirs() == (tmp_path.resolve(),)


def test_home_folder_as_allowed_folder_logs_a_warning(tmp_path, monkeypatch):
    """Allowing the whole home folder works but is logged."""
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv(consts.LOCAL_FILE_ACCESS_ENV, raising=False)
    monkeypatch.setenv(consts.ALLOWED_LOCAL_DIRS_ENV, '~')
    with patch.object(local_file_access, 'logger') as mock_logger:
        configure_local_file_access('stdio')
    assert local_file_access.get_allowed_local_dirs() == (tmp_path.resolve(),)
    warnings = ' '.join(call.args[0] for call in mock_logger.warning.call_args_list)
    assert 'home folder' in warnings


def test_parent_of_home_as_allowed_folder_logs_a_warning(tmp_path, monkeypatch):
    """A folder that contains the home folder (such as /home) is logged too."""
    home = tmp_path / 'users' / 'me'
    home.mkdir(parents=True)
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.delenv(consts.LOCAL_FILE_ACCESS_ENV, raising=False)
    monkeypatch.setenv(consts.ALLOWED_LOCAL_DIRS_ENV, str(tmp_path / 'users'))
    with patch.object(local_file_access, 'logger') as mock_logger:
        configure_local_file_access('stdio')
    warnings = ' '.join(call.args[0] for call in mock_logger.warning.call_args_list)
    assert 'contains the home folder' in warnings


@pytest.mark.asyncio
async def test_default_folder_is_created_private(default_folder):
    """The first write creates ~/.aws-healthomics-mcp/workdir readable only by the user."""
    out = default_folder / 'sub' / 'wf.zip'
    result = await _package(output_path=str(out))
    assert out.is_file(), result
    for folder in (default_folder.parent, default_folder, out.parent):
        assert folder.stat().st_mode & 0o077 == 0, folder


# ---------------------------------------------------------------------------
# Repro case 1: absolute-path WRITE
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_package_absolute_output_outside_refused(dirs):
    """PackageAHOWorkflow(output_path=<abs outside>) is refused and writes nothing."""
    _, outside = dirs
    target = outside / 'ask1.zip'
    result = await _package(output_path=str(target))
    assert _error_text(result).startswith('Error writing packaged workflow: Local path is outside')
    assert not target.exists()


@pytest.mark.asyncio
async def test_package_output_refused_before_reading_inputs(dirs):
    """The output check runs before any input is resolved."""
    _, outside = dirs
    with patch(
        'awslabs.aws_healthomics_mcp_server.tools.helper_tools.resolve_single_content'
    ) as mock_resolve:
        await _package(output_path=str(outside / 'x.zip'))
    mock_resolve.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['x.pth', 'x.php', 'x', 'x.zip.pth', 'cron.d/job'])
async def test_package_output_must_end_in_zip(dirs, name):
    """A ZIP can only be written as a .zip file, even inside the allowed folder."""
    workdir, _ = dirs
    result = await _package(output_path=str(workdir / name))
    assert _error_text(result) == (
        'Error writing packaged workflow: Local output_path must end in .zip'
    )
    assert not (workdir / name).exists()


@pytest.mark.asyncio
async def test_timeline_absolute_output_outside_refused_before_aws(dirs):
    """GenerateAHORunTimeline(output_path=<abs outside>) fails before any AWS call."""
    from awslabs.aws_healthomics_mcp_server.tools.run_timeline import generate_run_timeline
    from tests.test_helpers import MCPToolTestWrapper

    _, outside = dirs
    for name in ('timeline.svg', 'timeline.pth'):
        with patch(
            'awslabs.aws_healthomics_mcp_server.tools.run_timeline.get_omics_client'
        ) as mock_client:
            result = await MCPToolTestWrapper(generate_run_timeline).call(
                MagicMock(error=AsyncMock()), run_id='0000000', output_path=str(outside / name)
            )
        assert 'Local path is outside' in _error_text(result)
        mock_client.assert_not_called()
        assert not (outside / name).exists()


@pytest.mark.parametrize(
    'writer, name', [(write_zip_to_local, 'x.zip'), (write_svg_to_local, 'x.svg')]
)
def test_write_helpers_refuse_outside_and_never_overwrite(dirs, writer, name):
    """The shared writers refuse outside paths, existing files and symlinks."""
    workdir, outside = dirs
    data = b'PK' if writer is write_zip_to_local else '<svg/>'
    with pytest.raises(LocalPathNotAllowedError):
        writer(data, str(outside / name))
    assert not (outside / name).exists()

    existing = workdir / name
    existing.write_text('original')
    with pytest.raises(FileExistsError):
        writer(data, str(existing))
    assert existing.read_text() == 'original'

    # A symlink inside the folder that points outside resolves outside: refused.
    link = workdir / f'link-{name}'
    link.symlink_to(outside / f'target-{name}')
    with pytest.raises(LocalPathNotAllowedError):
        writer(data, str(link))
    assert not (outside / f'target-{name}').exists()


# ---------------------------------------------------------------------------
# Repro case 3: absolute-path READ through PackageAHOWorkflow and the linter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_package_absolute_read_outside_refused(dirs):
    """main_file_content=<abs outside> is refused without reading the file."""
    _, outside = dirs
    result = await _package(main_file_content=str(outside / 'credentials'))
    assert _error_text(result).startswith('Error resolving main file content: Local path is')
    assert CANARY not in json.dumps(result)


@pytest.mark.asyncio
async def test_package_additional_file_read_outside_refused(dirs):
    """An additional_files value naming an outside path is refused."""
    _, outside = dirs
    result = await _package(additional_files={'x.wdl': str(outside / 'credentials')})
    assert 'Local path is outside' in _error_text(result)
    assert CANARY not in json.dumps(result)


@pytest.mark.asyncio
async def test_lint_absolute_read_outside_refused(dirs):
    """LintAHOWorkflowDefinition(workflow_content=<abs outside>) is refused before the linter."""
    _, outside = dirs
    with patch.object(workflow_linting, 'get_linter') as mock_get_linter:
        result = await workflow_linting.lint_workflow_definition(
            ctx=AsyncMock(),
            workflow_content=str(outside / 'credentials'),
            workflow_format='wdl',
            filename=None,
        )
    assert result['error'].startswith('Error resolving workflow content: Local path is outside')
    assert CANARY not in json.dumps(result)
    mock_get_linter.assert_not_called()


@pytest.mark.asyncio
async def test_lint_bundle_outside_dir_refused(dirs):
    """LintAHOWorkflowBundle(workflow_files=<outside dir>) is refused."""
    _, outside = dirs
    result = await workflow_linting.lint_workflow_bundle(
        ctx=AsyncMock(),
        workflow_files=str(outside),
        workflow_format='wdl',
        main_workflow_file='canary_rel.wdl',
    )
    assert 'Local path is outside' in result['error']
    assert CANARY not in json.dumps(result)


@pytest.mark.asyncio
async def test_base64_starting_with_slash_stays_inline(dirs):
    """Inline base64 such as '/A==' is not mistaken for a path outside the folder."""
    resolved = await resolve_single_content('/A==', mode='binary')
    assert resolved.input_type == ContentInputType.INLINE_CONTENT
    assert resolved.content == base64.b64decode('/A==')


def test_outside_path_is_not_probed(dirs):
    """Containment runs before any isfile, isdir or exists on an outside path."""
    _, outside = dirs
    target = str(outside / 'credentials')
    with (
        patch('os.path.isfile', side_effect=AssertionError('probed')),
        patch('os.path.isdir', side_effect=AssertionError('probed')),
        patch('os.path.exists', side_effect=AssertionError('probed')),
    ):
        assert detect_content_input_type(target) == ContentInputType.LOCAL_FILE
        with pytest.raises(LocalPathNotAllowedError):
            _read_local_file(target, 'text', None)
        with pytest.raises(LocalPathNotAllowedError):
            _read_local_directory(str(outside), None)


@pytest.mark.asyncio
async def test_readme_and_definition_source_outside_refused(dirs):
    """README and definition_source paths outside the folder are refused."""
    _, outside = dirs
    (outside / 'README.md').write_text(CANARY)
    with pytest.raises(LocalPathNotAllowedError):
        await validate_readme_input(AsyncMock(), str(outside / 'README.md'))
    (outside / 'wf.zip').write_bytes(create_zip_file({'main.wdl': CANARY}))
    with pytest.raises(LocalPathNotAllowedError):
        await resolve_single_content(str(outside / 'wf.zip'), mode='binary')


# ---------------------------------------------------------------------------
# Nearby inputs: relative names, symlink, ~, file://
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_relative_names_resolve_in_folder_not_cwd(dirs, monkeypatch):
    """A relative name no longer reads the file in the client's working directory."""
    _, outside = dirs
    monkeypatch.chdir(outside)  # the canary files sit in the cwd
    # With a known suffix: looked up in the folder, so "File not found" there.
    result = await _package(main_file_content='canary_rel.wdl')
    assert _error_text(result).startswith('Error resolving main file content: File not found')
    assert CANARY not in json.dumps(result)
    # Without a suffix: not found in the folder, so it stays inline text.
    entries = _zip_entries(await _package(main_file_content='canary_rel'))
    assert entries == {'main.wdl': 'canary_rel'}


@pytest.mark.asyncio
async def test_symlink_out_of_folder_refused(dirs):
    """A symlink in the folder that points outside is refused, alone or in a walk."""
    workdir, outside = dirs
    (workdir / 'link.wdl').symlink_to(outside / 'credentials')
    result = await _package(main_file_content=str(workdir / 'link.wdl'))
    assert 'Local path is outside' in _error_text(result)
    result = await _package(main_file_content='link.wdl')
    assert 'Local path is outside' in _error_text(result)

    bundle = workdir / 'bundle'
    bundle.mkdir()
    (bundle / 'main.wdl').write_text(SAMPLE_WDL)
    (bundle / 'leak.wdl').symlink_to(outside / 'credentials')
    with pytest.raises(LocalPathNotAllowedError):
        await resolve_bundle_content(str(bundle))

    # A symlinked folder is not walked at all (os.walk does not follow it).
    (bundle / 'leak.wdl').unlink()
    (bundle / 'linked_dir').symlink_to(outside, target_is_directory=True)
    resolved = await resolve_bundle_content(str(bundle))
    assert resolved.files == {'main.wdl': SAMPLE_WDL}


@pytest.mark.asyncio
async def test_symlink_loop_refused_not_packaged(dirs):
    """A symlink loop, outside or inside the folder, is refused, not used as text."""
    workdir, outside = dirs
    (outside / 'loop.wdl').symlink_to(outside / 'loop.wdl')
    (workdir / 'loop.wdl').symlink_to(workdir / 'loop.wdl')
    for value in (str(outside / 'loop.wdl'), str(workdir / 'loop.wdl'), 'loop.wdl'):
        result = await _package(main_file_content=value)
        assert _error_text(result).startswith('Error resolving main file content:'), value
        assert not (isinstance(result, str) and result.startswith('UEsD')), value


@pytest.mark.asyncio
async def test_symlink_inside_folder_allowed(dirs):
    """A symlink that stays inside the folder still works."""
    workdir, _ = dirs
    (workdir / 'alias.wdl').symlink_to(workdir / 'main.wdl')
    entries = _zip_entries(await _package(main_file_content='alias.wdl'))
    assert entries == {'main.wdl': SAMPLE_WDL}


@pytest.mark.asyncio
@pytest.mark.parametrize('value_kind', ['tilde', 'file_url'])
async def test_tilde_and_file_url_not_read(dirs, monkeypatch, value_kind):
    """'~/...' is not expanded and 'file://...' is not a path: neither reads the canary."""
    _, outside = dirs
    home = outside / 'home'
    (home / '.aws').mkdir(parents=True)
    (home / '.aws' / 'credentials').write_text(CANARY)
    monkeypatch.setenv('HOME', str(home))
    value = (
        '~/.aws/credentials'
        if value_kind == 'tilde'
        else 'file://' + str(home / '.aws' / 'credentials')
    )
    result = await _package(main_file_content=value)
    assert CANARY not in json.dumps(result)
    if isinstance(result, str) and not result.startswith('{'):
        assert _zip_entries(result) == {'main.wdl': value}


# ---------------------------------------------------------------------------
# Legitimate use inside the allowed folder still works
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_workflow_folder_inside_packages_and_lints(dirs):
    """A workflow folder inside the allowed folder packages and lints as before."""
    workdir, _ = dirs
    wf = workdir / 'my workflow'
    (wf / 'tasks').mkdir(parents=True)
    (wf / 'main.wdl').write_text(SAMPLE_WDL)
    (wf / 'tasks' / 'align.wdl').write_text('version 1.0\ntask A { command {} }\n')

    result = await _package(
        main_file_content=str(wf / 'main.wdl'),
        additional_files={'tasks/align.wdl': 'my workflow/tasks/align.wdl'},
        output_path='out/wf.zip',
    )
    assert isinstance(result, str), result
    summary = json.loads(result)
    assert summary['status'] == 'success'
    assert summary['output_path'] == str(workdir.resolve() / 'out' / 'wf.zip')
    with zipfile.ZipFile(workdir / 'out' / 'wf.zip') as zf:
        assert zf.read('main.wdl').decode() == SAMPLE_WDL
        assert zf.read('tasks/align.wdl').decode().startswith('version 1.0')

    # The real miniwdl linter runs on the file in the folder.
    lint = await workflow_linting.lint_workflow_definition(
        ctx=AsyncMock(),
        workflow_content=str(wf / 'main.wdl'),
        workflow_format='wdl',
        filename='main.wdl',
    )
    assert lint['status'] == 'success', lint
    assert lint['linter'] == 'miniwdl'
    assert 'Return code: 0' in lint['raw_output'], lint['raw_output']

    bundle = await workflow_linting.lint_workflow_bundle(
        ctx=AsyncMock(),
        workflow_files=str(wf),
        workflow_format='wdl',
        main_workflow_file='main.wdl',
    )
    assert bundle['status'] == 'success', bundle
    assert sorted(bundle['files_processed']) == ['main.wdl', 'tasks/align.wdl']


# ---------------------------------------------------------------------------
# Meta-tests: every write and read goes through the guard
# ---------------------------------------------------------------------------

# Calls that create, change or delete files. Bare names match any receiver
# (so Path.unlink, Path.rename and shutil.rmtree are caught); _OS_FILE_CALLS only
# match os.<name>(...) or shutil.<name>(...), because names such as 'replace'
# and 'remove' are also str/list methods. open() and ZipFile() are classified by
# their mode argument. Known gaps (no type information): Path.replace, aliased
# or getattr() calls, and writes inside third-party code or subprocesses.
_FILE_CALLS = {
    'write_text',
    'write_bytes',
    'mkdir',
    'makedirs',
    'touch',
    'symlink_to',
    'hardlink_to',
    'NamedTemporaryFile',
    'TemporaryDirectory',
    'mkstemp',
    'mkdtemp',
    'unlink',
    'rename',
    'rmtree',
}
# Calls that read a file, for any receiver.
_READ_CALLS = {'read_text', 'read_bytes'}
_OS_FILE_CALLS = {
    'rename',
    'replace',
    'remove',
    'unlink',
    'rmdir',
    'copy',
    'copy2',
    'copyfile',
    'copytree',
    'move',
    'symlink',
    'link',
}

# Every function that writes, and why it is safe. The test fails if one is added.
_ALLOWED_WRITES = {
    ('utils/path_utils.py', '_write_new_local_file'): 'the guarded writer',
    ('utils/aws_utils.py', 'create_zip_file'): 'ZipFile(..., "w") on an in-memory BytesIO',
    ('tools/workflow_linting.py', '_run_linter_module'): 'server-made temp folder',
    ('tools/workflow_linting.py', 'lint_workflow'): 'server-made temp file or folder',
    ('tools/workflow_linting.py', 'lint_workflow_bundle'): (
        'server-made temp folder; entries are checked to stay inside it'
    ),
}

# Every function that opens a file for reading, and the guard it must call.
_CALLER_PATH_READERS = {
    ('utils/content_resolver.py', '_read_local_file'),
    ('utils/content_resolver.py', '_read_local_directory'),
    ('utils/validation_utils.py', 'validate_readme_input'),
}
_OTHER_READERS = {
    # The JWT role registry file named by the operator's startup setting.
    ('mechanisms/role_resolver.py', 'get_record'),
    # ZipFile() read of an in-memory BytesIO.
    ('utils/content_resolver.py', '_extract_zip_contents'),
    # Lint-confinement modules, whichever change provides them (#5218's
    # tools/cwl_validation.py, or wdl_confined_lint.py): when present they read
    # only files inside the server-made lint temp folder, in the lint subprocess.
    ('tools/cwl_validation.py', 'fetch_text'),
    ('tools/cwl_validation.py', 'validate'),
    ('wdl_confined_lint.py', 'read_inside'),
}


def _present(entries):
    """Keep the entries whose module exists, so the lists hold whichever lint change merges."""
    return {entry for entry in entries if (PACKAGE_ROOT / entry[0]).is_file()}


def _open_mode(call):
    """Return the mode string of open()/ZipFile(), or None if it is not a constant.

    ``open(p, mode)``, ``io.open(p, mode)`` and ``zipfile.ZipFile(p, mode)`` take the
    mode second; a method such as ``Path.open(mode)`` takes it first.
    """
    target = call.func
    receiver = getattr(getattr(target, 'value', None), 'id', None)
    is_method = isinstance(target, ast.Attribute) and receiver not in ('io', 'builtins', 'zipfile')
    position = 0 if is_method else 1
    if len(call.args) > position:
        arg = call.args[position]
        return arg.value if isinstance(arg, ast.Constant) else None
    for kw in call.keywords:
        if kw.arg == 'mode':
            return kw.value.value if isinstance(kw.value, ast.Constant) else None
    return 'r'


# Markers added to a function's call names; '<...>' never collides with a real name.
_READS = '<opens-for-read>'
_WRITES = '<writes-file>'


def _scan_source(source: str, rel: str, found: dict) -> dict:
    """Add {(rel, function): {called names, plus _READS/_WRITES}} for one module."""
    for func in ast.walk(ast.parse(source)):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for call in ast.walk(func):
            if not isinstance(call, ast.Call):
                continue
            target = call.func
            name = target.attr if isinstance(target, ast.Attribute) else getattr(target, 'id', '')
            receiver = getattr(getattr(target, 'value', None), 'id', None)
            entry = found.setdefault((rel, func.name), set())
            entry.add(name)
            if name in ('open', 'ZipFile') and receiver not in ('os',):
                mode = _open_mode(call)
                reads = isinstance(mode, str) and not any(c in mode for c in 'wax+')
                entry.add(_READS if reads else _WRITES)
            elif name in _READ_CALLS:
                entry.add(_READS)
            elif name in _FILE_CALLS or (
                receiver in ('os', 'shutil') and name in _OS_FILE_CALLS | {'open'}
            ):
                entry.add(_WRITES)
    return found


def _file_calls():
    """Return {(module, function): {called names, plus _READS/_WRITES}} for the package."""
    found = {}
    for path in sorted(PACKAGE_ROOT.rglob('*.py')):
        rel = path.relative_to(PACKAGE_ROOT).as_posix()
        _scan_source(path.read_text(encoding='utf-8'), rel, found)
    return found


_SCANNER_SAMPLE = """
def w_open(p): open(p, 'w')
def w_path_open(p): p.open('wb')
def w_makedirs(p): os.makedirs(p)
def w_zip(p): zipfile.ZipFile(p, 'w')
def w_zip_kw(p): ZipFile(p, mode='a')
def w_unlink(p): p.unlink()
def w_rename(p, q): p.rename(q)
def w_rmtree(p): shutil.rmtree(p)
def w_os_replace(p, q): os.replace(p, q)
def r_read_text(p): p.read_text()
def r_read_bytes(p): p.read_bytes()
def r_open(p): open(p)
def r_zip(p): zipfile.ZipFile(p)
def none_str_replace(s): s.replace('a', 'b')
"""


def test_scanner_flags_each_kind_of_file_call():
    """The scanner flags every call kind the meta-tests rely on (and not str.replace)."""
    found = _scan_source(_SCANNER_SAMPLE, 'sample.py', {})
    for (_, func), names in found.items():
        expected = {'w': _WRITES, 'r': _READS}.get(func.split('_')[0])
        flagged = names & {_READS, _WRITES}
        assert flagged == ({expected} if expected else set()), func


def test_every_server_write_goes_through_the_guard():
    """Static scan: the only file writes are the guarded writer and lint temp files."""
    writes = {key for key, names in _file_calls().items() if _WRITES in names}
    assert writes == set(_ALLOWED_WRITES)


def test_every_local_reader_calls_the_guard():
    """Static scan: each function that reads a caller-named path calls the guard."""
    calls = _file_calls()
    readers = {key for key, names in calls.items() if _READS in names}
    assert readers == _CALLER_PATH_READERS | _present(_OTHER_READERS)
    for key in _CALLER_PATH_READERS:
        assert 'resolve_allowed_path' in calls[key], key


def test_guarded_writer_checks_before_touching_disk(dirs, monkeypatch):
    """Runtime: the writers call resolve_allowed_path before mkdir or open."""
    workdir, _ = dirs

    def refuse(_path):
        raise LocalPathNotAllowedError()

    monkeypatch.setattr(path_utils, 'resolve_allowed_path', refuse)
    with pytest.raises(LocalPathNotAllowedError):
        write_zip_to_local(b'x', str(workdir / 'a' / 'x.zip'))
    with pytest.raises(LocalPathNotAllowedError):
        write_svg_to_local('x', str(workdir / 'b' / 'x.svg'))
    assert not (workdir / 'a').exists()
    assert not (workdir / 'b').exists()


# ---------------------------------------------------------------------------
# Non-regular files (FIFOs) inside an allowed folder are refused, not opened
# ---------------------------------------------------------------------------


def _call_with_fifo_guard(fn, fifo, timeout=5.0):
    """Run ``fn`` in a thread; if it is still blocked after ``timeout``, release and fail.

    A reader blocked in open() on a FIFO is released by opening the FIFO for
    writing, so a regression fails this test instead of hanging the suite.
    """
    outcome = {}

    def target():
        try:
            outcome['value'] = fn()
        except BaseException as e:  # noqa: BLE001 - reported to the test below
            outcome['error'] = e

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        thread.join(timeout)
        pytest.fail(f'blocked opening a FIFO: {fifo}')
    return outcome


def test_readme_that_is_a_fifo_is_refused_without_opening(dirs):
    """A README path that is a FIFO inside an allowed folder is refused, not opened."""
    workdir, _ = dirs
    fifo = workdir / 'r.md'
    os.mkfifo(fifo)
    outcome = _call_with_fifo_guard(
        lambda: asyncio.run(validate_readme_input(AsyncMock(), str(fifo))), fifo
    )
    assert isinstance(outcome.get('error'), ValueError), outcome
    assert 'Path is not a regular file' in str(outcome['error'])


def test_bundle_folder_with_a_fifo_is_refused_without_opening(dirs):
    """A FIFO inside a workflow folder is refused; the folder walk does not open it."""
    workdir, _ = dirs
    bundle = workdir / 'bundle'
    bundle.mkdir()
    (bundle / 'main.wdl').write_text(SAMPLE_WDL)
    fifo = bundle / 'pipe.wdl'
    os.mkfifo(fifo)
    outcome = _call_with_fifo_guard(lambda: _read_local_directory(str(bundle), None), fifo)
    assert isinstance(outcome.get('error'), ValueError), outcome
    assert 'Path is not a regular file' in str(outcome['error'])


@pytest.mark.parametrize('folder', ['/proc', '/etc'])
def test_system_folder_as_allowed_folder_logs_a_warning(monkeypatch, folder):
    """Allowing a system folder such as /proc or /etc works but is logged."""
    monkeypatch.delenv(consts.LOCAL_FILE_ACCESS_ENV, raising=False)
    monkeypatch.setenv(consts.ALLOWED_LOCAL_DIRS_ENV, folder)
    with patch.object(local_file_access, 'logger') as mock_logger:
        configure_local_file_access('stdio')
    assert local_file_access.get_allowed_local_dirs() == (pathlib.Path(folder).resolve(),)
    warnings = ' '.join(call.args[0] for call in mock_logger.warning.call_args_list)
    assert 'is a system folder' in warnings

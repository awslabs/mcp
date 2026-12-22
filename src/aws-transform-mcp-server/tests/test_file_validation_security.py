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

"""Regression coverage for upload and download path protections."""
# ruff: noqa: D103

import json
import os
import pytest
from awslabs.aws_transform_mcp_server import file_validation, upload_helper
from awslabs.aws_transform_mcp_server.tools import artifact, download_artifact, get_resource, hitl
from unittest.mock import AsyncMock, MagicMock, patch


@pytest.fixture
def dummy_home(tmp_path, monkeypatch):
    """Relocate credential directory rules without reading the user's real home."""
    home = tmp_path / 'home'
    home.mkdir()
    original_home = file_validation._HOME
    blocked = tuple(
        str(home) + entry[len(original_home) :]
        if entry.startswith(original_home + os.sep)
        else entry
        for entry in file_validation.BLOCKED_READ_DIRS
    )
    monkeypatch.setattr(file_validation, 'BLOCKED_READ_DIRS', blocked)
    monkeypatch.setattr(file_validation, '_ALLOWED_WRITE_BASE', str(home))
    return home


@pytest.mark.parametrize('platform', ['darwin', 'win32'])
@pytest.mark.parametrize(
    'relative', ['.AWS/sso/cache/token.json', '.SSH/config', '.SSH/probe_key']
)
def test_recased_sensitive_directories_are_blocked(dummy_home, monkeypatch, platform, relative):
    monkeypatch.setattr(file_validation.sys, 'platform', platform)
    with pytest.raises(ValueError, match='sensitive directory'):
        file_validation.validate_read_path(str(dummy_home / relative))


def test_linux_denylist_comparison_preserves_case(dummy_home, monkeypatch):
    monkeypatch.setattr(file_validation.sys, 'platform', 'linux')
    assert file_validation._in_blocked_dir(str(dummy_home / '.ssh/config'))
    assert not file_validation._in_blocked_dir(str(dummy_home / '.SSH/config'))


def test_similarly_named_directory_is_not_blocked(dummy_home):
    assert not file_validation._in_blocked_dir(str(dummy_home / '.ssh-backup/report.txt'))


@pytest.mark.parametrize(
    'relative',
    [
        '.kube/config',
        '.config/gcloud/application_default_credentials.json',
        '.azure/accessTokens.json',
        '.config/gh/hosts.yml',
        '.terraform.d/credentials.tfrc.json',
        '.config/terraform/credentials.tfrc.json',
    ],
)
def test_additional_credential_locations_are_blocked(dummy_home, relative):
    with pytest.raises(ValueError, match='sensitive directory'):
        file_validation.validate_read_path(str(dummy_home / relative))


def test_terraformrc_is_blocked(dummy_home):
    with pytest.raises(ValueError, match='Blocked filename'):
        file_validation.validate_read_path(str(dummy_home / '.terraformrc'))


@pytest.mark.parametrize(
    'path', ['/etc/passwd', '/etc/shadow', '/etc/master.passwd', '/etc/gshadow']
)
def test_system_paths_are_blocked_after_resolution(path):
    # Path validation only: no system file is opened.
    with pytest.raises(ValueError, match='sensitive directory'):
        file_validation.validate_read_path(path)
    with pytest.raises(ValueError, match='sensitive directory'):
        file_validation.validate_read_path(os.path.realpath(path))


def test_symlinked_sensitive_directory_is_blocked(dummy_home, tmp_path):
    target = tmp_path / 'ssh-target'
    target.mkdir()
    (dummy_home / '.ssh').symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match='sensitive directory'):
        file_validation.validate_read_path(str(dummy_home / '.ssh/config'))


@pytest.mark.parametrize('path_kind', ['absolute', 'relative', 'symlink'])
def test_safe_files_outside_working_directory_remain_allowed(tmp_path, monkeypatch, path_kind):
    working = tmp_path / 'server'
    working.mkdir()
    outside = tmp_path / 'report.txt'
    outside.write_text('DUMMY')
    monkeypatch.chdir(working)
    if path_kind == 'absolute':
        requested = str(outside)
    elif path_kind == 'relative':
        requested = '../report.txt'
    else:
        link = working / 'report-link.txt'
        link.symlink_to(outside)
        requested = str(link)
    assert file_validation.validate_read_path(requested) == str(outside)


def test_recased_sensitive_download_directory_is_blocked(dummy_home, monkeypatch):
    monkeypatch.setattr(file_validation.sys, 'platform', 'darwin')
    with pytest.raises(ValueError, match='sensitive directory'):
        file_validation.validate_write_path(str(dummy_home / '.SSH'), 'config')


@pytest.fixture(
    params=[
        'inside-existing',
        'inside-dangling',
        'outside-existing',
        'outside-dangling',
        'hard-link',
    ]
)
def linked_download(tmp_path, monkeypatch, request):
    """Set up a final link and verify a rejected download leaves the target untouched."""
    downloads = tmp_path / 'downloads'
    downloads.mkdir()
    monkeypatch.setattr(file_validation, '_ALLOWED_WRITE_BASE', str(downloads.resolve()))
    link = downloads / 'report.txt'
    if request.param == 'hard-link':
        link.write_bytes(b'original content')
        destination = link.stat()
        real_fstat = os.fstat

        def multiple_links(fd):
            info = real_fstat(fd)
            if os.path.samestat(info, destination):
                return MagicMock(
                    st_mode=info.st_mode,
                    st_nlink=2,
                    st_file_attributes=getattr(info, 'st_file_attributes', 0),
                )
            return info

        monkeypatch.setattr(os, 'fstat', multiple_links)
        yield link, link, 'exactly one hard link'
        assert link.read_bytes() == b'original content'
        return
    location, state = request.param.split('-')
    allowed = location == 'inside'
    target_dir = downloads / 'reports' if allowed else tmp_path
    target_dir.mkdir(exist_ok=True)
    target = target_dir / 'target.txt'
    if state == 'existing':
        target.write_bytes(b'original content')
    link.symlink_to(target.relative_to(downloads) if allowed else target)
    yield link, target, None if allowed else 'outside the allowed write directory'
    assert link.is_symlink()
    if not allowed:
        if state == 'existing':
            assert target.read_bytes() == b'original content'
        else:
            assert not target.exists()


def assert_linked_download_result(result, target, expected_error, path_key):
    payload = json.loads(result['content'][0]['text'])
    assert result['isError'] is (expected_error is not None)
    assert payload['success'] is (expected_error is None)
    if expected_error is None:
        assert payload['data'][path_key] == str(target.resolve())
        assert target.read_bytes() == b'data'
    else:
        assert payload['error']['code'] == 'REQUEST_FAILED'
        assert expected_error in payload['error']['message']


@pytest.mark.parametrize('use_default', [False, True])
async def test_download_artifact_checks_link_target(linked_download, use_default, mock_context):
    link, target, expected_error = linked_download
    stream = {'finished': True, 'content': b'data', 'metadata': {'fileName': link.name}}
    with (
        patch.object(download_artifact, 'is_fes_available', return_value=True),
        patch.object(download_artifact, 'call_transform_api_streaming', return_value=stream),
    ):
        handler = download_artifact.DownloadArtifactHandler(MagicMock())
        result = await handler.download_artifact(
            mock_context,
            artifactId='test-artifact',
            outputPath=None if use_default else str(link),
        )
    assert_linked_download_result(result, target, expected_error, 'path')


async def test_get_resource_checks_link_target(linked_download, mock_context):
    link, target, expected_error = linked_download
    with (
        patch.object(get_resource, 'is_fes_available', return_value=True),
        patch.object(
            get_resource,
            'call_transform_api',
            return_value={'s3PreSignedUrl': 'https://example.test/download'},
        ),
        patch('awslabs.aws_transform_mcp_server.tool_utils.httpx.AsyncClient') as client,
    ):
        client.return_value.__aenter__.return_value.get.return_value = MagicMock(content=b'data')
        handler = get_resource.GetResourceHandler(MagicMock())
        result = await handler.get_resource(
            mock_context,
            resource=get_resource.GetResourceType.artifact,
            workspaceId='test-workspace',
            jobId='test-job',
            artifactId='test-artifact',
            savePath=str(link),
        )
    assert_linked_download_result(result, target, expected_error, 'savedTo')


@pytest.mark.parametrize(
    ('link_name', 'target_name', 'reason'),
    [
        ('report.txt', '.env', 'Blocked filename'),
        ('.env', 'report.txt', 'Blocked filename'),
        ('report.txt', '.ssh/report.txt', 'sensitive directory'),
        ('.ssh/report.txt', 'report.txt', 'sensitive directory'),
    ],
)
def test_in_base_link_checks_both_names_and_locations(dummy_home, link_name, target_name, reason):
    link = dummy_home / link_name
    target = dummy_home / target_name
    link.parent.mkdir(exist_ok=True)
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(b'original content')
    link.symlink_to(target)
    with pytest.raises(ValueError, match=reason):
        file_validation.validate_write_path(str(link.parent), link.name)
    assert target.read_bytes() == b'original content'


@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='Named pipes require os.mkfifo')
def test_download_rejects_named_pipe(dummy_home):
    destination = dummy_home / 'report.txt'
    os.mkfifo(destination)

    with pytest.raises(ValueError, match='must resolve to a regular file'):
        file_validation.validate_write_path(str(dummy_home), destination.name)


@pytest.mark.parametrize('disable_nofollow', [False, True])
def test_download_creates_parents_and_overwrites_ordinary_file(
    dummy_home, monkeypatch, disable_nofollow
):
    if disable_nofollow:
        monkeypatch.delattr(os, 'O_NOFOLLOW', raising=False)
    path = dummy_home / 'reports' / 'january' / 'résumé-📄.txt'
    for content in (b'original content', b'new'):
        destination = file_validation.validate_write_path(str(path.parent), path.name)
        with open(destination, 'wb', opener=file_validation.nofollow_opener) as output:
            output.write(content)
        assert path.read_bytes() == content


@pytest.mark.skipif(os.name == 'nt', reason='Windows uses native handles instead of dir_fd')
def test_download_uses_parent_descriptors_for_each_component(dummy_home):
    path = dummy_home / 'reports' / 'january' / 'summary.txt'
    destination = file_validation.validate_write_path(str(path.parent), path.name)
    with (
        patch.object(os, 'open', wraps=os.open) as open_file,
        patch.object(os, 'mkdir', wraps=os.mkdir) as make_dir,
        open(destination, 'wb', opener=file_validation.nofollow_opener) as output,
    ):
        output.write(b'report')
    assert open_file.call_args_list[0].args[0] == os.sep
    for call in open_file.call_args_list[1:] + make_dir.call_args_list:
        assert call.args[0] == os.path.basename(call.args[0])
        assert isinstance(call.kwargs['dir_fd'], int)
    assert [call.args[0] for call in make_dir.call_args_list] == ['reports', 'january']
    assert path.read_bytes() == b'report'


@pytest.mark.skipif(os.name == 'nt', reason='POSIX verifies descriptor identity with samestat')
@pytest.mark.parametrize('changed_component', ['parent', 'file'])
def test_download_stops_on_identity_mismatch_without_nofollow(
    dummy_home, monkeypatch, changed_component
):
    parent = dummy_home / 'reports'
    parent.mkdir()
    path = parent / 'report.txt'
    path.write_bytes(b'original content')
    destination = file_validation.validate_write_path(str(parent), path.name)
    changed = (parent if changed_component == 'parent' else path).stat()
    same = os.path.samestat
    monkeypatch.delattr(os, 'O_NOFOLLOW', raising=False)

    def compare(expected, opened):
        return not same(expected, changed) and same(expected, opened)

    monkeypatch.setattr(os.path, 'samestat', compare)
    with pytest.raises(ValueError, match='changed while opening'):
        with open(destination, 'wb', opener=file_validation.nofollow_opener):
            pytest.fail('A changed component must stop the download before opening for writing')
    assert path.read_bytes() == b'original content'


@pytest.mark.skipif(os.name != 'nt', reason='Windows checks reparse attributes on open handles')
@pytest.mark.parametrize('changed_component', ['parent', 'file'])
def test_windows_download_checks_reparse_attributes_before_truncating(
    dummy_home, monkeypatch, changed_component
):
    import stat

    parent = dummy_home / 'reports'
    parent.mkdir()
    path = parent / 'report.txt'
    path.write_bytes(b'original content')
    destination = file_validation.validate_write_path(str(parent), path.name)
    changed = (parent if changed_component == 'parent' else path).stat()
    fstat = os.fstat

    def stat_handle(fd):
        result = fstat(fd)
        if os.path.samestat(changed, result):
            return MagicMock(st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return result

    monkeypatch.setattr(os, 'fstat', stat_handle)
    with pytest.raises(ValueError, match='reparse point'):
        with open(destination, 'wb', opener=file_validation.nofollow_opener):
            pytest.fail('A reparse point must stop the download before opening for writing')
    assert path.read_bytes() == b'original content'


@pytest.mark.parametrize('relative', ['.SSH/config', '.kube/config', '.config/gh/hosts.yml'])
async def test_upload_handler_blocks_before_read_or_network(
    dummy_home, monkeypatch, relative, mock_context
):
    path = dummy_home / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('DUMMY-NOT-A-CREDENTIAL')
    monkeypatch.setattr(file_validation.sys, 'platform', 'darwin')
    with (
        patch.object(artifact, 'is_fes_available', return_value=True),
        patch.object(artifact, 'call_transform_api', new_callable=AsyncMock) as api,
        patch.object(artifact.httpx, 'AsyncClient') as http_client,
        patch('builtins.open') as open_file,
    ):
        result = await artifact.ArtifactHandler(MagicMock()).upload_artifact(
            mock_context, workspaceId='test-workspace', jobId='test-job', content=str(path)
        )
    assert json.loads(result['content'][0]['text'])['success'] is False
    open_file.assert_not_called()
    api.assert_not_called()
    http_client.assert_not_called()


async def test_upload_handler_accepts_file_outside_working_directory(
    tmp_path, monkeypatch, mock_context
):
    working = tmp_path / 'server'
    working.mkdir()
    outside = tmp_path / 'outside.txt'
    outside.write_bytes(b'DUMMY')
    monkeypatch.chdir(working)
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.put.return_value = MagicMock(status_code=200)
    with (
        patch.object(artifact, 'is_fes_available', return_value=True),
        patch.object(
            artifact,
            'call_transform_api',
            new_callable=AsyncMock,
            side_effect=[
                {'artifactId': 'test-artifact', 's3PreSignedUrl': 'https://example.com/upload'},
                {},
            ],
        ) as api,
        patch.object(artifact.httpx, 'AsyncClient', return_value=client),
    ):
        result = await artifact.ArtifactHandler(MagicMock()).upload_artifact(
            mock_context, workspaceId='test-workspace', jobId='test-job', content=str(outside)
        )
    assert json.loads(result['content'][0]['text'])['success'] is True
    assert client.put.call_args.kwargs['content'] == b'DUMMY'
    assert [call.args[0] for call in api.call_args_list] == [
        'CreateArtifactUploadUrl',
        'CompleteArtifactUpload',
    ]


async def test_file_upload_helper_blocks_before_read_or_upload(dummy_home):
    path = dummy_home / '.kube/config'
    path.parent.mkdir()
    path.write_text('DUMMY')
    with (
        patch.object(upload_helper, 'call_transform_api', new_callable=AsyncMock) as api,
        patch.object(upload_helper.httpx, 'AsyncClient') as http_client,
        patch('builtins.open') as open_file,
        pytest.raises(ValueError, match='sensitive directory'),
    ):
        await upload_helper.upload_file_artifact('test-workspace', 'test-job', str(path))
    api.assert_not_called()
    http_client.assert_not_called()
    open_file.assert_not_called()


@pytest.mark.parametrize('relative', ['.SSH/config', '.config/gcloud/credentials.json'])
async def test_complete_task_cannot_upload_sensitive_file(
    dummy_home, monkeypatch, relative, mock_context
):
    path = dummy_home / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('DUMMY')
    monkeypatch.setattr(file_validation.sys, 'platform', 'darwin')
    task = {'taskId': 'test-task', 'uxComponentId': 'TextInput', 'severity': 'STANDARD'}
    with (
        patch.object(hitl, 'is_fes_available', return_value=True),
        patch.object(
            hitl, 'call_transform_api', new_callable=AsyncMock, return_value={'task': task}
        ) as api,
        patch.object(hitl, 'upload_file_artifact', new_callable=AsyncMock) as file_upload,
        patch.object(hitl, 'upload_json_artifact', new_callable=AsyncMock) as json_upload,
        patch('builtins.open') as open_file,
    ):
        result = await hitl.HitlHandler(MagicMock()).complete_task(
            mock_context,
            workspaceId='test-workspace',
            jobId='test-job',
            taskId='test-task',
            filePath=str(path),
        )
    assert json.loads(result['content'][0]['text'])['success'] is False
    assert [call.args[0] for call in api.call_args_list] == ['GetHitlTask']
    file_upload.assert_not_called()
    json_upload.assert_not_called()
    open_file.assert_not_called()

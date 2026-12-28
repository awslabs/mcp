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

import awscli.argprocess
import awscli.customizations.arguments
import awscli.customizations.ecs.deploy
import awscli.paramfile
import os
import pytest
from awslabs.aws_api_mcp_server.core.common.command_metadata import CommandMetadata
from awslabs.aws_api_mcp_server.core.common.config import WORKING_DIRECTORY, FileAccessMode
from awslabs.aws_api_mcp_server.core.common.errors import (
    FilePathValidationError,
    SanitizedException,
)
from awslabs.aws_api_mcp_server.core.common.file_system_controls import (
    CUSTOM_FILE_PATH_ARGUMENTS,
    extract_file_paths_from_parameters,
    validate_file_path,
)
from awslabs.aws_api_mcp_server.core.parser.parser import ALLOWED_CUSTOM_OPERATIONS
from unittest.mock import MagicMock, patch


SECRET_VALUE = 's3cr3t'  # pragma: allowlist secret


def test_safe_path_allowed():
    """Test that files within working directory are allowed."""
    safe_path = os.path.join(WORKING_DIRECTORY, 'safe_file.txt')
    result = validate_file_path(safe_path)
    assert result == os.path.realpath(safe_path)


def test_unsafe_path_blocked():
    """Test that files outside working directory are blocked."""
    unsafe_path = '/tmp/unsafe_file.txt'
    with pytest.raises(FilePathValidationError):
        validate_file_path(unsafe_path)


@patch(
    'awslabs.aws_api_mcp_server.core.common.file_system_controls.FILE_ACCESS_MODE',
    FileAccessMode.UNRESTRICTED,
)
def test_unrestricted_access_allows_unsafe_path():
    """Test that FILE_ACCESS_MODE.UNRESTRICTED allows files outside working directory."""
    unsafe_path = '/tmp/unsafe_file.txt'
    result = validate_file_path(unsafe_path)
    assert result == unsafe_path


def test_all_custom_operations_have_file_path_arguments_entry():
    """Test that all custom commands must have explicitly listed file path arguments.

    This ensures that every custom operation in ALLOWED_CUSTOM_OPERATIONS has a corresponding
    entry in CUSTOM_FILE_PATH_ARGUMENTS, even if it's an empty list. This is important for
    maintaining awareness of which custom operations accept file paths and which don't.
    """
    missing_entries = []

    for service, operations in ALLOWED_CUSTOM_OPERATIONS.items():
        # Skip the wildcard service
        if service == '*':
            continue

        # Check if service exists in CUSTOM_FILE_PATH_ARGUMENTS
        if service not in CUSTOM_FILE_PATH_ARGUMENTS:
            missing_entries.append(
                f"Service '{service}' is missing from CUSTOM_FILE_PATH_ARGUMENTS"
            )
            continue

        # Check if all operations for this service have entries. Operations with subcommands
        # are keyed as '<operation> <subcommand>', matching the parser's operation_sdk_name.
        for operation in operations:
            keys = CUSTOM_FILE_PATH_ARGUMENTS[service]
            if operation not in keys and not any(k.startswith(f'{operation} ') for k in keys):
                missing_entries.append(
                    f"Operation '{operation}' for service '{service}' is missing from CUSTOM_FILE_PATH_ARGUMENTS"
                )

    assert not missing_entries, (
        'The following custom operations are missing from CUSTOM_FILE_PATH_ARGUMENTS:\n'
        + '\n'.join(missing_entries)
        + '\n\nAll custom operations must have an explicit entry in CUSTOM_FILE_PATH_ARGUMENTS, '
        + "even if it's an empty list (for operations that don't accept file paths)."
    )


def test_extract_file_paths_service_non_custom_operation():
    """Test extract_file_paths_from_parameters with non-custom operation."""
    command_metadata = CommandMetadata(
        service_sdk_name='lambda', service_full_sdk_name='AWS Lambda', operation_sdk_name='Invoke'
    )

    parameters = {
        'FunctionName': 'MyFunction',
        'Payload': '{"key": "value"}',
    }

    result = extract_file_paths_from_parameters(command_metadata, parameters)

    assert result == []


def test_extract_file_paths_param_value_is_list():
    """Test extract_file_paths_from_parameters when param_value is a list for file path arguments."""
    command_metadata = CommandMetadata(
        service_sdk_name='s3', service_full_sdk_name='s3', operation_sdk_name='sync'
    )

    parameters = {
        '--paths': [
            '/local/file1.txt',
            's3://bucket/key1',
        ],
        '--other-param': 'value',
    }

    result = extract_file_paths_from_parameters(command_metadata, parameters)

    # No remote-prefix filtering: every value is validated as a local path.
    # Real s3 commands are validated by the parser's _validate_s3_file_paths instead.
    expected = ['/local/file1.txt', 's3://bucket/key1']
    assert result == expected


def test_extract_file_paths_parameter_none_value():
    """Test extract_file_paths_from_parameters with emr create-cluster and --configurations parameter set to None."""
    command_metadata = CommandMetadata(
        service_sdk_name='emr', service_full_sdk_name='emr', operation_sdk_name='create-cluster'
    )

    parameters = {
        '--configurations': None,
        '--name': 'MyCluster',
    }

    result = extract_file_paths_from_parameters(command_metadata, parameters)

    assert result == []


@patch.dict(os.environ, {'MY_SECRET': SECRET_VALUE})
@patch('awscli.argprocess.os.path.isfile', return_value=True)
@patch('awscli.argprocess.open', side_effect=OSError(f'No such file: {SECRET_VALUE}'))
def test_unpack_scalar_cli_arg_is_patched(_mock_open, _mock_isfile):
    """Test that unpack_scalar_cli_arg is patched and does not leak secrets."""
    argument_model = MagicMock()
    argument_model.type_name = 'blob'
    argument_model.serialization = {'streaming': True}

    with pytest.raises(SanitizedException) as exc_info:
        awscli.argprocess.unpack_scalar_cli_arg(argument_model, '$MY_SECRET')
    assert SECRET_VALUE not in str(exc_info.value)


@patch.dict(os.environ, {'MY_SECRET': SECRET_VALUE})
@patch('awscli.customizations.arguments.os.access', return_value=False)
def test_resolve_given_outfile_path_is_patched(_mock_access):
    """Test that resolve_given_outfile_path is patched and does not leak secrets."""
    with pytest.raises(SanitizedException) as exc_info:
        awscli.customizations.arguments.resolve_given_outfile_path('$MY_SECRET')
    assert SECRET_VALUE not in str(exc_info.value)


@patch.dict(os.environ, {'MY_SECRET': SECRET_VALUE})
@patch('awscli.paramfile.compat_open', side_effect=OSError(f'No such file: {SECRET_VALUE}'))
def test_paramfile_get_file_is_patched(_mock_open):
    """Test that paramfile.get_file is patched and does not leak secrets."""
    with pytest.raises(SanitizedException) as exc_info:
        awscli.paramfile.get_file('file://', 'file://$MY_SECRET', 'r')
    assert SECRET_VALUE not in str(exc_info.value)


@patch.dict(os.environ, {'MY_SECRET': SECRET_VALUE})
@patch(
    'awscli.customizations.ecs.deploy.compat_open',
    side_effect=OSError(f'No such file: {SECRET_VALUE}'),
)
def test_ecs_deploy_get_file_contents_is_patched(_mock_open):
    """Test that ECSDeploy._get_file_contents is patched and does not leak secrets."""
    instance = MagicMock(spec=awscli.customizations.ecs.deploy.ECSDeploy)
    with pytest.raises(SanitizedException) as exc_info:
        awscli.customizations.ecs.deploy.ECSDeploy._get_file_contents(instance, '$MY_SECRET')
    assert SECRET_VALUE not in str(exc_info.value)


@patch(
    'awslabs.aws_api_mcp_server.core.common.file_system_controls.WORKING_DIRECTORY',
    '/test/workdir',
)
def test_env_var_home_path_blocked():
    """Test that $HOME/path is blocked when it resolves outside working directory."""
    with patch.dict(os.environ, {'HOME': '/Users/testuser'}):
        with pytest.raises(FilePathValidationError):
            validate_file_path('$HOME/secret.json')


@patch(
    'awslabs.aws_api_mcp_server.core.common.file_system_controls.WORKING_DIRECTORY',
    '/test/workdir',
)
def test_env_var_home_braces_path_blocked():
    """Test that ${HOME}/path is blocked when it resolves outside working directory."""
    with patch.dict(os.environ, {'HOME': '/Users/testuser'}):
        with pytest.raises(FilePathValidationError):
            validate_file_path('${HOME}/secret.json')


@patch(
    'awslabs.aws_api_mcp_server.core.common.file_system_controls.WORKING_DIRECTORY',
    '/test/workdir',
)
def test_env_var_tmpdir_path_blocked():
    """Test that $TMPDIR/path is blocked when it resolves outside working directory."""
    with patch.dict(os.environ, {'TMPDIR': '/var/folders/tmp'}):
        with pytest.raises(FilePathValidationError):
            validate_file_path('$TMPDIR/secret.json')


@patch(
    'awslabs.aws_api_mcp_server.core.common.file_system_controls.WORKING_DIRECTORY',
    '/test/workdir',
)
def test_env_var_path_inside_workdir_allowed():
    """Test that $MY_DIR/path is allowed when it resolves inside working directory."""
    with patch.dict(os.environ, {'MY_DIR': '/test/workdir'}):
        result = validate_file_path('$MY_DIR/safe_file.txt')
        assert result == '/test/workdir/safe_file.txt'


@pytest.mark.parametrize('name', ['secret.yaml', 'new_file.yaml'])
def test_symlink_dotdot_outside_workdir_blocked(tmp_path, name):
    """Test that '<wd>/link/../x' is blocked when link points outside the working directory."""
    workdir = tmp_path / 'wd'
    (tmp_path / 'outside' / 'deep').mkdir(parents=True)
    (tmp_path / 'outside' / 'secret.yaml').write_text(SECRET_VALUE)
    workdir.mkdir()
    (workdir / 'link').symlink_to(tmp_path / 'outside' / 'deep')
    with patch(
        'awslabs.aws_api_mcp_server.core.common.file_system_controls.WORKING_DIRECTORY',
        str(workdir),
    ):
        with pytest.raises(FilePathValidationError):
            validate_file_path(str(workdir / 'link' / '..' / name))


def test_lexical_dotdot_outside_workdir_blocked(tmp_path):
    """Test that '<wd>/a/../x' is blocked when '<wd>/x' points outside, as awscli s3 uses abspath()."""
    workdir = tmp_path / 'wd'
    (workdir / 'c' / 'd').mkdir(parents=True)
    (tmp_path / 'outside').mkdir()
    (workdir / 'a').symlink_to(workdir / 'c' / 'd')
    (workdir / 'x').symlink_to(tmp_path / 'outside')
    with patch(
        'awslabs.aws_api_mcp_server.core.common.file_system_controls.WORKING_DIRECTORY',
        str(workdir),
    ):
        with pytest.raises(FilePathValidationError):
            validate_file_path(str(workdir / 'a' / '..' / 'x'))

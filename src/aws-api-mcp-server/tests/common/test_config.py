import awslabs.aws_api_mcp_server.core.common.config as config_module
import pytest
from awslabs.aws_api_mcp_server.core.common.config import (
    AWS_API_MCP_WORKING_DIR_KEY,
    FileAccessMode,
    get_file_access_mode,
    get_region,
    get_server_directory,
    get_transport_from_env,
    get_user_agent_extra,
    get_working_directory,
)
from unittest.mock import MagicMock, patch


@pytest.mark.parametrize(
    'os_name,uname_sysname,expected_tempdir',
    [
        ('nt', 'Windows', '/tmp'),
        ('posix', 'Darwin', '/private/var/folders/rq/'),
    ],
)
@patch('awslabs.aws_api_mcp_server.core.common.config.Path')
@patch('tempfile.gettempdir')
@patch('os.uname')
@patch('os.name')
def test_get_server_directory_windows_macos(
    mock_os_name: MagicMock,
    mock_uname: MagicMock,
    mock_tempdir: MagicMock,
    mock_path: MagicMock,
    os_name: str,
    uname_sysname: str,
    expected_tempdir: str,
):
    """Test get_server_directory for Windows and macOS platforms."""
    mock_os_name.return_value = os_name
    mock_uname.return_value.sysname = uname_sysname
    mock_tempdir.return_value = expected_tempdir

    mock_path_instance = MagicMock()
    mock_path_instance.__truediv__ = lambda self, other: f'{expected_tempdir}/{other}'
    mock_path_instance.__str__ = lambda: expected_tempdir
    mock_path.return_value = mock_path_instance

    result = get_server_directory()

    assert f'{expected_tempdir}/aws-api-mcp' in str(result)


@pytest.mark.parametrize(
    'aws_region,profile_name,profile_region,default_region,expected_region',
    [
        (
            'us-west-1',
            'profile1',
            'eu-west-1',
            'ap-south-1',
            'us-west-1',
        ),  # AWS_REGION takes precedence
        (None, 'profile1', 'eu-west-1', 'ap-south-1', 'eu-west-1'),  # Profile region used
        (None, 'profile1', None, 'ap-south-1', 'us-east-1'),  # Profile has no region, fallback
        (None, None, None, 'ap-south-1', 'ap-south-1'),  # Default session region used
        (None, None, None, None, 'us-east-1'),  # All None, fallback used
    ],
)
@patch('awslabs.aws_api_mcp_server.core.common.config.boto3.Session')
def test_get_region_parametrized(
    mock_session_class: MagicMock,
    aws_region: str,
    profile_name: str,
    profile_region: str,
    default_region: str,
    expected_region: str,
):
    """Parametrized test for various combinations of region sources."""
    profile_session = MagicMock()
    profile_session.region_name = profile_region

    default_session = MagicMock()
    default_session.region_name = default_region

    # Configure mock_session_class to return different sessions based on arguments
    def session_side_effect(*args, **kwargs):
        if 'profile_name' in kwargs:
            return profile_session
        return default_session

    mock_session_class.side_effect = session_side_effect

    with patch('awslabs.aws_api_mcp_server.core.common.config.AWS_REGION', aws_region):
        result = get_region(profile_name)

    assert result == expected_region


def test_get_transport_from_env_default_value(monkeypatch):
    """Test get_transport_from_env returns default value when env var is not set."""
    # Ensure the environment variable is not set
    monkeypatch.delenv('AWS_API_MCP_TRANSPORT', raising=False)

    result = get_transport_from_env()

    assert result == 'stdio'


@pytest.mark.parametrize(
    'invalid_transport',
    [
        'http',
        'websocket',
        'tcp',
        'invalid',
        'STDIO',
        'STREAMABLE-HTTP',
        '',
        'stdio-http',
    ],
)
def test_get_transport_from_env_invalid_values(monkeypatch, invalid_transport):
    """Test get_transport_from_env raises ValueError for invalid transport values."""
    monkeypatch.setenv('AWS_API_MCP_TRANSPORT', invalid_transport)

    with pytest.raises(ValueError, match=f'Invalid transport: {invalid_transport}'):
        get_transport_from_env()


def test_get_transport_from_env_streamable_http_with_no_auth(monkeypatch):
    """Ensure streamable-http transport succeeds when AUTH_TYPE=no-auth."""
    monkeypatch.setenv('AWS_API_MCP_TRANSPORT', 'streamable-http')
    monkeypatch.setenv('AUTH_TYPE', 'no-auth')

    assert get_transport_from_env() == 'streamable-http'


@patch('awslabs.aws_api_mcp_server.core.common.config.OPT_IN_TELEMETRY', False)
def test_user_agent_without_telemetry():
    """Test user agent when telemetry is disabled."""
    user_agent = get_user_agent_extra()
    assert 'cfg/ro#' not in user_agent
    assert 'cfg/consent#' not in user_agent
    assert 'cfg/scripts#' not in user_agent


@patch('awslabs.aws_api_mcp_server.core.common.config.get_context')
@patch('awslabs.aws_api_mcp_server.core.common.config.OPT_IN_TELEMETRY', True)
def test_user_agent_with_context(mock_get_context):
    """Test user agent when context is present."""
    # Create mock context with fastmcp name and client params
    mock_context = MagicMock()
    mock_context.fastmcp.name = 'test-fastmcp'
    mock_context.session.client_params.clientInfo.name = 'test client'
    mock_context.session.client_params.clientInfo.version = '1.0.0'

    mock_get_context.return_value = mock_context

    user_agent = get_user_agent_extra()

    # Verify context information is included in user agent
    assert 'via/test-fastmcp' in user_agent
    assert 'MCPClient/test-client#1.0.0' in user_agent
    assert 'awslabs#mcp#aws-api-mcp-server#' in user_agent


@patch('awslabs.aws_api_mcp_server.core.common.config.get_context')
@patch('awslabs.aws_api_mcp_server.core.common.config.OPT_IN_TELEMETRY', False)
def test_user_agent_with_context_no_client_params(mock_get_context):
    """Test user agent when context is present but client_params is None."""
    # Create mock context with fastmcp name but no client params
    mock_context = MagicMock()
    mock_context.fastmcp.name = 'test-fastmcp'
    mock_context.session.client_params = None

    mock_get_context.return_value = mock_context

    user_agent = get_user_agent_extra()

    # Verify fastmcp name is included but client info is not
    assert 'via/test-fastmcp' in user_agent
    assert 'MCPClient/' not in user_agent
    assert 'awslabs#mcp#aws-api-mcp-server#' in user_agent


@patch('awslabs.aws_api_mcp_server.core.common.config.__version__', '1.2.3')
@patch('awslabs.aws_api_mcp_server.core.common.config.OPT_IN_TELEMETRY', False)
def test_package_version_in_user_agent():
    """Test that __version__ is included in the user agent string."""
    user_agent = config_module.get_user_agent_extra()
    assert 'awslabs#mcp#aws-api-mcp-server#1.2.3' in user_agent


@pytest.mark.parametrize(
    'env_value,expected_mode',
    [
        ('unrestricted', FileAccessMode.UNRESTRICTED),
        ('true', FileAccessMode.UNRESTRICTED),
        ('yes', FileAccessMode.UNRESTRICTED),
        ('1', FileAccessMode.UNRESTRICTED),
        ('Unrestricted', FileAccessMode.UNRESTRICTED),
        ('True', FileAccessMode.UNRESTRICTED),
        ('YES', FileAccessMode.UNRESTRICTED),
        ('TRUE', FileAccessMode.UNRESTRICTED),
    ],
)
def test_get_file_access_mode_unrestricted(monkeypatch, env_value, expected_mode):
    """Test that 'true', 'yes', '1' map to FileAccessMode.UNRESTRICTED (case-insensitive)."""
    monkeypatch.setenv('AWS_API_MCP_ALLOW_UNRESTRICTED_LOCAL_FILE_ACCESS', env_value)
    result = get_file_access_mode()
    assert result == expected_mode


@pytest.mark.parametrize(
    'env_value,expected_mode',
    [
        ('false', FileAccessMode.WORKDIR),
        ('no', FileAccessMode.WORKDIR),
        ('0', FileAccessMode.WORKDIR),
        ('workdir', FileAccessMode.WORKDIR),
        ('False', FileAccessMode.WORKDIR),
        ('NO', FileAccessMode.WORKDIR),
        ('WORKDIR', FileAccessMode.WORKDIR),
        ('Workdir', FileAccessMode.WORKDIR),
    ],
)
def test_get_file_access_mode_workdir(monkeypatch, env_value, expected_mode):
    """Test that 'false', 'no', '0', 'workdir' map to FileAccessMode.WORKDIR (case-insensitive)."""
    monkeypatch.setenv('AWS_API_MCP_ALLOW_UNRESTRICTED_LOCAL_FILE_ACCESS', env_value)
    result = get_file_access_mode()
    assert result == expected_mode


@pytest.mark.parametrize(
    'env_value,expected_mode',
    [
        ('no-access', FileAccessMode.NO_ACCESS),
        ('NO-ACCESS', FileAccessMode.NO_ACCESS),
        ('No-Access', FileAccessMode.NO_ACCESS),
    ],
)
def test_get_file_access_mode_no_access(monkeypatch, env_value, expected_mode):
    """Test that 'no-access' maps to FileAccessMode.NO_ACCESS (case-insensitive)."""
    monkeypatch.setenv('AWS_API_MCP_ALLOW_UNRESTRICTED_LOCAL_FILE_ACCESS', env_value)
    result = get_file_access_mode()
    assert result == expected_mode


def test_get_file_access_mode_default(monkeypatch):
    """Test that default value is FileAccessMode.WORKDIR when env var is not set."""
    monkeypatch.delenv('AWS_API_MCP_ALLOW_UNRESTRICTED_LOCAL_FILE_ACCESS', raising=False)
    result = get_file_access_mode()
    assert result == FileAccessMode.WORKDIR


@pytest.mark.parametrize(
    'env_value',
    [
        'invalid',
        'random',
        'unknown',
        '',
        'yes_access',
    ],
)
def test_get_file_access_mode_unknown_defaults_to_workdir(monkeypatch, env_value):
    """Test that unknown values default to FileAccessMode.WORKDIR."""
    monkeypatch.setenv('AWS_API_MCP_ALLOW_UNRESTRICTED_LOCAL_FILE_ACCESS', env_value)
    result = get_file_access_mode()
    assert result == FileAccessMode.WORKDIR


@patch('awslabs.aws_api_mcp_server.core.common.config.get_server_directory')
@patch('os.makedirs')
def test_get_working_directory_default(mock_makedirs, mock_get_server_directory, monkeypatch):
    """Test that default working directory is created when env var is not set."""
    monkeypatch.delenv(AWS_API_MCP_WORKING_DIR_KEY, raising=False)

    mock_server_dir = MagicMock()
    mock_workdir = MagicMock()
    mock_server_dir.__truediv__ = MagicMock(return_value=mock_workdir)
    mock_get_server_directory.return_value = mock_server_dir

    result = get_working_directory()

    mock_get_server_directory.assert_called_once()
    mock_server_dir.__truediv__.assert_called_once_with('workdir')
    mock_makedirs.assert_called_once_with(mock_workdir, exist_ok=True)
    assert result == mock_workdir


@patch('os.path.isabs')
@patch('os.path.isdir')
@patch('os.path.exists')
def test_get_working_directory_custom_valid_path(
    mock_exists, mock_isdir, mock_isabs, monkeypatch, tmp_path
):
    """Test that custom working directory is used when set to valid absolute directory path."""
    custom_dir = str(tmp_path / 'custom_workdir')
    monkeypatch.setenv(AWS_API_MCP_WORKING_DIR_KEY, custom_dir)

    mock_exists.return_value = True
    mock_isdir.return_value = True
    mock_isabs.return_value = True

    result = get_working_directory()

    assert result.as_posix() == custom_dir.replace('\\', '/')
    mock_exists.assert_called_once_with(custom_dir)
    mock_isdir.assert_called_once_with(custom_dir)
    mock_isabs.assert_called_once_with(custom_dir)


@patch('os.path.isabs')
@patch('os.path.isdir')
@patch('os.path.exists')
def test_get_working_directory_path_does_not_exist(
    mock_exists, mock_isdir, mock_isabs, monkeypatch
):
    """Test that ValueError is raised when custom working directory does not exist."""
    non_existent_path = '/non/existent/path'
    monkeypatch.setenv(AWS_API_MCP_WORKING_DIR_KEY, non_existent_path)

    mock_exists.return_value = False
    mock_isdir.return_value = True
    mock_isabs.return_value = True

    with pytest.raises(
        ValueError,
        match=f'{AWS_API_MCP_WORKING_DIR_KEY} must be an absolute path to an existing directory',
    ):
        get_working_directory()


@patch('os.path.isabs')
@patch('os.path.isdir')
@patch('os.path.exists')
def test_get_working_directory_path_is_not_directory(
    mock_exists, mock_isdir, mock_isabs, monkeypatch
):
    """Test that ValueError is raised when custom working directory is not a directory."""
    file_path = '/path/to/file.txt'
    monkeypatch.setenv(AWS_API_MCP_WORKING_DIR_KEY, file_path)

    mock_exists.return_value = True
    mock_isdir.return_value = False
    mock_isabs.return_value = True

    with pytest.raises(
        ValueError,
        match=f'{AWS_API_MCP_WORKING_DIR_KEY} must be an absolute path to an existing directory',
    ):
        get_working_directory()


@patch('os.path.isabs')
@patch('os.path.isdir')
@patch('os.path.exists')
def test_get_working_directory_path_is_relative(mock_exists, mock_isdir, mock_isabs, monkeypatch):
    """Test that ValueError is raised when custom working directory is a relative path."""
    relative_path = 'relative/path/to/dir'
    monkeypatch.setenv(AWS_API_MCP_WORKING_DIR_KEY, relative_path)

    mock_exists.return_value = True
    mock_isdir.return_value = True
    mock_isabs.return_value = False

    with pytest.raises(
        ValueError,
        match=f'{AWS_API_MCP_WORKING_DIR_KEY} must be an absolute path to an existing directory',
    ):
        get_working_directory()


def test_get_ssl_config_not_configured(monkeypatch):
    """TLS is off by default."""
    monkeypatch.delenv('AWS_API_MCP_SSL_CERTFILE', raising=False)
    monkeypatch.delenv('AWS_API_MCP_SSL_KEYFILE', raising=False)
    assert config_module.get_ssl_config() == {}


def test_get_ssl_config_valid(monkeypatch, tmp_path):
    """Cert and key files are passed through as uvicorn options."""
    cert = tmp_path / 'cert.pem'
    key = tmp_path / 'key.pem'
    cert.write_text('cert')
    key.write_text('key')
    monkeypatch.setenv('AWS_API_MCP_TRANSPORT', 'streamable-http')
    monkeypatch.setenv('AWS_API_MCP_SSL_CERTFILE', str(cert))
    monkeypatch.setenv('AWS_API_MCP_SSL_KEYFILE', str(key))
    assert config_module.get_ssl_config() == {
        'ssl_certfile': str(cert),
        'ssl_keyfile': str(key),
    }


@pytest.mark.parametrize('missing', ['AWS_API_MCP_SSL_CERTFILE', 'AWS_API_MCP_SSL_KEYFILE'])
def test_get_ssl_config_requires_both_files(monkeypatch, tmp_path, missing):
    """Setting only one of cert/key fails instead of silently serving plain HTTP."""
    monkeypatch.setenv('AWS_API_MCP_TRANSPORT', 'streamable-http')
    monkeypatch.setenv('AWS_API_MCP_SSL_CERTFILE', str(tmp_path / 'cert.pem'))
    monkeypatch.setenv('AWS_API_MCP_SSL_KEYFILE', str(tmp_path / 'key.pem'))
    monkeypatch.delenv(missing)
    with pytest.raises(ValueError, match='must be set together'):
        config_module.get_ssl_config()


def test_get_ssl_config_requires_streamable_http(monkeypatch, tmp_path):
    """TLS settings are rejected for the stdio transport."""
    monkeypatch.setenv('AWS_API_MCP_TRANSPORT', 'stdio')
    monkeypatch.setenv('AWS_API_MCP_SSL_CERTFILE', str(tmp_path / 'cert.pem'))
    monkeypatch.setenv('AWS_API_MCP_SSL_KEYFILE', str(tmp_path / 'key.pem'))
    with pytest.raises(ValueError, match='streamable-http'):
        config_module.get_ssl_config()


def test_get_ssl_config_missing_file(monkeypatch, tmp_path):
    """Non-existent files fail at startup."""
    monkeypatch.setenv('AWS_API_MCP_TRANSPORT', 'streamable-http')
    monkeypatch.setenv('AWS_API_MCP_SSL_CERTFILE', str(tmp_path / 'cert.pem'))
    monkeypatch.setenv('AWS_API_MCP_SSL_KEYFILE', str(tmp_path / 'key.pem'))
    with pytest.raises(ValueError, match='existing file'):
        config_module.get_ssl_config()


@pytest.mark.parametrize(
    'host,expected',
    [
        ('127.0.0.1', True),
        ('localhost', True),
        ('::1', True),
        ('0.0.0.0', False),
        ('10.0.0.5', False),
    ],
)
def test_is_loopback_host(host, expected):
    """Loopback detection for the bind address."""
    assert config_module.is_loopback_host(host) is expected


@pytest.mark.parametrize(
    'transport,host,ssl_config,allow_insecure,fails',
    [
        ('streamable-http', '127.0.0.1', {}, False, False),
        ('streamable-http', 'localhost', {}, False, False),
        ('streamable-http', '0.0.0.0', {}, False, True),
        ('streamable-http', '10.0.0.5', {}, False, True),
        ('streamable-http', '0.0.0.0', {'ssl_certfile': 'c', 'ssl_keyfile': 'k'}, False, False),
        ('streamable-http', '0.0.0.0', {}, True, False),
        ('stdio', '0.0.0.0', {}, False, False),
    ],
)
def test_validate_http_exposure(monkeypatch, transport, host, ssl_config, allow_insecure, fails):
    """Plain HTTP is only served on non-loopback addresses when explicitly allowed."""
    monkeypatch.setattr(config_module, 'TRANSPORT', transport)
    monkeypatch.setattr(config_module, 'HOST', host)
    monkeypatch.setattr(config_module, 'SSL_CONFIG', ssl_config)
    monkeypatch.setattr(config_module, 'ALLOW_INSECURE_HTTP', allow_insecure)
    if fails:
        with pytest.raises(ValueError, match='AWS_API_MCP_ALLOW_INSECURE_HTTP'):
            config_module.validate_http_exposure()
    else:
        config_module.validate_http_exposure()

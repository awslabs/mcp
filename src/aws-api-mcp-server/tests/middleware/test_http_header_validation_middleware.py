import pytest
from awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware import (
    HTTPHeaderValidationMiddleware,
)
from fastmcp.exceptions import ClientError
from unittest.mock import AsyncMock, MagicMock, patch


@pytest.mark.parametrize(
    'origin_value,allowed_origins',
    [
        ('http://example.com', 'http://example.com'),  # Exact match
        ('https://example.com:3000', 'https://example.com'),  # With port
        ('http://example.com', 'http://example.com,http://other.com'),  # Multiple allowed origins
        ('http://other.com', 'http://example.com,http://other.com'),  # Second in list
        ('https://example.com', '*'),  # Wildcard
        ('http://any-domain.com', '*'),  # Wildcard allows any
        ('http://localhost:3000', 'http://localhost:3000'),  # Configured entry with port
        ('http://localhost', 'http://localhost:3000'),  # Port stripped on configured entry
        ('http://localhost:3000', 'http://localhost'),  # Scheme specified, any port allowed
        ('http://localhost', 'http://localhost'),  # Scheme specified, exact match
        ('http://localhost:3000', 'localhost'),  # Bare hostname in ALLOWED_ORIGINS
        ('https://localhost', 'localhost'),  # Bare hostname matches https
        ('http://127.0.0.1:8000', '127.0.0.1'),  # Default bare IP in ALLOWED_ORIGINS
        ('http://localhost:3000', 'localhost:3000'),  # Bare hostname with port
        (
            'http://localhost:3000',
            ' http://localhost:3000 , https://example.com:8443 ',
        ),  # Whitespace around comma-separated entries
        (
            'https://example.com:8443',
            ' http://localhost:3000 , https://example.com:8443 ',
        ),  # Second entry with whitespace and port
        ('HTTP://LOCALHOST:3000', 'http://localhost:3000'),  # Case-insensitive incoming
        ('http://localhost:3000', 'HTTP://LOCALHOST:3000'),  # Case-insensitive configured
        ('http://[::1]:3000', 'http://[::1]:8000'),  # IPv6 origin with port
        ('http://[::1]:3000', '::1'),  # IPv6 bare hostname in ALLOWED_ORIGINS
        ('http://[::1]:3000', '[::1]:8000'),  # Bracketed IPv6 bare hostname with port
        ('http://localhost:3000', ' , http://localhost:3000 , '),  # Blank entries ignored
    ],
)
@patch('awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.get_http_headers')
@pytest.mark.asyncio
async def test_origin_header_validation_passes(
    mock_get_headers: MagicMock,
    origin_value: str,
    allowed_origins: str,
):
    """Test origin header validation passes for allowed origins."""
    mock_get_headers.return_value = {'origin': origin_value}

    middleware = HTTPHeaderValidationMiddleware()
    context = MagicMock()
    call_next = AsyncMock(return_value='success')

    with patch(
        'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_ORIGINS',
        allowed_origins,
    ):
        result = await middleware.on_request(context, call_next)
        assert result == 'success'
        call_next.assert_called_once_with(context)


@pytest.mark.parametrize(
    'origin_value,allowed_origins',
    [
        ('http://forbidden.com', 'http://example.com'),  # Not in allowed list
        ('http://forbidden.com', 'http://example.com,http://other.com'),  # Not in multiple allowed
        ('http://sub.example.com', 'http://example.com'),  # Subdomain not matched
        ('http://evil.com:3000', 'http://localhost:3000'),  # Different host, same port
        ('https://localhost', 'http://localhost'),  # Scheme mismatch when scheme specified
        ('https://localhost:3000', 'http://localhost:3000'),  # Scheme mismatch with port
        ('http://localhost.evil.com', 'localhost'),  # Prefix/subdomain spoof on bare host
        ('localhost', 'localhost'),  # Malformed Origin header without scheme
        ('null', 'localhost'),  # Opaque null origin rejected
        ('null', 'http://localhost'),  # Opaque null origin rejected
        ('http://', 'http://localhost'),  # Missing hostname rejected
        ('http://user@localhost', 'http://localhost'),  # Userinfo rejected
        ('http://localhost/path', 'http://localhost'),  # Path in Origin rejected
        ('http://localhost:notaport', 'http://localhost'),  # Invalid port rejected
        ('http://localhost', ' , , '),  # Blank/comma-only allowed list rejects
    ],
)
@patch('awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.get_http_headers')
@pytest.mark.asyncio
async def test_origin_header_validation_fails(
    mock_get_headers: MagicMock,
    origin_value: str,
    allowed_origins: str,
):
    """Test origin header validation fails for disallowed origins."""
    mock_get_headers.return_value = {'origin': origin_value}

    middleware = HTTPHeaderValidationMiddleware()
    context = MagicMock()
    call_next = AsyncMock(return_value='success')

    with patch(
        'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_ORIGINS',
        allowed_origins,
    ):
        with pytest.raises(ClientError, match='Origin header validation failed'):
            await middleware.on_request(context, call_next)
        call_next.assert_not_called()


@pytest.mark.parametrize(
    'host_value,allowed_hosts',
    [
        ('example.com', 'example.com'),  # Exact match
        ('example.com:8080', 'example.com'),  # With port
        ('example.com', 'example.com,other.com'),  # Multiple allowed hosts
        ('other.com', 'example.com,other.com'),  # Second in list
        ('example.com', '*'),  # Wildcard
        ('any-domain.com', '*'),  # Wildcard allows any
        ('127.0.0.1', '127.0.0.1'),  # IP address
        ('localhost:3000', 'localhost'),  # localhost with port
        ('10.0.0.5:3429', '127.0.0.1,localhost,10.0.0.5:3429'),  # Configured host with port
        ('10.0.0.5', '127.0.0.1,localhost,10.0.0.5:3429'),  # Bare incoming host vs configured port
        ('10.0.0.5:3429', ' 127.0.0.1 , 10.0.0.5:3429 '),  # Whitespace around entries
        ('EXAMPLE.COM:8080', 'example.com'),  # Case-insensitive incoming
        ('example.com:8080', 'EXAMPLE.COM:9000'),  # Case-insensitive configured with port
        ('[::1]:8000', '[::1]:8000'),  # IPv6 with brackets and port
        ('[::1]:8000', '::1'),  # IPv6 incoming vs bare IPv6 configured
        ('[::1]', '[::1]:8000'),  # IPv6 without port vs configured with port
    ],
)
@patch('awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.get_http_headers')
@pytest.mark.asyncio
async def test_host_header_validation_passes(
    mock_get_headers: MagicMock,
    host_value: str,
    allowed_hosts: str,
):
    """Test host header validation passes for allowed hosts."""
    # No origin header, only host
    mock_get_headers.return_value = {'host': host_value}

    middleware = HTTPHeaderValidationMiddleware()
    context = MagicMock()
    call_next = AsyncMock(return_value='success')

    with patch(
        'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_HOSTS',
        allowed_hosts,
    ):
        result = await middleware.on_request(context, call_next)
        assert result == 'success'
        call_next.assert_called_once_with(context)


@pytest.mark.parametrize(
    'host_value,allowed_hosts',
    [
        ('forbidden.com', 'example.com'),  # Not in allowed list
        ('malicious.com', '127.0.0.1'),
        ('other.com:8080', 'example.com'),
        ('forbidden.com', 'example.com,other.com'),  # Not in multiple allowed
        ('sub.example.com', 'example.com'),  # Subdomain not matched
        ('10.0.0.6:3429', '127.0.0.1,localhost,10.0.0.5:3429'),  # Different IP, same port
        ('example.com:notaport', 'example.com'),  # Malformed port
        ('example.com:8080:9090', 'example.com'),  # Multiple colons non-IPv6
        ('example.com/path', 'example.com'),  # Path in Host header
        ('user@example.com', 'example.com'),  # Userinfo in Host header
        ('example.com', ''),  # Empty allowed hosts
        ('example.com', ' , , '),  # Blank/comma-only allowed hosts
    ],
)
@patch('awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.get_http_headers')
@pytest.mark.asyncio
async def test_host_header_validation_fails(
    mock_get_headers: MagicMock,
    host_value: str,
    allowed_hosts: str,
):
    """Test host header validation fails for disallowed hosts."""
    # No origin header, only host
    mock_get_headers.return_value = {'host': host_value}

    middleware = HTTPHeaderValidationMiddleware()
    context = MagicMock()
    call_next = AsyncMock(return_value='success')

    with patch(
        'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_HOSTS',
        allowed_hosts,
    ):
        with pytest.raises(ClientError, match='Host header validation failed'):
            await middleware.on_request(context, call_next)
        call_next.assert_not_called()


@patch('awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.get_http_headers')
@pytest.mark.asyncio
async def test_both_headers_validated_independently(mock_get_headers: MagicMock):
    """Test that both host and origin headers are validated independently."""
    # Both headers present
    mock_get_headers.return_value = {
        'origin': 'http://example.com',
        'host': 'example.com',
    }

    middleware = HTTPHeaderValidationMiddleware()
    context = MagicMock()
    call_next = AsyncMock(return_value='success')

    with (
        patch(
            'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_ORIGINS',
            'http://example.com',
        ),
        patch(
            'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_HOSTS',
            'example.com',
        ),
    ):
        # Both should pass validation
        result = await middleware.on_request(context, call_next)
        assert result == 'success'
        call_next.assert_called_once_with(context)


@patch('awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.get_http_headers')
@pytest.mark.asyncio
async def test_host_fails_validation_when_both_present(mock_get_headers: MagicMock):
    """Test that host validation fails even when origin is valid."""
    # Both headers present, origin valid but host invalid
    mock_get_headers.return_value = {
        'origin': 'http://example.com',
        'host': 'malicious.com',
    }

    middleware = HTTPHeaderValidationMiddleware()
    context = MagicMock()
    call_next = AsyncMock(return_value='success')

    with (
        patch(
            'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_ORIGINS',
            'http://example.com',
        ),
        patch(
            'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_HOSTS',
            'example.com',
        ),
    ):
        # Should fail on host validation
        with pytest.raises(ClientError, match='Host header validation failed'):
            await middleware.on_request(context, call_next)
        call_next.assert_not_called()


@patch('awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.get_http_headers')
@pytest.mark.asyncio
async def test_origin_fails_validation_when_both_present(mock_get_headers: MagicMock):
    """Test that origin validation fails even when host is valid."""
    # Both headers present, host valid but origin invalid
    mock_get_headers.return_value = {
        'origin': 'http://malicious.com',
        'host': 'example.com',
    }

    middleware = HTTPHeaderValidationMiddleware()
    context = MagicMock()
    call_next = AsyncMock(return_value='success')

    with (
        patch(
            'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_ORIGINS',
            'http://example.com',
        ),
        patch(
            'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_HOSTS',
            'example.com',
        ),
    ):
        # Should fail on origin validation
        with pytest.raises(ClientError, match='Origin header validation failed'):
            await middleware.on_request(context, call_next)
        call_next.assert_not_called()


@patch('awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.get_http_headers')
@pytest.mark.asyncio
async def test_no_origin_or_host_headers(mock_get_headers: MagicMock):
    """Test that request passes through when neither origin nor host headers are present."""
    mock_get_headers.return_value = {}

    middleware = HTTPHeaderValidationMiddleware()
    context = MagicMock()
    call_next = AsyncMock(return_value='success')

    result = await middleware.on_request(context, call_next)
    assert result == 'success'
    call_next.assert_called_once_with(context)


@pytest.mark.parametrize(
    'origin_with_port,expected_origin',
    [
        ('http://example.com:3000', 'http://example.com'),
        ('https://example.com:8080', 'https://example.com'),
        ('http://localhost:5000', 'http://localhost'),
        ('http://192.168.1.1:8000', 'http://192.168.1.1'),
        ('https://example.com', 'https://example.com'),
    ],
)
@patch('awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.get_http_headers')
@pytest.mark.asyncio
async def test_port_removal_from_origin(
    mock_get_headers: MagicMock,
    origin_with_port: str,
    expected_origin: str,
):
    """Test that port is correctly removed from origin before validation."""
    mock_get_headers.return_value = {'origin': origin_with_port}

    middleware = HTTPHeaderValidationMiddleware()
    context = MagicMock()
    call_next = AsyncMock(return_value='success')

    with patch(
        'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_ORIGINS',
        expected_origin,
    ):
        result = await middleware.on_request(context, call_next)
        assert result == 'success'
        call_next.assert_called_once_with(context)


@patch('awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.get_http_headers')
@pytest.mark.asyncio
async def test_empty_allowed_origins(mock_get_headers: MagicMock):
    """Test behavior when ALLOWED_ORIGINS is empty."""
    mock_get_headers.return_value = {'origin': 'http://example.com'}

    middleware = HTTPHeaderValidationMiddleware()
    context = MagicMock()
    call_next = AsyncMock()

    with patch(
        'awslabs.aws_api_mcp_server.middleware.http_header_validation_middleware.ALLOWED_ORIGINS',
        '',
    ):
        # Should fail validation with empty allowed origins
        with pytest.raises(ClientError, match='Origin header validation failed'):
            await middleware.on_request(context, call_next)

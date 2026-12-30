"""Integration test: start the real HTTP server with TLS and talk to it over the network."""

import datetime
import httpx
import ipaddress
import os
import pytest
import socket
import ssl
import subprocess
import sys
import textwrap
import time


x509 = pytest.importorskip('cryptography.x509')
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402


INITIALIZE_REQUEST = {
    'jsonrpc': '2.0',
    'id': 1,
    'method': 'initialize',
    'params': {
        'protocolVersion': '2025-06-18',
        'capabilities': {},
        'clientInfo': {'name': 'tls-integration-test', 'version': '1'},
    },
}
MCP_HEADERS = {
    'Accept': 'application/json, text/event-stream',
    'Content-Type': 'application/json',
}

SERVER_SCRIPT = textwrap.dedent(
    """
    from unittest.mock import MagicMock, patch

    with patch(
        'awslabs.aws_api_mcp_server.server.get_read_only_operations', return_value=MagicMock()
    ):
        from awslabs.aws_api_mcp_server.server import main

        main()
    """
)


def _write_self_signed_cert(directory):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName('localhost'), x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / 'cert.pem'
    key_path = directory / 'key.pem'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def _free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def _start_server(env_overrides, tmp_path):
    port = _free_port()
    env = {
        **os.environ,
        'AWS_REGION': 'us-east-1',
        'AWS_API_MCP_TRANSPORT': 'streamable-http',
        'AWS_API_MCP_HOST': '127.0.0.1',
        'AWS_API_MCP_PORT': str(port),
        'AWS_API_MCP_WORKING_DIR': str(tmp_path),
        'AWS_API_MCP_SUPPRESS_DEPRECATION_WARNING': 'true',
        'AUTH_TYPE': 'no-auth',
        **env_overrides,
    }
    process = subprocess.Popen(
        [sys.executable, '-c', SERVER_SCRIPT],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return process, port


def _wait_until_listening(process, port, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f'server exited early with code {process.returncode}')
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.2)
    raise AssertionError('server did not start listening in time')


def _stop(process):
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def test_server_serves_https_when_tls_is_configured(tmp_path):
    """The MCP endpoint answers over HTTPS with the configured certificate and not over HTTP."""
    cert_path, key_path = _write_self_signed_cert(tmp_path)
    process, port = _start_server(
        {
            'AWS_API_MCP_SSL_CERTFILE': str(cert_path),
            'AWS_API_MCP_SSL_KEYFILE': str(key_path),
            'AWS_API_MCP_ALLOWED_HOSTS': '127.0.0.1',
            'AWS_API_MCP_ALLOWED_ORIGINS': '127.0.0.1',
        },
        tmp_path,
    )
    try:
        _wait_until_listening(process, port)

        response = httpx.post(
            f'https://127.0.0.1:{port}/mcp',
            json=INITIALIZE_REQUEST,
            headers=MCP_HEADERS,
            verify=ssl.create_default_context(cafile=str(cert_path)),
        )
        assert response.status_code == 200
        assert 'serverInfo' in response.text

        with pytest.raises(httpx.ConnectError):
            httpx.post(
                f'https://127.0.0.1:{port}/mcp', json=INITIALIZE_REQUEST, headers=MCP_HEADERS
            )

        with pytest.raises(httpx.HTTPError):
            httpx.post(
                f'http://127.0.0.1:{port}/mcp',
                json=INITIALIZE_REQUEST,
                headers=MCP_HEADERS,
                timeout=5,
            )
    finally:
        _stop(process)


def test_server_serves_plain_http_without_tls_settings(tmp_path):
    """Without TLS settings the behavior is unchanged: plain HTTP on loopback."""
    process, port = _start_server(
        {'AWS_API_MCP_ALLOWED_HOSTS': '127.0.0.1', 'AWS_API_MCP_ALLOWED_ORIGINS': '127.0.0.1'},
        tmp_path,
    )
    try:
        _wait_until_listening(process, port)
        response = httpx.post(
            f'http://127.0.0.1:{port}/mcp', json=INITIALIZE_REQUEST, headers=MCP_HEADERS
        )
        assert response.status_code == 200
    finally:
        _stop(process)


def test_server_refuses_to_start_with_partial_tls_settings(tmp_path):
    """Only one of cert/key set must fail at startup instead of silently serving HTTP."""
    cert_path, _ = _write_self_signed_cert(tmp_path)
    process, _ = _start_server({'AWS_API_MCP_SSL_CERTFILE': str(cert_path)}, tmp_path)
    try:
        assert process.wait(timeout=30) != 0
    finally:
        _stop(process)


def test_server_refuses_to_start_on_non_loopback_host_without_tls(tmp_path):
    """The real server exits instead of serving plain HTTP on a non-loopback address."""
    process, port = _start_server({'AWS_API_MCP_HOST': '0.0.0.0'}, tmp_path)
    try:
        assert process.wait(timeout=30) != 0
        with pytest.raises(OSError):
            socket.create_connection(('127.0.0.1', port), timeout=0.5)
    finally:
        _stop(process)

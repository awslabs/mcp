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
"""The server's log messages hold no credential, not even in part, as OBSERVABILITY.md promises."""

import httpx
import json
import pytest
import threading
from awslabs.openapi_mcp_server import logger
from awslabs.openapi_mcp_server.api.config import load_config
from awslabs.openapi_mcp_server.auth import auth_factory
from awslabs.openapi_mcp_server.auth.auth_provider import NullAuthProvider
from awslabs.openapi_mcp_server.server import create_mcp_server_async
from awslabs.openapi_mcp_server.utils.error_handler import safe_request
from awslabs.openapi_mcp_server.utils.http_client import HttpClientFactory
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace


SPEC = {
    'openapi': '3.0.0',
    'info': {'title': 'Pets', 'version': '1.0.0'},
    'paths': {
        '/pets': {'get': {'operationId': 'listPets', 'responses': {'200': {'description': 'ok'}}}}
    },
}


def fake(prefix, parts=3):
    """Build a credential such as ab01-ab02-ab03, which no other part of the log looks like."""
    return '-'.join(f'{prefix}{number:02}' for number in range(1, parts + 1))


CREDENTIAL_HEADERS = [
    ('Authorization', 'Bearer ', fake('st')),
    ('Authorization', 'Bearer ', fake('lt', parts=8)),
    ('Authorization', 'Basic ', fake('ba')),
    ('X-Partner-Key', '', fake('pk')),
    ('Cookie', 'session=', fake('ck')),
]


@pytest.fixture
def log():
    """Collect everything the server logs, down to DEBUG."""
    lines = []
    handler = logger.add(lines.append, level='DEBUG', format='{message}')
    yield lines
    logger.remove(handler)


@pytest.fixture
def api(monkeypatch):
    """Serve SPEC at /openapi.json on a loopback port and answer 500 anywhere else."""
    monkeypatch.setenv('no_proxy', '*')

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps(SPEC).encode()
            self.send_response(200 if self.path.startswith('/openapi.json') else 500)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{server.server_address[1]}'
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def assert_not_logged(credential, log):
    """Fail when the log holds the credential or any six characters in a row of it."""
    text = ''.join(log)
    pieces = [credential[i : i + 6] for i in range(len(credential) - 5)]
    assert pieces
    assert [piece for piece in pieces if piece in text] == []


@pytest.mark.parametrize('name, prefix, credential', CREDENTIAL_HEADERS)
def test_client_headers(log, name, prefix, credential):
    """Creating a client logs the header names but no credential."""
    HttpClientFactory.create_client(
        'https://api.example.com',
        headers={name: prefix + credential, 'Accept': 'application/json'},
    )

    line = next(line for line in log if 'Creating client with headers' in line)
    assert name in line
    assert 'application/json' in line
    assert_not_logged(credential, log)


def test_session_manager_token(log):
    """A token taken from a session manager is used but not logged."""
    token = fake('sm')
    auth = httpx.Auth()
    auth.session_manager = SimpleNamespace(get_access_token=lambda: token)

    client = HttpClientFactory.create_client('https://api.example.com', auth=auth)

    assert client.headers['Authorization'] == f'Bearer {token}'
    assert 'Session manager has access token: True' in ''.join(log)
    assert_not_logged(token, log)


@pytest.mark.parametrize('name, prefix, credential', CREDENTIAL_HEADERS)
async def test_safe_request(log, name, prefix, credential):
    """A request logs the names of its headers and parameters but no credential."""
    sent = []
    transport = httpx.MockTransport(lambda request: sent.append(request) or httpx.Response(200))
    async with httpx.AsyncClient(transport=transport) as client:
        await safe_request(
            client,
            'GET',
            f'https://api.example.com/pets?token={fake("ut")}',
            headers={name: prefix + credential},
            params={'api_key': fake('qp')},
        )

    assert sent[0].headers[name] == prefix + credential
    assert sent[0].url.params['api_key'] == fake('qp')
    line = next(line for line in log if 'Making HTTP request' in line)
    assert name in line
    assert 'api_key' in line
    for value in (credential, fake('ut'), fake('qp')):
        assert_not_logged(value, log)


async def test_server_start(log, api, monkeypatch):
    """Starting the server with every kind of configured credential logs none of them."""
    monkeypatch.setattr(auth_factory, '_AUTH_PROVIDERS', {'none': NullAuthProvider})
    header, other_header = 'X-Partner-Key', 'X-Other-Key'
    config = load_config(
        SimpleNamespace(
            api_url=f'https://demo:{fake("up")}@api.example.com',
            spec_url=f'{api}/openapi.json?version=2&api_key={fake("sq")}',
            auth_type='api_key',
            auth_api_key=fake('hk'),
            auth_api_key_name=header,
            additional_specs=json.dumps(
                [
                    {
                        'name': 'partner',
                        'spec_url': f'{api}/openapi.json?token={fake("xq")}',
                        'base_url': api,
                        'auth_type': 'api_key',
                        'auth_api_key': fake('xk'),
                        'auth_api_key_name': other_header,
                    },
                    json.dumps({'name': 'quoted twice', 'auth_token': fake('dq')}),
                ]
            ),
            allow_insecure_http=True,
            allow_private_networks=True,
        )
    )

    await create_mcp_server_async(config)

    for prefix in ('up', 'sq', 'hk', 'xq', 'xk', 'dq'):
        assert_not_logged(fake(prefix), log)
    text = ''.join(log)
    assert 'Added additional spec: partner' in text
    assert 'Skipping non-dict additional spec entry: str' in text
    for name in (header, other_header, f'{api}/openapi.json?version=', '&api_key='):
        assert name in text


async def test_failed_spec_fetch(log, api, monkeypatch):
    """The errors and the traceback of a failed spec fetch do not repeat a key from its URL."""
    monkeypatch.setattr('awslabs.openapi_mcp_server.utils.openapi.time.sleep', lambda _: None)
    config = load_config(
        SimpleNamespace(
            spec_url=f'{api}/missing.json?api_key={fake("sq")}',
            allow_insecure_http=True,
            allow_private_networks=True,
        )
    )

    with pytest.raises(SystemExit):
        await create_mcp_server_async(config)

    text = ''.join(log)
    assert 'All retry attempts failed' in text
    assert 'Traceback (most recent call last)' in text
    assert '/missing.json?api_key=' in text
    assert_not_logged(fake('sq'), log)

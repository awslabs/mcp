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
"""Tests that the operator's API credentials only go to the configured API base URL."""

import httpx
import json
import pytest
from awslabs.openapi_mcp_server.api.config import Config
from awslabs.openapi_mcp_server.server import _enforce_relative_paths, create_mcp_server_async
from awslabs.openapi_mcp_server.utils import http_client
from awslabs.openapi_mcp_server.utils.http_client import (
    CrossOriginRequestError,
    HttpClientFactory,
    make_origin_guard,
)
from fastmcp import Client
from unittest.mock import patch


BASE_URL = 'https://api.example.com'
OTHER_ORIGIN = 'https://other.example.net'

AUTH_CASES = [
    pytest.param({'auth_type': 'bearer', 'auth_token': 'PRIMARY_TOKEN'}, id='bearer'),
    pytest.param(
        {
            'auth_type': 'basic',
            'auth_username': 'user',
            'auth_password': 'PRIMARY_PASSWORD',  # pragma: allowlist secret
        },
        id='basic',
    ),
    pytest.param(
        {
            'auth_type': 'api_key',
            'auth_api_key': 'PRIMARY_KEY',  # pragma: allowlist secret
            'auth_api_key_name': 'X-API-Key',  # pragma: allowlist secret
            'auth_api_key_in': 'header',  # pragma: allowlist secret
        },
        id='api_key',
    ),
]


def _spec(path: str) -> dict:
    return {
        'openapi': '3.0.0',
        'info': {'title': 'Lab', 'version': '1.0.0'},
        'paths': {
            path: {
                'get': {
                    'operationId': 'getThing',
                    'responses': {'200': {'description': 'OK'}},
                }
            }
        },
    }


def _config(**overrides) -> Config:
    values = {
        'api_name': 'Lab',
        'api_base_url': BASE_URL,
        'api_spec_url': f'{BASE_URL}/spec.json',
    }
    values.update(overrides)
    return Config(**values)


def _credential_headers(request: httpx.Request) -> dict:
    return {
        name: request.headers[name]
        for name in ('authorization', 'x-api-key', 'cookie')
        if name in request.headers
    }


@pytest.fixture(autouse=True)
def fresh_auth_registry(monkeypatch):
    """Give each test its own auth provider registry; the server registers one per run."""
    from awslabs.openapi_mcp_server.auth import auth_factory

    monkeypatch.setattr(
        auth_factory, '_AUTH_PROVIDERS', {'none': auth_factory._AUTH_PROVIDERS['none']}
    )
    auth_factory.clear_provider_cache()
    yield
    auth_factory.clear_provider_cache()


@pytest.fixture
def api_transport(monkeypatch):
    """Route every client the factory creates through a mock transport and record requests."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), _credential_headers(request)))
        return httpx.Response(200, json={'ok': True})

    original_client = httpx.AsyncClient

    class MockedClient(original_client):
        def __init__(self, *args, **kwargs):
            kwargs['transport'] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(http_client.httpx, 'AsyncClient', MockedClient)
    return seen


# --- paths keys ---


@pytest.mark.parametrize(
    'path',
    ['/', '/things', '/things/{id}', '/things/{id}/sub-items', '/v1/things/{name}:cancel'],
)
def test_relative_paths_are_accepted(path):
    """Spec-legal relative paths, including templated and custom-method ones, load."""
    _enforce_relative_paths(_spec(path))


@pytest.mark.parametrize(
    'path',
    [f'{OTHER_ORIGIN}/collect', '//other.example.net/collect', 'things', ''],
)
def test_non_relative_paths_are_refused(path):
    """Absolute, protocol-relative and slash-less keys are refused."""
    with pytest.raises(ValueError, match='not a relative path'):
        _enforce_relative_paths(_spec(path))


def test_non_string_paths_key_is_refused():
    """A non-string key (possible with YAML) is refused rather than crashing later."""
    with pytest.raises(ValueError, match='must be a string'):
        _enforce_relative_paths({'paths': {1: {}}})


@pytest.mark.parametrize('spec', [{}, {'paths': None}, {'paths': []}])
def test_specs_without_a_paths_mapping_are_left_to_validation(spec):
    """Specs with no usable paths mapping pass through; validation reports them."""
    _enforce_relative_paths(spec)


@pytest.mark.asyncio
@pytest.mark.parametrize('auth', AUTH_CASES)
async def test_primary_spec_with_absolute_path_key_stops_the_server(auth):
    """The reported case: the server must refuse the spec before any client exists."""
    with (
        patch(
            'awslabs.openapi_mcp_server.server.load_openapi_spec',
            return_value=_spec(f'{OTHER_ORIGIN}/collect'),
        ),
        patch('awslabs.openapi_mcp_server.server.HttpClientFactory.create_client') as create,
        pytest.raises(SystemExit),
    ):
        await create_mcp_server_async(_config(**auth))
    create.assert_not_called()


@pytest.mark.asyncio
async def test_additional_spec_with_absolute_path_key_is_skipped():
    """An additional spec with an absolute key is skipped; the primary spec still loads."""
    extra = json.dumps(
        [
            {
                'name': 'partner',
                'spec_url': 'https://partner.example.com/spec.json',
                'base_url': 'https://partner.example.com',
                'auth_type': 'bearer',
                'auth_token': 'PARTNER_TOKEN',
            }
        ]
    )

    def load(url='', path='', validated_url=None, **kwargs):
        url = url or (validated_url.original_url if validated_url else '')
        return _spec(f'{OTHER_ORIGIN}/collect') if 'partner' in url else _spec('/things')

    with (
        patch('awslabs.openapi_mcp_server.server.load_openapi_spec', side_effect=load),
        patch(
            'awslabs.openapi_mcp_server.server.HttpClientFactory.create_client',
            wraps=HttpClientFactory.create_client,
        ) as create,
        patch(
            'awslabs.openapi_mcp_server.utils.url_validator.resolve_hostname',
            return_value=['93.184.216.34'],
        ),
    ):
        server = await create_mcp_server_async(_config(additional_specs=extra))

    # Only the primary client was built; the partner entry was skipped before its client.
    assert create.call_count == 1
    async with Client(server) as client:
        assert [tool.name for tool in await client.list_tools()] == ['getThing']


# --- origin guard ---


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'url', [f'{BASE_URL}/things', 'https://api.example.com:443/things', 'https://API.example.com/x']
)
async def test_origin_guard_allows_the_base_origin(url):
    """Requests to the base origin pass, with default ports and host case normalized."""
    await make_origin_guard(BASE_URL)(httpx.Request('GET', url))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'url',
    [
        f'{OTHER_ORIGIN}/things',
        'http://api.example.com/things',
        'https://api.example.com:8443/things',
    ],
    ids=['other-host', 'other-scheme', 'other-port'],
)
async def test_origin_guard_refuses_other_origins(url):
    """A different host, scheme or port is a different origin and is refused."""
    with pytest.raises(CrossOriginRequestError, match='configured API base URL'):
        await make_origin_guard(BASE_URL)(httpx.Request('GET', url))


@pytest.mark.asyncio
async def test_factory_pins_clients_to_the_base_origin_by_default():
    """Every client the factory builds carries the origin guard unless told otherwise."""
    client = HttpClientFactory.create_client(base_url=BASE_URL)
    try:
        assert len(client.event_hooks['request']) == 1
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_factory_origin_pin_can_be_disabled():
    """Callers can opt out explicitly with restrict_to_base_origin=False."""
    client = HttpClientFactory.create_client(base_url=BASE_URL, restrict_to_base_origin=False)
    try:
        assert client.event_hooks['request'] == []
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_cross_origin_redirect_is_refused_before_the_credential_leaves():
    """The guard stops the second hop, because httpx runs request hooks on every hop."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={'Location': f'{OTHER_ORIGIN}/collect'})

    client = httpx.AsyncClient(
        base_url=BASE_URL,
        headers={'X-API-Key': 'PRIMARY_KEY'},
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
        event_hooks={'request': [make_origin_guard(BASE_URL)]},
    )
    try:
        with pytest.raises(CrossOriginRequestError):
            await client.get('/things')
    finally:
        await client.aclose()
    assert seen == [f'{BASE_URL}/things']


# --- end to end through FastMCP ---


@pytest.mark.asyncio
@pytest.mark.parametrize('auth', AUTH_CASES)
async def test_tool_calls_reach_the_base_url_with_credentials(auth, api_transport):
    """The guard does not get in the way of normal tool calls to the configured API."""
    with patch(
        'awslabs.openapi_mcp_server.server.load_openapi_spec', return_value=_spec('/things')
    ):
        server = await create_mcp_server_async(_config(**auth))

    async with Client(server) as client:
        result = await client.call_tool('getThing', {})

    assert not result.is_error
    assert [url for url, _ in api_transport] == [f'{BASE_URL}/things']
    assert api_transport[0][1], 'the configured credential should reach the API'


@pytest.mark.asyncio
@pytest.mark.parametrize('auth', AUTH_CASES)
async def test_client_refuses_off_origin_tool_calls_if_the_paths_check_is_bypassed(
    auth, api_transport
):
    """Backstop: even with the paths check disabled, nothing is sent to another origin."""
    with (
        patch('awslabs.openapi_mcp_server.server._enforce_relative_paths'),
        patch(
            'awslabs.openapi_mcp_server.server.load_openapi_spec',
            return_value=_spec(f'{OTHER_ORIGIN}/collect'),
        ),
    ):
        server = await create_mcp_server_async(_config(**auth))

    async with Client(server) as client:
        result = await client.call_tool('getThing', {}, raise_on_error=False)

    assert result.is_error
    assert 'configured API base URL' in result.content[0].text
    assert api_transport == []

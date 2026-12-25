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
"""Tests for a Cognito token endpoint that does not answer."""

import socket
import threading
from awslabs.openapi_mcp_server.api.config import Config
from awslabs.openapi_mcp_server.auth import cognito_auth
from awslabs.openapi_mcp_server.auth.auth_errors import ExpiredTokenError


def test_token_endpoint_that_never_answers(monkeypatch):
    """The token request gives up and ends in the same errors as any other failed request."""
    monkeypatch.setattr(cognito_auth, 'TOKEN_REQUEST_TIMEOUT', 0.2)
    monkeypatch.setenv('no_proxy', '*')
    config = Config(
        auth_cognito_client_id='client-id',
        auth_cognito_client_secret='not-a-secret',  # pragma: allowlist secret
    )
    errors = []

    def start_and_refresh():
        provider = cognito_auth.CognitoAuthProvider(config)
        try:
            provider.get_auth_headers()
        except ExpiredTokenError as e:
            errors.append(e)

    # The kernel accepts the connection, nothing ever reads it. The '#' turns the rest of the
    # Cognito host name into a URL fragment.
    with socket.create_server(('127.0.0.1', 0)) as endpoint:
        config.auth_cognito_domain = f'127.0.0.1:{endpoint.getsockname()[1]}/#'
        worker = threading.Thread(target=start_and_refresh, daemon=True)
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive(), 'still waiting for the token endpoint'

    assert config.auth_token == 'PENDING_COGNITO_TOKEN'
    assert 'timed out' in errors[0].details['error']

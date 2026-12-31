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
"""HTTP client utilities for the OpenAPI MCP Server.

This module provides enhanced HTTP client functionality with retry logic
and other improvements. It can use different backends based on configuration.
"""

import asyncio
import httpx
from awslabs.openapi_mcp_server import logger
from awslabs.openapi_mcp_server.utils.config import (
    HTTP_MAX_CONNECTIONS,
    HTTP_MAX_KEEPALIVE,
    USE_TENACITY,
)
from awslabs.openapi_mcp_server.utils.metrics_provider import api_call_timer
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple, Union


_DEFAULT_PORTS = {'http': 80, 'https': 443}


class CrossOriginRequestError(httpx.RequestError):
    """Raised instead of sending a request to an origin other than the client's base URL."""


def _origin(url: httpx.URL) -> Tuple[str, str, Optional[int]]:
    """Return the (scheme, host, port) origin of a URL, with default ports filled in."""
    scheme = url.scheme.lower()
    port = url.port if url.port is not None else _DEFAULT_PORTS.get(scheme)
    return scheme, url.host.lower(), port


def _format_origin(origin: Tuple[str, str, Optional[int]]) -> str:
    scheme, host, port = origin
    if ':' in host:
        host = f'[{host}]'  # IPv6 literal
    if port is None or port == _DEFAULT_PORTS.get(scheme):
        return f'{scheme}://{host}'
    return f'{scheme}://{host}:{port}'


def make_origin_guard(base_url: str) -> Callable[[httpx.Request], Awaitable[None]]:
    """Build an httpx request hook that refuses requests outside ``base_url``'s origin.

    The operator's credentials are set on the client. FastMCP copies the client's
    default headers (Authorization or the API key header) onto each tool request,
    httpx adds the client's Basic auth to every request it sends, and client cookies
    go with redirect hops and resource reads. Tool URLs are built from the loaded
    OpenAPI spec, which may come from a third party, so the client itself enforces
    that requests stay on the configured API.
    httpx runs request hooks for every request it sends, including each redirect
    hop, so a cross-origin redirect is refused too.

    Args:
        base_url: The configured API base URL. Its scheme, host and port form the
            only origin the client may call.

    Returns:
        An async request hook for ``httpx.AsyncClient(event_hooks={'request': [...]})``.

    """
    allowed = _origin(httpx.URL(base_url))
    allowed_text = _format_origin(allowed)

    async def refuse_cross_origin(request: httpx.Request) -> None:
        target = _origin(request.url)
        if target != allowed:
            raise CrossOriginRequestError(
                f'Refusing to send a request to {_format_origin(target)}: this server only '
                f'sends requests, and the credentials attached to them, to the configured '
                f'API base URL ({allowed_text}).',
                request=request,
            )

    return refuse_cross_origin


# Try to import tenacity if enabled
TENACITY_AVAILABLE = False
tenacity = None
if USE_TENACITY:
    try:
        import tenacity

        TENACITY_AVAILABLE = True
        logger.info('tenacity retry logic enabled')
    except ImportError:
        logger.warning('tenacity requested but not installed. Install with: pip install tenacity')


class HttpClientFactory:
    """Factory for creating HTTP clients with enhanced functionality."""

    @staticmethod
    def create_client(
        base_url: str,
        headers: Optional[Dict[str, str]] = None,
        auth: Optional[httpx.Auth] = None,
        cookies: Optional[Dict[str, str]] = None,
        timeout: Union[float, httpx.Timeout] = 30.0,
        follow_redirects: bool = True,
        max_connections: Optional[int] = None,
        max_keepalive: Optional[int] = None,
        restrict_to_base_origin: bool = True,
    ) -> httpx.AsyncClient:
        """Create an HTTP client with enhanced functionality.

        Args:
            base_url: Base URL for the client
            headers: Optional headers to include in requests
            auth: Optional authentication to use
            cookies: Optional cookies to include in requests
            timeout: Request timeout in seconds
            follow_redirects: Whether to follow redirects
            max_connections: Maximum number of connections (defaults to config value)
            max_keepalive: Maximum number of keepalive connections (defaults to config value)
            restrict_to_base_origin: Refuse any request (including redirect hops) whose
                scheme, host or port differs from ``base_url``, so credentials never
                leave the configured API. On by default. There is no CLI or environment
                switch for it.

        Returns:
            httpx.AsyncClient: The HTTP client

        Raises:
            ValueError: If ``restrict_to_base_origin`` is on and ``base_url`` is not an
                absolute http(s) URL with a host.

        """
        # Use configuration values if not explicitly provided
        max_connections = max_connections if max_connections is not None else HTTP_MAX_CONNECTIONS
        max_keepalive = max_keepalive if max_keepalive is not None else HTTP_MAX_KEEPALIVE

        # Log detailed auth information
        if auth:
            auth_type = type(auth).__name__
            has_session_manager = hasattr(auth, 'session_manager') if auth else False

            logger.debug(f'Creating HTTP client with auth type: {auth_type}')

            # For CognitoAuth, verify the session manager and token
            if has_session_manager and hasattr(auth, 'session_manager'):
                session_manager = getattr(auth, 'session_manager')
                is_authenticated = (
                    session_manager.is_authenticated()
                    if hasattr(session_manager, 'is_authenticated')
                    else False
                )
                logger.debug(f'Auth has session_manager, authenticated: {is_authenticated}')

                # Try to get and log the token
                if hasattr(session_manager, 'get_access_token'):
                    token = session_manager.get_access_token()
                    has_token = token is not None
                    logger.debug(f'Session manager has access token: {has_token}')

                    if token:
                        # Mask token for security
                        masked_token = (
                            token[:10] + '...' + token[-10:] if len(token) > 30 else token
                        )
                        logger.debug(f'Access token from session manager: {masked_token}')

                        # Add token to default headers if not already there
                        if headers is None:
                            headers = {}

                        # Only add if not already in headers
                        if 'Authorization' not in headers:
                            headers['Authorization'] = f'Bearer {token}'
                            logger.debug('Added Authorization header from session token')

        # Log the final headers that will be used (safely)
        if headers:
            safe_headers = {}
            for key, value in headers.items():
                if key.lower() == 'authorization' and value:
                    if isinstance(value, str) and value.startswith('Bearer '):
                        token_part = value[7:]
                        masked_token = (
                            token_part[:10] + '...' + token_part[-10:]
                            if len(token_part) > 30
                            else token_part
                        )
                        safe_headers[key] = f'Bearer {masked_token}'
                    else:
                        safe_headers[key] = '[MASKED]'
                else:
                    safe_headers[key] = value
            logger.debug(f'Creating client with headers: {safe_headers}')

        event_hooks: Dict[str, list] = {'request': [], 'response': []}
        if restrict_to_base_origin:
            try:
                parsed = httpx.URL(base_url)
            except httpx.InvalidURL:
                parsed = None
            if parsed is None or parsed.scheme not in ('http', 'https') or not parsed.host:
                # Without a scheme and host there is no origin to pin requests to, and an
                # absolute URL from the spec would replace the base URL outright, so fail
                # closed instead of building a credentialed client with no pin.
                raise ValueError(
                    f'API base URL {base_url!r} must be an absolute http(s) URL with a host '
                    '(for example https://api.example.com) so that requests, and the '
                    'credentials attached to them, can be pinned to its origin.'
                )
            event_hooks['request'].append(make_origin_guard(base_url))

        # Create client with connection pooling
        client = httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            auth=auth,
            cookies=cookies,
            timeout=timeout if isinstance(timeout, httpx.Timeout) else httpx.Timeout(timeout),
            follow_redirects=follow_redirects,
            limits=httpx.Limits(
                max_connections=max_connections,
                max_keepalive_connections=max_keepalive,
            ),
            event_hooks=event_hooks,
        )

        logger.info(
            f'Created HTTP client for {base_url} with max_connections={max_connections}, '
            f'max_keepalive={max_keepalive}'
        )

        # Verify client has auth after creation
        client_has_auth = hasattr(client, 'auth') and client.auth is not None
        logger.debug(f'Created client has auth: {client_has_auth}')
        if client_has_auth:
            logger.debug(f'Client auth type: {type(client.auth).__name__}')

        return client


async def make_request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    max_retries: int = 3,
    retry_delay: float = 1.0,
    **kwargs: Any,
) -> httpx.Response:
    """Make an HTTP request with retry logic.

    Args:
        client: The HTTP client
        method: HTTP method
        url: URL to request
        max_retries: Maximum number of retries
        retry_delay: Base delay between retries in seconds
        **kwargs: Additional arguments to pass to the request

    Returns:
        httpx.Response: The HTTP response

    Raises:
        httpx.HTTPError: If the request fails after all retries

    """
    # Use tenacity if available and enabled
    if USE_TENACITY and TENACITY_AVAILABLE and tenacity is not None:

        @tenacity.retry(
            stop=tenacity.stop_after_attempt(max_retries),
            wait=tenacity.wait_exponential(
                multiplier=retry_delay, min=retry_delay, max=retry_delay * 10
            ),
            retry=tenacity.retry_if_exception_type((httpx.TimeoutException, httpx.ConnectError)),
            before_sleep=lambda retry_state: logger.warning(
                f'Request failed, retrying ({retry_state.attempt_number}/{max_retries}): {retry_state.outcome.exception() if retry_state.outcome else "Unknown error"}'
            ),
        )
        @api_call_timer
        async def _make_request():
            response = await client.request(method, url, **kwargs)
            response.raise_for_status()
            return response

        return await _make_request()

    # Otherwise, use simple retry logic
    @api_call_timer
    async def _make_request_simple():
        for attempt in range(max_retries):
            try:
                response = await client.request(method, url, **kwargs)
                response.raise_for_status()
                return response
            except (httpx.TimeoutException, httpx.ConnectError) as e:
                if attempt < max_retries - 1:
                    delay = retry_delay * (2**attempt)  # Exponential backoff
                    logger.warning(f'Request failed, retrying ({attempt + 1}/{max_retries}): {e}')
                    await asyncio.sleep(delay)
                else:
                    logger.error(f'Request failed after {max_retries} attempts: {e}')
                    raise
            except httpx.HTTPStatusError as e:
                # Don't retry on status errors (4xx, 5xx)
                logger.error(f'Request failed with status {e.response.status_code}: {e}')
                raise

        # This should never be reached
        raise RuntimeError('Unexpected error in retry logic')

    return await _make_request_simple()


# Simple function for making a single request without retries
@api_call_timer
async def make_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    **kwargs: Any,
) -> httpx.Response:
    """Make an HTTP request without retry logic.

    Args:
        client: The HTTP client
        method: HTTP method
        url: URL to request
        **kwargs: Additional arguments to pass to the request

    Returns:
        httpx.Response: The HTTP response

    Raises:
        httpx.HTTPError: If the request fails

    """
    response = await client.request(method, url, **kwargs)
    response.raise_for_status()
    return response

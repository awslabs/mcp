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

import ipaddress
from ..core.common.config import ALLOWED_HOSTS, ALLOWED_ORIGINS
from fastmcp.exceptions import ClientError
from fastmcp.server.dependencies import get_http_headers
from fastmcp.server.middleware import Middleware, MiddlewareContext
from loguru import logger
from urllib.parse import urlparse


def _normalize_host(value: str) -> str | None:
    """Normalize a host value by stripping whitespace, port, brackets, and lowercasing.

    Returns ``'*'`` for the wildcard entry, the normalized lowercase hostname/IP,
    or ``None`` if the value is blank or malformed.
    """
    stripped = value.strip()
    if not stripped:
        return None
    if stripped == '*':
        return '*'

    # Handle bare IPv6 addresses without brackets (e.g. '::1')
    if not stripped.startswith('[') and stripped.count(':') > 1:
        try:
            ipaddress.IPv6Address(stripped)
        except ValueError:
            return None
        return stripped.lower()

    try:
        parsed = urlparse(f'//{stripped}')
        _ = parsed.port  # Validate port number if present
    except ValueError:
        return None

    if (
        not parsed.hostname
        or parsed.path
        or parsed.params
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None

    return parsed.hostname.lower()


def _parse_origin_with_scheme(
    value: str, *, allow_trailing_slash: bool = False
) -> tuple[str, str] | None:
    """Parse an origin with a scheme into ``(normalized_origin, normalized_hostname)``.

    Strips any port number and lowercases scheme and hostname.
    Returns ``None`` if the origin is blank or malformed.
    """
    stripped = value.strip()
    if not stripped or '://' not in stripped:
        return None

    try:
        parsed = urlparse(stripped)
        _ = parsed.port  # Validate port number if present
    except ValueError:
        return None

    allowed_paths = ('', '/') if allow_trailing_slash else ('',)
    if (
        not parsed.scheme
        or not parsed.hostname
        or parsed.path not in allowed_paths
        or parsed.params
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None

    scheme = parsed.scheme.lower()
    hostname = parsed.hostname.lower()
    formatted_host = f'[{hostname}]' if ':' in hostname else hostname
    return f'{scheme}://{formatted_host}', hostname


def _parse_allowed_hosts(raw_hosts: str) -> list[str]:
    """Parse and normalize a comma-separated list of allowed hosts."""
    allowed: list[str] = []
    for entry in raw_hosts.split(','):
        normalized = _normalize_host(entry)
        if normalized is not None:
            allowed.append(normalized)
    return allowed


def _parse_allowed_origins(raw_origins: str) -> tuple[bool, list[str], list[str]]:
    """Parse and normalize a comma-separated list of allowed origins.

    Returns ``(allow_all, allowed_origins, allowed_hostnames)`` where:
    - ``allow_all`` is True if ``'*'`` is present.
    - ``allowed_origins`` contains normalized ``scheme://host`` entries.
    - ``allowed_hostnames`` contains normalized bare hostnames (matching any valid scheme).
    """
    allow_all = False
    allowed_origins: list[str] = []
    allowed_hostnames: list[str] = []

    for entry in raw_origins.split(','):
        stripped = entry.strip()
        if not stripped:
            continue
        if stripped == '*':
            allow_all = True
            continue
        if '://' in stripped:
            parsed = _parse_origin_with_scheme(stripped, allow_trailing_slash=True)
            if parsed is not None:
                allowed_origins.append(parsed[0])
        else:
            normalized_host = _normalize_host(stripped)
            if normalized_host is not None:
                allowed_hostnames.append(normalized_host)

    return allow_all, allowed_origins, allowed_hostnames


class HTTPHeaderValidationMiddleware(Middleware):
    """Validates incoming HTTP headers."""

    async def on_request(
        self,
        context: MiddlewareContext,
        call_next,
    ):
        """Validates any incoming request."""
        headers = get_http_headers(include_all=True)

        if host := headers.get('host'):
            allowed_hosts = _parse_allowed_hosts(ALLOWED_HOSTS)
            normalized_host = _normalize_host(host)

            if '*' not in allowed_hosts and (
                normalized_host is None or normalized_host not in allowed_hosts
            ):
                error_msg = (
                    f'Host header validation failed: {normalized_host or host} '
                    f'not in {allowed_hosts}'
                )
                logger.error(error_msg)
                raise ClientError(error_msg)

        if origin := headers.get('origin'):
            allow_all, allowed_origins, allowed_origin_hosts = _parse_allowed_origins(
                ALLOWED_ORIGINS
            )
            parsed_origin = _parse_origin_with_scheme(origin)

            if not allow_all and (
                parsed_origin is None
                or (
                    parsed_origin[0] not in allowed_origins
                    and parsed_origin[1] not in allowed_origin_hosts
                )
            ):
                normalized_display = parsed_origin[0] if parsed_origin is not None else origin
                allowed_display = allowed_origins + allowed_origin_hosts
                error_msg = (
                    f'Origin header validation failed: {normalized_display} '
                    f'is not in {allowed_display}'
                )
                logger.error(error_msg)
                raise ClientError(error_msg)

        # Continue to the next middleware or handler
        return await call_next(context)

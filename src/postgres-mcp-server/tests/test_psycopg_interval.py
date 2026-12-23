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
"""Tests that intervals keep their months and years on PG wire connections."""

import psycopg
import pytest
from awslabs.postgres_mcp_server.connection.psycopg_pool_connection import (
    PsycopgPoolConnection,
    _configure_connection,
)
from psycopg.adapt import AdaptersMap, Transformer
from psycopg.pq import Format
from unittest.mock import AsyncMock, patch


class FakeConnection:
    """Connection holding only what the pool's configure step uses."""

    def __init__(self):
        """Start from psycopg's default adapters."""
        self.adapters = AdaptersMap(psycopg.adapters)
        self.connection = None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'text',
    ['1 mon', '1 year 2 mons 3 days', '-1 mons +2 days', '30 days', '04:05:06.789'],
)
async def test_interval_keeps_postgres_text(text):
    """A configured connection returns the interval as PostgreSQL wrote it."""
    conn = FakeConnection()
    await _configure_connection(conn)

    oid = psycopg.adapters.types['interval'].oid
    loader = Transformer(conn).get_loader(oid, Format.TEXT)

    assert loader.load(text.encode()) == text


@pytest.mark.asyncio
async def test_pool_configures_its_connections():
    """The pool applies the interval setting to every connection it opens."""
    conn = PsycopgPoolConnection(
        host='localhost',
        port=5432,
        database='postgres',
        readonly=True,
        secret_arn='test-secret',  # pragma: allowlist secret
        db_user='',
        region='us-east-1',
        is_test=True,
        sslmode='require',
    )
    module = 'awslabs.postgres_mcp_server.connection.psycopg_pool_connection'
    with patch(f'{module}.AsyncConnectionPool') as pool_class:
        pool_class.return_value.open = AsyncMock()
        await conn.initialize_pool()

    assert pool_class.call_args.kwargs['configure'] is _configure_connection

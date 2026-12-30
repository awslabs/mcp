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

"""Connection map keys are case-insensitive, and a cached key is never overwritten (CA-*)."""

import asyncio
import json
import pytest
from awslabs.postgres_mcp_server import server
from awslabs.postgres_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
    DBConnectionMap,
)
from conftest import DummyCtx
from pin_fakes import REGION, secret_arn
from unittest.mock import MagicMock, patch


PG_WIRE = ConnectionMethod.PG_WIRE_PROTOCOL
APP_SECRET = secret_arn('app-ro')


class TestMap:
    """CA-1 on the map itself."""

    def test_get_set_remove_ignore_case_and_whitespace(self):
        """CA-1: get, set and remove ignore case and surrounding whitespace."""
        conn = MagicMock()
        m = DBConnectionMap()
        m.set(PG_WIRE, 'ClusterA', 'Writer.Example.COM', 'db', conn)
        assert m.get(PG_WIRE, ' clustera ', 'writer.example.com', 'db') is conn
        m.remove(PG_WIRE, 'CLUSTERA', 'WRITER.example.com', 'db')
        assert m.get(PG_WIRE, 'clustera', 'writer.example.com', 'db') is None

    def test_database_name_stays_case_sensitive(self):
        """Postgres database names are case-sensitive; only identifiers and hosts are not."""
        m = DBConnectionMap()
        m.set(PG_WIRE, 'c', 'h', 'MyDb', MagicMock())
        assert m.get(PG_WIRE, 'c', 'h', 'mydb') is None

    def test_get_or_set_never_overwrites(self):
        """CA-4: get_or_set returns the cached connection instead of overwriting it."""
        first, second = MagicMock(), MagicMock()
        m = DBConnectionMap()
        assert m.get_or_set(PG_WIRE, 'c', 'h', 'db', first) is first
        assert m.get_or_set(PG_WIRE, 'C', 'H', 'db', second) is first
        assert m.list_connections() == [first]

    @pytest.mark.parametrize('database,conn', [('', MagicMock()), ('db', None)])
    def test_get_or_set_validates_arguments(self, database, conn):
        """get_or_set rejects an empty database or a missing connection."""
        with pytest.raises(ValueError):
            DBConnectionMap().get_or_set(PG_WIRE, 'c', 'h', database, conn)


@pytest.fixture
def env(fake_aws):
    """An Aurora cluster with a pinned least-privilege secret."""
    fake_aws.rds.add_aurora_cluster('clustera')
    fake_aws.secrets.add(APP_SECRET, 'app_ro')
    server.configured_secret_arns['clustera'] = APP_SECRET
    return fake_aws


async def connect(**kwargs) -> dict:
    """Call connect_to_database over PG wire and parse its response."""
    return json.loads(
        await server.connect_to_database(
            region=REGION,
            database_type=DatabaseType.APG,
            connection_method=PG_WIRE,
            database='postgres',
            **kwargs,
        )
    )


async def test_connect_and_query_in_different_case(env):
    """CA-2."""
    result = await connect(cluster_identifier='ClusterA')
    rows = await server.run_query(
        sql='SELECT 1',
        ctx=DummyCtx(),
        connection_method=PG_WIRE,
        cluster_identifier='CLUSTERA',
        database='postgres',
        db_endpoint=result['db_endpoint'].upper(),
    )
    assert rows == [{'one': 1}]


async def test_second_connect_in_different_case_reuses_and_skips_revalidation(env):
    """CA-3."""
    writer = env.rds.clusters['clustera']['Endpoint']
    with patch.object(server, 'validate_connection', wraps=server.validate_connection) as spy:
        await connect(cluster_identifier='clustera', db_endpoint=writer)
        await connect(cluster_identifier='CLUSTERA', db_endpoint=writer.upper())
    assert spy.await_count == 1
    assert len(server.db_connection_map.list_connections()) == 1
    assert len(env.pg.opened) == 1


async def test_key_already_cached_under_the_aws_identity_is_reused(env):
    """CA-4: db_endpoint='' misses the caller-string lookup but reaches the same key."""
    await connect(cluster_identifier='clustera', db_endpoint='')
    (first,) = server.db_connection_map.list_connections()
    second = await connect(cluster_identifier='clustera', db_endpoint='')
    assert second['db_endpoint'] == env.rds.clusters['clustera']['Endpoint']
    assert server.db_connection_map.list_connections() == [first]
    # Only the first connection ever opened a pool.
    assert [conn for conn, _ in env.pg.opened] == [first]


async def test_failed_connection_is_not_cached(env):
    """CA-5."""
    env.pg.fail_connect = ConnectionError('unreachable')
    result = await connect(cluster_identifier='clustera')
    assert result['status'] == 'Failed'
    assert server.db_connection_map.list_connections() == []


async def test_concurrent_connects_to_one_target_keep_a_single_connection(env, monkeypatch):
    """Two connects that both pass the guardrail cache one connection and close the other."""
    real_validate = server.validate_connection

    async def slow_validate(conn, policy):
        await asyncio.sleep(0.02)
        await real_validate(conn, policy)

    monkeypatch.setattr(server, 'validate_connection', slow_validate)
    first, second = await asyncio.gather(
        connect(cluster_identifier='clustera'), connect(cluster_identifier='clustera')
    )
    assert first['db_endpoint'] == second['db_endpoint']
    (kept,) = server.db_connection_map.list_connections()
    opened = [conn for conn, _ in env.pg.opened]
    assert len(opened) == 2 and kept in opened
    # The connection that lost the race was closed.
    assert [conn.pool for conn in opened if conn is not kept] == [None]

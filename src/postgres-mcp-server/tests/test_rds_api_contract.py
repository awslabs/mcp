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

"""RDS_API takes no endpoint, port or proxy, and needs an Aurora Data API cluster.

Covers DA-* and PT-1/PT-2. Unused parameters are refused with an error the AI
can act on, rather than silently ignored.
"""

import json
import pytest
from awslabs.postgres_mcp_server import server
from awslabs.postgres_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
)
from conftest import DummyCtx
from pin_fakes import REGION, secret_arn
from typing import Any, Dict, List


RDS_API = ConnectionMethod.RDS_API
APP_SECRET = secret_arn('app-ro')

DB_ENDPOINT_ERROR = (
    'db_endpoint is not used with connection_method RDS_API: the Data API always '
    'runs on the cluster\'s writer. Retry with db_endpoint set to "" (empty).'
)
PORT_ERROR = 'port is not used with connection_method RDS_API. Omit it.'
PROXY_ERROR = (
    'rds_proxy is not used with connection_method RDS_API: the Data API never goes '
    'through an RDS Proxy. Omit it.'
)
NEEDS_AURORA_ERROR = (
    'RDS_API needs an Aurora PostgreSQL cluster with the Data API enabled: pass its '
    'cluster_identifier. For a standalone RDS instance or an RDS Multi-AZ DB cluster, '
    'use PG_WIRE_PROTOCOL or PG_WIRE_IAM_PROTOCOL.'
)


@pytest.fixture
def env(fake_aws):
    """Aurora (with and without the Data API), Multi-AZ and standalone targets, all pinned."""
    fake_aws.rds.add_aurora_cluster('clustera')
    fake_aws.rds.add_aurora_cluster('nodata', data_api=False)
    fake_aws.rds.add_multi_az_cluster('maz1')
    fake_aws.rds.add_instance('db1')
    fake_aws.secrets.add(APP_SECRET, 'app_ro')
    for key in ('clustera', 'nodata', 'maz1', fake_aws.rds.endpoint_of('db1')):
        server.configured_secret_arns[key] = APP_SECRET
    return fake_aws


async def connect(**kwargs) -> dict:
    """Call connect_to_database with RDS_API and parse its response."""
    kwargs.setdefault('region', REGION)
    kwargs.setdefault('database_type', DatabaseType.APG)
    kwargs.setdefault('database', 'postgres')
    kwargs.setdefault('connection_method', RDS_API)
    return json.loads(await server.connect_to_database(**kwargs))


def assert_no_aws_calls(env) -> None:
    """No RDS, Secrets Manager or Data API call was made."""
    assert env.rds.calls == []
    assert env.secrets.calls == []
    assert env.data_api.calls == []


class TestConnect:
    """connect_to_database with RDS_API."""

    async def test_aurora_cluster_with_data_api_connects(self, env):
        """DA-3a, DA-6, DA-7: keyed without an endpoint; the server never reads the secret."""
        result = await connect(cluster_identifier='ClusterA')
        assert result == {
            'connection_method': 'rdsapi',
            'cluster_identifier': 'clustera',
            'database': 'postgres',
            'note': (
                "The Data API runs on the cluster's writer. Leave db_endpoint empty in "
                'later calls for this connection.'
            ),
        }
        keys = json.loads(server.get_database_connection_info())
        assert [
            (k['connection_method'], k['cluster_identifier'], k['db_endpoint']) for k in keys
        ] == [('rdsapi', 'clustera', '')]
        assert env.secrets.calls == []
        assert all(c.get('secretArn', APP_SECRET) == APP_SECRET for c in env.data_api.calls)

    @pytest.mark.parametrize('endpoint', ['writer', 'reader', 'bogus.example.com'])
    async def test_any_db_endpoint_is_refused_before_any_aws_call(self, env, endpoint):
        """DA-3."""
        props = env.rds.clusters['clustera']
        value = {'writer': props['Endpoint'], 'reader': props['ReaderEndpoint']}.get(
            endpoint, endpoint
        )
        result = await connect(cluster_identifier='clustera', db_endpoint=value)
        assert result == {'status': 'Failed', 'error': DB_ENDPOINT_ERROR}
        assert_no_aws_calls(env)

    @pytest.mark.parametrize('port', [5432, 5433, 0])
    async def test_any_port_is_refused_before_any_aws_call(self, env, port):
        """PT-1, including the default port."""
        result = await connect(cluster_identifier='clustera', port=port)
        assert result == {'status': 'Failed', 'error': PORT_ERROR}
        assert_no_aws_calls(env)

    @pytest.mark.parametrize('mode', ['auto', 'off', 'AUTO'])
    async def test_any_rds_proxy_is_refused_before_any_aws_call(self, env, mode):
        """PT-2, including 'off'."""
        result = await connect(cluster_identifier='clustera', rds_proxy=mode)
        assert result == {'status': 'Failed', 'error': PROXY_ERROR}
        assert_no_aws_calls(env)

    async def test_cluster_without_data_api_is_refused(self, env):
        """DA-1."""
        result = await connect(cluster_identifier='nodata')
        assert result['status'] == 'Failed'
        assert result['error'] == (
            "The Data API is not enabled on cluster 'nodata', so RDS_API cannot be used. "
            'Use PG_WIRE_PROTOCOL or PG_WIRE_IAM_PROTOCOL, or ask the operator to enable '
            'the Data API on the cluster.'
        )
        assert server.db_connection_map.list_connections() == []

    async def test_multi_az_cluster_is_refused(self, env):
        """DA-2."""
        result = await connect(cluster_identifier='maz1', database_type=DatabaseType.RPG)
        assert result == {'status': 'Failed', 'error': NEEDS_AURORA_ERROR}

    async def test_standalone_instance_is_refused(self, env):
        """DA-2."""
        result = await connect(cluster_identifier='', database_type=DatabaseType.RPG)
        assert result == {'status': 'Failed', 'error': NEEDS_AURORA_ERROR}
        assert_no_aws_calls(env)


class TestLookups:
    """DA-4, DA-5, DA-5a, DA-5b: the tools that use a saved connection."""

    async def _connected(self, env):
        await connect(cluster_identifier='clustera')

    async def test_run_query_finds_the_connection_with_an_empty_endpoint(self, env):
        """DA-4, DA-5: run_query finds the connection with an empty or omitted endpoint."""
        await self._connected(env)
        variants: List[Dict[str, Any]] = [{}, {'db_endpoint': ''}]
        for kwargs in variants:
            rows = await server.run_query(
                sql='SELECT 1',
                ctx=DummyCtx(),
                connection_method=RDS_API,
                cluster_identifier='CLUSTERA',
                database='postgres',
                **kwargs,
            )
            assert rows == [{'one': 1}]

    async def test_run_query_refuses_an_endpoint(self, env):
        """DA-5: run_query refuses an endpoint for RDS_API."""
        await self._connected(env)
        rows = await server.run_query(
            sql='SELECT 1',
            ctx=DummyCtx(),
            connection_method=RDS_API,
            cluster_identifier='clustera',
            database='postgres',
            db_endpoint=env.rds.clusters['clustera']['Endpoint'],
        )
        assert rows == [{'error': DB_ENDPOINT_ERROR}]

    async def test_get_table_schema_follows_the_same_rule(self, env):
        """DA-5: get_table_schema follows the same rule as run_query."""
        await self._connected(env)
        ok = await server.get_table_schema(
            connection_method=RDS_API,
            cluster_identifier='clustera',
            database='postgres',
            table_name='t',
            ctx=DummyCtx(),
        )
        assert 'error' not in ok[0]
        refused = await server.get_table_schema(
            connection_method=RDS_API,
            cluster_identifier='clustera',
            database='postgres',
            table_name='t',
            ctx=DummyCtx(),
            db_endpoint='x',
        )
        assert refused == [{'error': DB_ENDPOINT_ERROR}]

    async def test_is_database_connected_uses_the_empty_endpoint_for_rds_api(self, env):
        """DA-5a: an empty endpoint checks for the RDS_API connection."""
        await self._connected(env)
        assert server.is_database_connected('clustera', '', 'postgres') is True
        assert server.is_database_connected('ClusterA') is True
        writer = env.rds.clusters['clustera']['Endpoint']
        assert server.is_database_connected('clustera', writer, 'postgres') is False

    async def test_is_database_connected_uses_the_endpoint_for_pg_wire(self, env):
        """DA-5a: a non-empty endpoint checks the PG wire connections."""
        await connect(
            cluster_identifier='clustera', connection_method=ConnectionMethod.PG_WIRE_PROTOCOL
        )
        writer = env.rds.clusters['clustera']['Endpoint']
        assert server.is_database_connected('clustera', writer.upper(), 'postgres') is True
        assert server.is_database_connected('clustera', '', 'postgres') is False


@pytest.mark.parametrize('engine', ['aurora-mysql', 'aurora'])
async def test_non_postgresql_aurora_cluster_is_refused(env, engine):
    """M1 / DA-2: only Aurora PostgreSQL qualifies for RDS_API."""
    env.rds.clusters['clustera']['Engine'] = engine
    result = await connect(cluster_identifier='clustera')
    assert result == {'status': 'Failed', 'error': NEEDS_AURORA_ERROR}
    assert server.db_connection_map.list_connections() == []

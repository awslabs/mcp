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

"""Errors say exactly what to do next.

Tool errors (read by the AI) name tool parameters; startup errors (read by
the operator) name command-line flags.
"""

import json
import pytest
import sys
from awslabs.postgres_mcp_server import server
from awslabs.postgres_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
)
from conftest import DummyCtx
from loguru import logger
from pin_fakes import REGION, secret_arn


PG_WIRE = ConnectionMethod.PG_WIRE_PROTOCOL
RDS_API = ConnectionMethod.RDS_API
ARN = secret_arn('app')


@pytest.fixture
def env(fake_aws):
    """An Aurora cluster and a standalone instance, both pinned."""
    fake_aws.rds.add_aurora_cluster('clustera', port=6543)
    fake_aws.rds.add_aurora_cluster('nodata', data_api=False)
    fake_aws.rds.add_multi_az_cluster('maz1')
    fake_aws.rds.add_instance('db1', port=5433)
    fake_aws.secrets.add(ARN, 'app')
    for key in ('clustera', 'nodata', 'maz1', fake_aws.rds.endpoint_of('db1')):
        server.configured_secret_arns[key] = ARN
    return fake_aws


async def query(**kwargs):
    """Run SELECT 1 through run_query."""
    return await server.run_query(sql='SELECT 1', ctx=DummyCtx(), **kwargs)


class TestLookupMiss:
    """M4: a lookup miss tells the AI which values to pass."""

    async def test_pg_query_with_empty_endpoint_lists_the_saved_endpoint(self, env):
        """Connected with db_endpoint='' (the writer); querying with '' names the writer."""
        await server.connect_to_database(
            region=REGION,
            database_type=DatabaseType.APG,
            connection_method=PG_WIRE,
            cluster_identifier='clustera',
            database='postgres',
        )
        writer = env.rds.clusters['clustera']['Endpoint']
        rows = await query(
            connection_method=PG_WIRE, cluster_identifier='clustera', database='postgres'
        )
        assert rows == [
            {
                'error': (
                    "No database connection available for connection_method 'pgwire', "
                    "cluster_identifier 'clustera', db_endpoint '', database 'postgres'. "
                    "Saved pgwire connections for this cluster: db_endpoint '"
                    + writer
                    + "' (database 'postgres'). Retry with one of these db_endpoint values."
                )
            }
        ]
        # Following the instruction works.
        assert await query(
            connection_method=PG_WIRE,
            cluster_identifier='clustera',
            database='postgres',
            db_endpoint=writer,
        ) == [{'one': 1}]

    async def test_pg_query_with_empty_endpoint_and_nothing_saved(self, env):
        """No saved connection: say to connect first and pass the returned endpoint."""
        rows = await query(
            connection_method=PG_WIRE, cluster_identifier='clustera', database='postgres'
        )
        assert rows[0]['error'].endswith(
            'Call connect_to_database first. For PG_WIRE_PROTOCOL and '
            'PG_WIRE_IAM_PROTOCOL, pass the db_endpoint that connect_to_database '
            'returned.'
        )

    async def test_rds_api_query_with_nothing_saved(self, env):
        """RDS_API: say to connect first and leave db_endpoint empty."""
        rows = await query(
            connection_method=RDS_API, cluster_identifier='clustera', database='postgres'
        )
        assert rows[0]['error'].endswith(
            'Call connect_to_database first, then retry with the same connection_method, '
            'cluster_identifier and database (leave db_endpoint empty for RDS_API).'
        )

    async def test_get_table_schema_gives_the_same_guidance(self, env):
        """get_table_schema goes through run_query, so it says the same."""
        rows = await server.get_table_schema(
            connection_method=PG_WIRE,
            cluster_identifier='clustera',
            database='postgres',
            table_name='t',
            ctx=DummyCtx(),
        )
        assert 'Call connect_to_database first.' in rows[0]['error']


def run_main(monkeypatch, *args):
    """Run main() with argv; mcp.run is a no-op."""
    monkeypatch.setattr(sys, 'argv', ['server.py', '--region', REGION, *args])
    monkeypatch.setattr(server.mcp, 'run', lambda: None)
    server.main()


@pytest.fixture
def logs():
    """Capture loguru messages."""
    captured = []
    sink = logger.add(lambda m: captured.append(str(m).strip()), level='ERROR', format='{message}')
    yield captured
    logger.remove(sink)


def cluster_args(method, name='clustera', db_type='APG'):
    """Startup flags for a cluster target."""
    return [
        '--db_type',
        db_type,
        '--connection_method',
        method,
        '--db_cluster_arn',
        f'arn:aws:rds:{REGION}:123456789012:cluster:{name}',
        '--database',
        'postgres',
    ]


class TestStartupMessages:
    """L1: a startup refusal names the flag to change."""

    def refused(self, monkeypatch, logs, *args) -> str:
        """Run main(), expect exit 1, and return the refusal message."""
        with pytest.raises(SystemExit) as excinfo:
            run_main(monkeypatch, *args)
        assert excinfo.value.code == 1
        lines = [line for line in logs if line.startswith('Refusing to start: ')]
        assert len(lines) == 1, logs
        return lines[0][len('Refusing to start: ') :]

    def test_db_endpoint_with_rds_api(self, env, monkeypatch, logs):
        """--db_endpoint with RDS_API."""
        writer = env.rds.clusters['clustera']['Endpoint']
        assert self.refused(
            monkeypatch, logs, *cluster_args('RDS_API'), '--db_endpoint', writer
        ) == (
            'Remove --db_endpoint from the server configuration: it is not used with '
            "--connection_method RDS_API (the Data API always runs on the cluster's writer)."
        )

    def test_port_with_rds_api(self, env, monkeypatch, logs):
        """--port with RDS_API."""
        assert self.refused(monkeypatch, logs, *cluster_args('RDS_API'), '--port', '5432') == (
            'Remove --port from the server configuration: it is not used with '
            '--connection_method RDS_API.'
        )

    def test_rds_api_on_a_non_aurora_target(self, env, monkeypatch, logs):
        """RDS_API on an RDS Multi-AZ DB cluster."""
        assert self.refused(monkeypatch, logs, *cluster_args('RDS_API', 'maz1', 'RPG')) == (
            '--connection_method RDS_API needs an Aurora PostgreSQL cluster with the Data '
            'API enabled. Set --db_cluster_arn to such a cluster, or set '
            '--connection_method to PG_WIRE_PROTOCOL or PG_WIRE_IAM_PROTOCOL.'
        )

    def test_rds_api_without_the_data_api(self, env, monkeypatch, logs):
        """RDS_API on a cluster with the Data API off."""
        assert self.refused(monkeypatch, logs, *cluster_args('RDS_API', 'nodata')) == (
            "The Data API is not enabled on cluster 'nodata'. Enable it on the cluster, or "
            'set --connection_method to PG_WIRE_PROTOCOL or PG_WIRE_IAM_PROTOCOL.'
        )

    def test_apg_without_cluster_arn(self, env, monkeypatch, logs):
        """--db_type APG without --db_cluster_arn."""
        assert self.refused(
            monkeypatch,
            logs,
            '--db_type',
            'APG',
            '--connection_method',
            'PG_WIRE_PROTOCOL',
            '--database',
            'postgres',
        ) == ('--db_type APG needs --db_cluster_arn.')

    def test_instance_without_db_endpoint(self, env, monkeypatch, logs):
        """A standalone instance needs --db_endpoint."""
        assert self.refused(
            monkeypatch,
            logs,
            '--db_type',
            'RPG',
            '--connection_method',
            'PG_WIRE_PROTOCOL',
            '--database',
            'postgres',
        ) == ('Set --db_endpoint to the instance endpoint, or set --db_cluster_arn for a cluster.')

    def test_instance_port_mismatch(self, env, monkeypatch, logs):
        """--port that differs from the instance's port."""
        host = env.rds.endpoint_of('db1')
        assert self.refused(
            monkeypatch,
            logs,
            '--db_type',
            'RPG',
            '--connection_method',
            'PG_WIRE_PROTOCOL',
            '--db_endpoint',
            host,
            '--port',
            '5432',
            '--database',
            'postgres',
            '--secret_arn',
            f'{host}={ARN}',
        ) == (
            "--port 5432 does not match instance 'db1', which listens on 5433. Remove "
            '--port, or set it to 5433.'
        )

    def test_cluster_port_mismatch(self, env, monkeypatch, logs):
        """--port that differs from the cluster's port."""
        assert self.refused(
            monkeypatch, logs, *cluster_args('PG_WIRE_PROTOCOL'), '--port', '5432'
        ) == (
            "--port 5432 does not match cluster 'clustera', which listens on 6543. Remove "
            '--port, or set it to 6543.'
        )

    def test_endpoint_not_in_cluster(self, env, monkeypatch, logs):
        """--db_endpoint that is not an endpoint of the cluster."""
        message = self.refused(
            monkeypatch,
            logs,
            *cluster_args('PG_WIRE_PROTOCOL'),
            '--db_endpoint',
            'attacker.example.com',
        )
        assert message.startswith(
            "--db_endpoint 'attacker.example.com' is not an endpoint of cluster 'clustera'. "
            'Set it to one of: '
        )

    def test_cluster_member_as_an_instance(self, env, monkeypatch, logs):
        """A cluster member given as a standalone instance."""
        member = env.rds.endpoint_of('clustera-instance-1')
        assert self.refused(
            monkeypatch,
            logs,
            '--db_type',
            'RPG',
            '--connection_method',
            'PG_WIRE_PROTOCOL',
            '--db_endpoint',
            member,
            '--database',
            'postgres',
        ) == (
            "Instance 'clustera-instance-1' belongs to cluster 'clustera'. Set "
            "--db_cluster_arn to that cluster's ARN (keep --db_endpoint to target this "
            'instance).'
        )

    def test_no_pin(self, env, monkeypatch, logs):
        """No pin for the startup target."""
        server.configured_secret_arns.clear()
        assert self.refused(monkeypatch, logs, *cluster_args('PG_WIRE_PROTOCOL')) == (
            "No secret is pinned for 'clustera'. Add --secret_arn clustera=<secret ARN> to "
            'the server configuration.'
        )

    def test_tool_errors_keep_their_wording(self, env):
        """The same checks still speak in tool parameters to the AI."""
        result = json.loads(
            pytest.importorskip('asyncio').run(
                server.connect_to_database(
                    region=REGION,
                    database_type=DatabaseType.APG,
                    connection_method=RDS_API,
                    cluster_identifier='clustera',
                    database='postgres',
                    port=5432,
                )
            )
        )
        assert result['error'] == 'port is not used with connection_method RDS_API. Omit it.'

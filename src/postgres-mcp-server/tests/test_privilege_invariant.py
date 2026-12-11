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

"""No path leaves a connection cached that did not pass the guardrail (PC-2, PC-3).

Every path that can cache a connection is run with validate_connection
rejecting it; the connection map must end up empty each time.
"""

import asyncio
import json
import pytest
import sys
from awslabs.postgres_mcp_server import server
from awslabs.postgres_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
)
from conftest import DummyCtx
from pin_fakes import REGION, mark_created_here, secret_arn
from unittest.mock import AsyncMock, patch


ARN = secret_arn('app')


@pytest.fixture
def env(fake_aws):
    """A pinned Aurora cluster and an unpinned express cluster this process created."""
    fake_aws.rds.add_aurora_cluster('clustera')
    fake_aws.rds.add_express_cluster('exp1')
    mark_created_here(fake_aws.rds, 'exp1')
    fake_aws.secrets.add(ARN, 'app')
    server.configured_secret_arns['clustera'] = ARN
    return fake_aws


@pytest.fixture
def rejecting():
    """Make the guardrail reject every connection."""
    with patch.object(
        server,
        'validate_connection',
        new=AsyncMock(side_effect=server.ConnectionValidationError('rejected')),
    ) as mock_validate:
        yield mock_validate


def nothing_cached() -> bool:
    """Whether the connection map is empty."""
    return json.loads(server.get_database_connection_info()) == []


@pytest.mark.parametrize(
    'method,cluster',
    [
        (ConnectionMethod.RDS_API, 'clustera'),
        (ConnectionMethod.PG_WIRE_PROTOCOL, 'clustera'),
        (ConnectionMethod.PG_WIRE_IAM_PROTOCOL, 'exp1'),
    ],
)
async def test_connect_to_database(env, rejecting, method, cluster):
    """connect_to_database caches nothing when the guardrail rejects."""
    result = json.loads(
        await server.connect_to_database(
            region=REGION,
            database_type=DatabaseType.APG,
            connection_method=method,
            cluster_identifier=cluster,
            database='postgres',
        )
    )
    assert result['status'] == 'Failed'
    rejecting.assert_awaited_once()
    assert nothing_cached()


def test_express_create_cluster(env, rejecting):
    """Express create_cluster caches nothing when the guardrail rejects."""
    with (
        patch.object(server, 'internal_create_express_cluster'),
        patch.object(server, 'setup_aurora_iam_policy_for_current_user'),
    ):
        result = json.loads(
            server.create_cluster(
                region=REGION, cluster_identifier='exp1', with_express_configuration=True
            )
        )
    assert result['connection'] == 'not_saved'
    rejecting.assert_awaited_once()
    assert nothing_cached()


@pytest.mark.parametrize('method', ['RDS_API', 'PG_WIRE_PROTOCOL'])
def test_startup_connection(env, rejecting, monkeypatch, method):
    """The startup connection is not left cached when the guardrail rejects it."""
    monkeypatch.setattr(
        sys,
        'argv',
        [
            'server.py',
            '--region',
            REGION,
            '--db_type',
            'APG',
            '--connection_method',
            method,
            '--db_cluster_arn',
            f'arn:aws:rds:{REGION}:123456789012:cluster:clustera',
            '--database',
            'postgres',
            '--secret_arn',
            f'clustera={ARN}',
        ],
    )
    seen = {}

    async def _serve():
        async with server.server_lifespan(server.mcp):
            pass  # pragma: no cover - the lifespan refuses before serving

    def _run():
        seen['cached_before_lifespan'] = len(server.db_connection_map.list_connections())
        asyncio.run(_serve())

    monkeypatch.setattr(server.mcp, 'run', _run)
    with pytest.raises(SystemExit) as excinfo:
        server.main()
    assert excinfo.value.code == 1
    assert nothing_cached()


@pytest.mark.parametrize(
    'method,cluster,pinned_user',
    [
        (ConnectionMethod.PG_WIRE_IAM_PROTOCOL, 'exp1', None),
        (ConnectionMethod.PG_WIRE_PROTOCOL, 'clustera', 'postgres'),
        (ConnectionMethod.RDS_API, 'clustera', 'postgres'),
    ],
)
async def test_no_query_runs_on_a_connection_still_being_checked(
    env, monkeypatch, method, cluster, pinned_user
):
    """H1 / PC-3: a concurrent run_query cannot use a connection before it passes the check.

    connect_to_database is slowed down inside the guardrail while run_query is
    issued concurrently (the MCP SDK runs each request as its own task). Under
    enforce the over-privileged connection must be refused and no statement
    other than the privilege probe may ever run on it.
    """
    if pinned_user:
        env.secrets.add(ARN, pinned_user)
    server.privilege_check_policy = server.PRIVILEGE_CHECK_ENFORCE
    real_validate = server.validate_connection

    async def slow_validate(conn, policy):
        await asyncio.sleep(0.05)
        await real_validate(conn, policy)

    monkeypatch.setattr(server, 'validate_connection', slow_validate)
    props = env.rds.clusters[cluster]

    async def query_while_checking():
        await asyncio.sleep(0.01)
        return await server.run_query(
            sql='SELECT 1',
            ctx=DummyCtx(),
            connection_method=method,
            cluster_identifier=cluster,
            database='postgres',
            db_endpoint='' if method == ConnectionMethod.RDS_API else props['Endpoint'],
        )

    connect, rows = await asyncio.gather(
        server.connect_to_database(
            region=REGION,
            database_type=DatabaseType.APG,
            connection_method=method,
            cluster_identifier=cluster,
            database='postgres',
        ),
        query_while_checking(),
    )
    assert json.loads(connect)['status'] == 'Failed'
    assert 'No database connection available' in rows[0]['error']
    executed = [sql for _, sql in env.pg.queries] + [c.get('sql') for c in env.data_api.calls]
    assert 'SELECT 1' not in executed
    assert nothing_cached()

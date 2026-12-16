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

"""Aurora express clusters: detection and the IAM master fallback (EX-*)."""

import itertools
import json
import pytest
from awslabs.postgres_mcp_server import server
from awslabs.postgres_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
)
from pin_fakes import REGION, cached_connections, mark_created_here, secret_arn


_MISSING = object()


@pytest.mark.parametrize(
    'engine,gateway,vpc',
    list(
        itertools.product(
            ['aurora-postgresql', 'postgres', 'aurora-mysql', _MISSING],
            [True, False, None, _MISSING],
            [False, True, None, _MISSING],
        )
    ),
)
def test_only_one_combination_counts_as_express(engine, gateway, vpc):
    """EX-1, EX-2: express needs all three AWS fields, exactly; missing means not express."""
    props = {}
    for key, value in (
        ('Engine', engine),
        ('InternetAccessGatewayEnabled', gateway),
        ('VPCNetworkingEnabled', vpc),
    ):
        if value is not _MISSING:
            props[key] = value
    expected = engine == 'aurora-postgresql' and gateway is True and vpc is False
    assert server.is_express_cluster(props) is expected


def test_truthy_non_boolean_values_do_not_count():
    """EX-2: only the booleans AWS reports count, not truthy look-alikes."""
    assert not server.is_express_cluster(
        {
            'Engine': 'aurora-postgresql',
            'InternetAccessGatewayEnabled': 'true',
            'VPCNetworkingEnabled': 0,
        }
    )


@pytest.fixture
def express(fake_aws):
    """An express cluster and a regular Aurora cluster."""
    fake_aws.rds.add_express_cluster('exp1')
    fake_aws.rds.add_aurora_cluster('regular1')
    return fake_aws


async def connect(**kwargs) -> dict:
    """Call connect_to_database and parse its response."""
    kwargs.setdefault('region', REGION)
    kwargs.setdefault('database_type', DatabaseType.APG)
    kwargs.setdefault('database', 'postgres')
    return json.loads(await server.connect_to_database(**kwargs))


@pytest.mark.parametrize(
    'policy,connected',
    [
        (server.PRIVILEGE_CHECK_WARN, True),
        (server.PRIVILEGE_CHECK_OFF, True),
        (server.PRIVILEGE_CHECK_ENFORCE, False),
    ],
)
async def test_unpinned_express_iam_connects_as_master_through_the_guardrail(
    express, policy, connected
):
    """EX-3: master username from AWS, and the new connection passes the check."""
    # The fallback applies only to express clusters this process created.
    mark_created_here(express.rds, 'exp1')
    server.privilege_check_policy = policy
    result = await connect(
        connection_method=ConnectionMethod.PG_WIRE_IAM_PROTOCOL, cluster_identifier='EXP1'
    )
    conns = cached_connections()
    if connected:
        assert result['cluster_identifier'] == 'exp1'
        assert len(conns) == 1 and conns[0].user == 'postgres' and conns[0].is_iam_auth
        if policy == server.PRIVILEGE_CHECK_WARN:
            assert result['advisories'][0]['code'] == 'over_privileged_role'
    else:
        assert result['status'] == 'Failed'
        assert 'over-privileged' in result['error']
        assert conns == []
    # No secret is read on the fallback.
    assert express.secrets.calls == []


async def test_pin_overrides_the_express_fallback(express):
    """EX-4."""
    arn = express.secrets.add(secret_arn('exp-app'), 'exp_app')
    server.configured_secret_arns['exp1'] = arn
    await connect(
        connection_method=ConnectionMethod.PG_WIRE_IAM_PROTOCOL, cluster_identifier='exp1'
    )
    (conn,) = cached_connections()
    assert conn.user == 'exp_app'


async def test_unpinned_express_pgwire_is_refused(express):
    """EX-5: the fallback only supplies an IAM username."""
    mark_created_here(express.rds, 'exp1')
    result = await connect(
        connection_method=ConnectionMethod.PG_WIRE_PROTOCOL, cluster_identifier='exp1'
    )
    assert result['status'] == 'Failed'
    assert result['error'].startswith("No secret is configured for 'exp1'.")


async def test_express_rds_api_is_refused(express):
    """EX-6: express has no Data API."""
    server.configured_secret_arns['exp1'] = express.secrets.add(secret_arn('x'), 'x')
    result = await connect(connection_method=ConnectionMethod.RDS_API, cluster_identifier='exp1')
    assert result['status'] == 'Failed'
    assert "The Data API is not enabled on cluster 'exp1'" in result['error']


@pytest.mark.parametrize('database_type', [DatabaseType.APG, DatabaseType.RPG])
@pytest.mark.parametrize('endpoint', ['', 'writer'])
async def test_caller_input_cannot_make_a_cluster_express(express, database_type, endpoint):
    """EX-7: the regular cluster is refused however the call is shaped."""
    # Even recorded as created here, a cluster AWS does not report as express
    # gets no fallback.
    mark_created_here(express.rds, 'regular1')
    host = express.rds.clusters['regular1']['Endpoint'] if endpoint else ''
    result = await connect(
        connection_method=ConnectionMethod.PG_WIRE_IAM_PROTOCOL,
        cluster_identifier='regular1',
        database_type=database_type,
        db_endpoint=host,
    )
    assert result['status'] == 'Failed'
    assert result['error'].startswith("No secret is configured for 'regular1'.")

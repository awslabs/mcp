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

"""The port parameter on the PG-wire paths (PT-3..PT-7).

An omitted port means "use the port AWS reports". A port that differs from
AWS's is refused with the real port, instead of being silently replaced.
"""

import json
import pytest
from awslabs.postgres_mcp_server import server
from awslabs.postgres_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
)
from pin_fakes import REGION, secret_arn
from unittest.mock import patch


APP_SECRET = secret_arn('app-ro')


@pytest.fixture
def env(fake_aws):
    """A standalone instance and an Aurora cluster on non-default ports, both pinned."""
    fake_aws.rds.add_instance('db1', port=5433)
    fake_aws.rds.add_aurora_cluster('clustera', port=6543)
    fake_aws.secrets.add(APP_SECRET, 'app_ro')
    server.configured_secret_arns[fake_aws.rds.endpoint_of('db1')] = APP_SECRET
    server.configured_secret_arns['clustera'] = APP_SECRET
    return fake_aws


async def connect_instance(env, **kwargs) -> dict:
    """Connect to the standalone instance over PG wire."""
    return json.loads(
        await server.connect_to_database(
            region=REGION,
            database_type=DatabaseType.RPG,
            connection_method=ConnectionMethod.PG_WIRE_PROTOCOL,
            cluster_identifier='',
            database='postgres',
            db_endpoint=env.rds.endpoint_of('db1'),
            **kwargs,
        )
    )


async def connect_cluster(**kwargs) -> dict:
    """Connect to the Aurora cluster over PG wire."""
    return json.loads(
        await server.connect_to_database(
            region=REGION,
            database_type=DatabaseType.APG,
            connection_method=ConnectionMethod.PG_WIRE_PROTOCOL,
            cluster_identifier='clustera',
            database='postgres',
            **kwargs,
        )
    )


async def test_instance_port_omitted_uses_aws_port(env):
    """PT-3."""
    assert (await connect_instance(env))['port'] == 5433


async def test_instance_matching_port_is_accepted(env):
    """PT-4."""
    assert (await connect_instance(env, port=5433))['port'] == 5433


async def test_instance_mismatched_port_is_refused_with_the_real_port(env):
    """PT-5."""
    result = await connect_instance(env, port=5432)
    assert result == {
        'status': 'Failed',
        'error': (
            "port 5432 does not match instance 'db1', which listens on 5433. "
            'Omit port, or pass 5433.'
        ),
    }
    assert server.db_connection_map.list_connections() == []


async def test_cached_connection_still_checks_the_port(env):
    """PT-5 on a cache hit: the saved connection's port is checked too."""
    await connect_instance(env)
    result = await connect_instance(env, port=5432)
    assert result['status'] == 'Failed'
    assert 'listens on 5433' in result['error']


@pytest.mark.parametrize('which', ['', 'writer', 'reader'])
async def test_cluster_port_omitted_uses_the_endpoint_port(env, which):
    """PT-6."""
    props = env.rds.clusters['clustera']
    endpoint = {'': '', 'writer': props['Endpoint'], 'reader': props['ReaderEndpoint']}[which]
    result = await connect_cluster(db_endpoint=endpoint)
    assert result['port'] == 6543


@pytest.mark.parametrize('which', ['', 'writer'])
async def test_cluster_mismatched_port_is_refused(env, which):
    """PT-7."""
    endpoint = env.rds.clusters['clustera']['Endpoint'] if which else ''
    result = await connect_cluster(db_endpoint=endpoint, port=5432)
    assert result['status'] == 'Failed'
    assert '6543' in result['error']
    assert server.db_connection_map.list_connections() == []


async def test_instance_without_a_reported_port_uses_the_default(env):
    """An instance record with no Port falls back to 5432."""
    instance = env.rds.instances[0]
    instance['Endpoint'].pop('Port')
    assert (await connect_instance(env))['port'] == 5432


async def test_instance_without_a_reported_address_is_refused(fake_aws):
    """The host must come from AWS; a record without an address is refused.

    The real lookup matches on Endpoint.Address, so this only guards against a
    malformed record; the lookup is patched to return one.
    """
    record = {'DBInstanceIdentifier': 'odd', 'Endpoint': {'Port': 5432}}
    with patch.object(server, 'internal_get_instance_properties', return_value=record):
        result = json.loads(
            await server.connect_to_database(
                region=REGION,
                database_type=DatabaseType.RPG,
                connection_method=ConnectionMethod.PG_WIRE_PROTOCOL,
                cluster_identifier='',
                database='postgres',
                db_endpoint='odd.example.com',
            )
        )
    assert result == {
        'status': 'Failed',
        'error': "AWS reports no endpoint address for instance 'odd'.",
    }

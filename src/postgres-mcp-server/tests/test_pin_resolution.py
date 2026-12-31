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

"""Secret pins: how connect_to_database picks a target's secret.

Covers behavior IDs CL-*, IN-*, PW-*, DA-10 from the secret-pin test plan.
Drives the real connect_to_database / internal_create_connection with AWS
faked at the client boundary (see pin_fakes.py).
"""

import json
import pytest
from awslabs.postgres_mcp_server import server
from awslabs.postgres_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
)
from pin_fakes import REGION, SUPERUSER, cached_connections, secret_arn
from typing import Any
from unittest.mock import patch


RDS_API = ConnectionMethod.RDS_API
PG_WIRE = ConnectionMethod.PG_WIRE_PROTOCOL
PG_IAM = ConnectionMethod.PG_WIRE_IAM_PROTOCOL
ALL_METHODS = [RDS_API, PG_WIRE, PG_IAM]
PG_METHODS = [PG_WIRE, PG_IAM]

APP_SECRET = secret_arn('app-ro')
IAM_SECRET = secret_arn('app-iam')
OTHER_SECRET = secret_arn('other')


def no_pin_message(key: str) -> str:
    """The refusal text for a target without a pin."""
    return (
        f"No secret is configured for '{key}'. The server operator must add "
        f'--secret_arn {key}=<secret ARN> to the MCP server configuration and '
        'restart the server.'
    )


@pytest.fixture
def env(fake_aws):
    """Aurora, Multi-AZ, standalone + replica targets and their secrets."""
    fake_aws.rds.add_aurora_cluster('clustera')
    fake_aws.rds.add_multi_az_cluster('maz1')
    fake_aws.rds.add_instance('db1', port=5433, master_secret=secret_arn('rds!db-db1'))
    fake_aws.rds.add_instance('db1-replica', port=5433, replica_of='db1')
    fake_aws.secrets.add(APP_SECRET, 'app_ro')
    fake_aws.secrets.add(IAM_SECRET, 'app_iam')
    fake_aws.secrets.add(OTHER_SECRET, 'other_user')
    return fake_aws


def pin(key: str, arn: str) -> None:
    """Pin a secret to a target, as --secret_arn does at startup."""
    server.configured_secret_arns[key] = arn


def secret_for(method: ConnectionMethod) -> str:
    """The pinned secret the tests use for a method (IAM has its own user)."""
    return IAM_SECRET if method == PG_IAM else APP_SECRET


async def connect(**kwargs) -> dict:
    """Call connect_to_database and parse its response."""
    kwargs.setdefault('region', REGION)
    kwargs.setdefault('database_type', DatabaseType.APG)
    kwargs.setdefault('database', 'postgres')
    return json.loads(await server.connect_to_database(**kwargs))


def only_connection() -> Any:
    """Return the single cached connection."""
    connections = cached_connections()
    assert len(connections) == 1, connections
    return connections[0]


def assert_authenticated_with(env, method: ConnectionMethod, arn: str) -> None:
    """The single cached connection authenticated with ``arn``."""
    conn = only_connection()
    if method == RDS_API:
        assert conn.secret_arn == arn
        assert any(c.get('secretArn') == arn for c in env.data_api.calls)
    elif method == PG_WIRE:
        assert conn.secret_arn == arn
        assert conn.user == env.secrets.payloads[arn]['username']
    else:
        assert conn.is_iam_auth is True
        assert conn.user == env.secrets.payloads[arn]['username']


def assert_refused_without_side_effects(env, result: dict, message: str) -> None:
    """The call was refused before any secret, proxy, Data API or pool use."""
    assert result == {'status': 'Failed', 'error': message}
    assert env.secrets.calls == []
    assert env.rds.proxy_calls() == []
    assert env.data_api.calls == []
    assert env.pg.opened == []
    assert server.db_connection_map.list_connections() == []


class TestClusterPath:
    """CL-*: Aurora and Multi-AZ clusters, keyed by AWS DBClusterIdentifier."""

    @pytest.mark.parametrize('method', ALL_METHODS)
    @pytest.mark.parametrize('identifier', ['clustera', 'ClusterA', 'CLUSTERA'])
    async def test_pin_is_found_in_any_case(self, env, method, identifier):
        """CL-1."""
        pin('clustera', secret_for(method))
        result = await connect(connection_method=method, cluster_identifier=identifier)
        assert result['cluster_identifier'] == 'clustera'
        assert_authenticated_with(env, method, secret_for(method))

    @pytest.mark.parametrize('method', ALL_METHODS)
    async def test_unknown_cluster_is_refused(self, env, method):
        """CL-2."""
        pin('nope', APP_SECRET)
        result = await connect(connection_method=method, cluster_identifier='nope')
        assert result['status'] == 'Failed'
        assert server.db_connection_map.list_connections() == []

    @pytest.mark.parametrize('method', ALL_METHODS)
    async def test_unpinned_cluster_is_refused_before_anything_else(self, env, method):
        """CL-3, CL-9: refused, and the cluster's master secret is never used."""
        env.rds.proxies.append({'DBProxyName': 'p', 'Status': 'available'})
        server.configured_rds_proxy_mode = server.RDS_PROXY_AUTO
        result = await connect(connection_method=method, cluster_identifier='ClusterA')
        assert_refused_without_side_effects(env, result, no_pin_message('clustera'))

    async def test_refusal_names_only_the_requested_target(self, env):
        """CL-4."""
        pin('maz1', APP_SECRET)
        pin('db1.abc123.us-east-1.rds.amazonaws.com', APP_SECRET)
        result = await connect(connection_method=PG_WIRE, cluster_identifier='clustera')
        assert result['error'] == no_pin_message('clustera')
        assert 'maz1' not in result['error']
        assert 'db1' not in result['error']

    @pytest.mark.parametrize('method', PG_METHODS)
    async def test_endpoint_outside_the_cluster_is_refused(self, env, method):
        """CL-5."""
        pin('clustera', secret_for(method))
        result = await connect(
            connection_method=method,
            cluster_identifier='clustera',
            db_endpoint='attacker.example.com',
        )
        assert result['status'] == 'Failed'
        assert "does not match any endpoint of cluster 'clustera'" in result['error']
        assert server.db_connection_map.list_connections() == []

    @pytest.mark.parametrize('method', PG_METHODS)
    @pytest.mark.parametrize('which', ['writer', 'reader', 'custom', 'member'])
    async def test_every_cluster_endpoint_uses_the_cluster_pin(self, env, method, which):
        """CL-6: host comes from AWS, the pin from the cluster."""
        props = env.rds.clusters['clustera']
        host = {
            'writer': props['Endpoint'],
            'reader': props['ReaderEndpoint'],
            'custom': props['CustomEndpoints'][0],
            'member': env.rds.endpoint_of('clustera-instance-2'),
        }[which]
        pin('clustera', secret_for(method))
        result = await connect(
            connection_method=method, cluster_identifier='clustera', db_endpoint=host.upper()
        )
        assert result['db_endpoint'] == host
        assert only_connection().host == host
        assert_authenticated_with(env, method, secret_for(method))

    @pytest.mark.parametrize(
        'cluster,database_type',
        [('clustera', DatabaseType.RPG), ('maz1', DatabaseType.APG), ('maz1', DatabaseType.RPG)],
    )
    async def test_database_type_does_not_change_the_cluster_path(
        self, env, cluster, database_type
    ):
        """CL-7."""
        pin(cluster, APP_SECRET)
        result = await connect(
            connection_method=PG_WIRE, cluster_identifier=cluster, database_type=database_type
        )
        assert result['cluster_identifier'] == cluster
        assert_authenticated_with(env, PG_WIRE, APP_SECRET)

    async def test_apg_without_cluster_identifier_is_refused(self, env):
        """CL-8."""
        result = await connect(
            connection_method=PG_WIRE,
            cluster_identifier='',
            db_endpoint=env.rds.endpoint_of('db1'),
        )
        assert result['status'] == 'Failed'
        assert 'cluster_identifier' in result['error']

    async def test_pinning_the_master_secret_is_an_explicit_choice(self, env):
        """CL-9: the master secret works only when the operator pins it."""
        master = env.rds.clusters['clustera']['MasterUserSecret']['SecretArn']
        env.secrets.add(master, 'postgres')
        pin('clustera', master)
        result = await connect(connection_method=PG_WIRE, cluster_identifier='clustera')
        assert_authenticated_with(env, PG_WIRE, master)
        # Allowed under the default warn policy, with the advisory.
        assert result['advisories'][0]['code'] == 'over_privileged_role'


class TestInstancePath:
    """IN-*: standalone RDS instances, keyed by AWS Endpoint.Address."""

    @pytest.mark.parametrize('method', PG_METHODS)
    @pytest.mark.parametrize('case', [str.lower, str.upper, str.title])
    async def test_pin_is_found_in_any_case(self, env, method, case):
        """IN-1."""
        host = env.rds.endpoint_of('db1')
        pin(host, secret_for(method))
        result = await connect(
            connection_method=method,
            database_type=DatabaseType.RPG,
            cluster_identifier='',
            db_endpoint=case(host),
        )
        assert result['db_endpoint'] == host
        assert result['port'] == 5433
        assert_authenticated_with(env, method, secret_for(method))

    async def test_unknown_endpoint_is_refused(self, env):
        """IN-2."""
        result = await connect(
            connection_method=PG_WIRE,
            database_type=DatabaseType.RPG,
            cluster_identifier='',
            db_endpoint='nothing.example.com',
        )
        assert result['status'] == 'Failed'
        assert server.db_connection_map.list_connections() == []

    @pytest.mark.parametrize('method', PG_METHODS)
    @pytest.mark.parametrize(
        'member,cluster', [('clustera-instance-1', 'clustera'), ('maz1-instance-2', 'maz1')]
    )
    async def test_cluster_member_is_refused_even_when_pinned(self, env, method, member, cluster):
        """IN-3: a member must be reached through its cluster's pin."""
        host = env.rds.endpoint_of(member)
        pin(host, secret_for(method))
        result = await connect(
            connection_method=method,
            database_type=DatabaseType.RPG,
            cluster_identifier='',
            db_endpoint=host,
        )
        assert result == {
            'status': 'Failed',
            'error': (
                f"Instance '{member}' belongs to cluster '{cluster}'; connect with "
                f"cluster_identifier='{cluster}' (and this db_endpoint to target this "
                'instance).'
            ),
        }
        assert env.secrets.calls == []
        assert server.db_connection_map.list_connections() == []

    @pytest.mark.parametrize('method', PG_METHODS)
    async def test_unpinned_instance_is_refused(self, env, method):
        """IN-4, IN-7: the instance's own master secret and username are never used."""
        host = env.rds.endpoint_of('db1')
        result = await connect(
            connection_method=method,
            database_type=DatabaseType.RPG,
            cluster_identifier='',
            db_endpoint=host,
        )
        assert_refused_without_side_effects(env, result, no_pin_message(host))

    async def test_read_replica_needs_its_own_pin(self, env):
        """IN-5."""
        primary = env.rds.endpoint_of('db1')
        replica = env.rds.endpoint_of('db1-replica')
        pin(primary, APP_SECRET)
        refused = await connect(
            connection_method=PG_WIRE,
            database_type=DatabaseType.RPG,
            cluster_identifier='',
            db_endpoint=replica,
        )
        assert refused['error'] == no_pin_message(replica)

        pin(replica, OTHER_SECRET)
        result = await connect(
            connection_method=PG_WIRE,
            database_type=DatabaseType.RPG,
            cluster_identifier='',
            db_endpoint=replica,
        )
        assert result['db_endpoint'] == replica
        assert_authenticated_with(env, PG_WIRE, OTHER_SECRET)

    @pytest.mark.parametrize('method', PG_METHODS)
    async def test_empty_endpoint_is_refused(self, env, method):
        """DA-10: a standalone instance can only be found by its endpoint."""
        result = await connect(
            connection_method=method, database_type=DatabaseType.RPG, cluster_identifier=''
        )
        assert result == {
            'status': 'Failed',
            'error': (
                'db_endpoint is required for a standalone RDS instance (no '
                'cluster_identifier). Pass the instance endpoint, or pass '
                'cluster_identifier for a cluster.'
            ),
        }


class TestPgWireAndIam:
    """PW-*: what each Postgres-protocol method takes from the pin."""

    async def test_iam_accepts_a_username_only_pin(self, env):
        """PW-2: IAM takes the username from the pin without requiring a password."""
        env.secrets.payloads[IAM_SECRET] = {'username': 'app_iam'}
        pin('clustera', IAM_SECRET)
        result = await connect(connection_method=PG_IAM, cluster_identifier='clustera')
        assert result['cluster_identifier'] == 'clustera'
        assert_authenticated_with(env, PG_IAM, IAM_SECRET)

    async def test_password_auth_rejects_a_username_only_pin(self, env):
        """PW-2: password authentication still requires a password in the pin."""
        env.secrets.payloads[IAM_SECRET] = {'username': 'app_iam'}
        pin('clustera', IAM_SECRET)
        result = await connect(connection_method=PG_WIRE, cluster_identifier='clustera')
        assert result['status'] == 'Failed'
        assert 'password' in result['error']

    async def test_iam_never_falls_back_to_master_username(self, env):
        """PW-3: an unpinned regular cluster over IAM is refused, not run as postgres."""
        result = await connect(connection_method=PG_IAM, cluster_identifier='clustera')
        assert_refused_without_side_effects(env, result, no_pin_message('clustera'))

    async def test_proxy_that_registers_the_pin_is_used(self, env):
        """PW-4: proxied, but the identity and pin stay the instance's."""
        host = env.rds.endpoint_of('db1')
        proxy = env.rds.add_instance_proxy('p1', 'db1', secret=APP_SECRET)
        pin(host, APP_SECRET)
        server.configured_rds_proxy_mode = server.RDS_PROXY_AUTO
        result = await connect(
            connection_method=PG_WIRE,
            database_type=DatabaseType.RPG,
            cluster_identifier='',
            db_endpoint=host,
        )
        assert result['db_endpoint'] == host
        assert result['proxy_endpoint'] == proxy['Endpoint']
        assert only_connection().host == proxy['Endpoint']

    async def test_proxy_that_registers_another_secret_is_skipped(self, env):
        """PW-4: a proxy that would reject the pinned secret is not used."""
        host = env.rds.endpoint_of('db1')
        env.rds.add_instance_proxy('p1', 'db1', secret=OTHER_SECRET)
        pin(host, APP_SECRET)
        server.configured_rds_proxy_mode = server.RDS_PROXY_AUTO
        result = await connect(
            connection_method=PG_WIRE,
            database_type=DatabaseType.RPG,
            cluster_identifier='',
            db_endpoint=host,
        )
        assert 'proxy_endpoint' not in result
        assert only_connection().host == host

    async def test_tls_settings_are_passed_through(self, env):
        """PW-5."""
        server.configured_sslmode = 'verify-ca'
        try:
            pin('clustera', APP_SECRET)
            await connect(connection_method=PG_WIRE, cluster_identifier='clustera')
            assert only_connection().sslmode == 'verify-ca'
        finally:
            server.configured_sslmode = 'verify-full'


async def test_superuser_pin_is_refused_under_enforce(env):
    """PC-1: the guardrail still applies to a pinned master."""
    env.secrets.add(APP_SECRET, 'postgres')
    assert env.privileges['postgres'] == SUPERUSER
    pin('clustera', APP_SECRET)
    server.privilege_check_policy = server.PRIVILEGE_CHECK_ENFORCE
    result = await connect(connection_method=PG_WIRE, cluster_identifier='clustera')
    assert result['status'] == 'Failed'
    assert 'over-privileged' in result['error']
    assert server.db_connection_map.list_connections() == []


class TestCachedConnectionContract:
    """L2: rds_proxy is checked on a cache hit too."""

    async def _connect(self, env, **kwargs):
        """Connect to the standalone instance over PG wire."""
        return await connect(
            connection_method=PG_WIRE,
            database_type=DatabaseType.RPG,
            cluster_identifier='',
            db_endpoint=env.rds.endpoint_of('db1'),
            **kwargs,
        )

    async def test_invalid_rds_proxy_is_refused_on_a_cache_hit(self, env):
        """An unrecognized rds_proxy is refused even when the target is cached."""
        pin(env.rds.endpoint_of('db1'), APP_SECRET)
        assert 'status' not in await self._connect(env)
        result = await self._connect(env, rds_proxy='bogus')
        assert result == {
            'status': 'Failed',
            'error': "rds_proxy must be 'off' or 'auto', got 'bogus'",
        }

    async def test_rds_proxy_differing_from_the_saved_connection_is_refused(self, env):
        """rds_proxy='off' is refused when the saved connection goes through a proxy."""
        host = env.rds.endpoint_of('db1')
        proxy = env.rds.add_instance_proxy('p1', 'db1', secret=APP_SECRET)
        pin(host, APP_SECRET)
        server.configured_rds_proxy_mode = server.RDS_PROXY_AUTO
        assert 'proxy_endpoint' in await self._connect(env)
        result = await self._connect(env, rds_proxy='off')
        assert result == {
            'status': 'Failed',
            'error': (
                'A connection to this target already exists through RDS Proxy '
                f"'{proxy['Endpoint']}'. Omit rds_proxy, or pass 'auto'."
            ),
        }
        # Matching or omitted values reuse the saved connection.
        assert 'proxy_endpoint' in await self._connect(env, rds_proxy='AUTO')
        assert 'proxy_endpoint' in await self._connect(env)


async def test_cluster_record_without_an_aws_identifier_is_refused(env):
    """L3: the pin key must come from AWS; never fall back to the caller's string."""
    record = dict(env.rds.clusters['clustera'])
    record.pop('DBClusterIdentifier')
    pin('clustera', APP_SECRET)
    with patch.object(server, 'internal_get_cluster_properties', return_value=record):
        result = await connect(connection_method=PG_WIRE, cluster_identifier='clustera')
    assert result == {
        'status': 'Failed',
        'error': "AWS reports no DBClusterIdentifier for cluster 'clustera'.",
    }
    assert server.db_connection_map.list_connections() == []

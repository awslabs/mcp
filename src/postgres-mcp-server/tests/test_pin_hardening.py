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

"""Hardening of the pin allowlist from the second review of PR 5248.

Covers: the express master fallback limited to clusters this process created,
region as part of a target's identity, reporting the real port, the
concurrent-connect path, the rds_proxy comparison, IAM access-denied handling
on both identity branches, startup flag validation, avoiding repeated AWS
calls on reconnect, reporting a created cluster when a create helper fails
late, and retrying the express login probe.
"""

import asyncio
import json
import pytest
import sys
from awslabs.postgres_mcp_server import server
from awslabs.postgres_mcp_server.connection import cp_api_connection
from awslabs.postgres_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
)
from awslabs.postgres_mcp_server.connection.psycopg_pool_connection import PsycopgPoolConnection
from botocore.exceptions import ClientError
from loguru import logger
from pin_fakes import REGION, cached_connections, client_error, secret_arn
from unittest.mock import MagicMock, patch


RDS_API = ConnectionMethod.RDS_API
PG_WIRE = ConnectionMethod.PG_WIRE_PROTOCOL
PG_IAM = ConnectionMethod.PG_WIRE_IAM_PROTOCOL
APP_SECRET = secret_arn('app-ro')
OTHER_REGION = 'eu-west-1'


async def connect(**kwargs) -> dict:
    """Call connect_to_database and parse its response."""
    kwargs.setdefault('region', REGION)
    kwargs.setdefault('database_type', DatabaseType.APG)
    kwargs.setdefault('database', 'postgres')
    return json.loads(await server.connect_to_database(**kwargs))


def create_express(cluster_id: str = 'exp1', region: str = REGION) -> dict:
    """Run express create_cluster; the cluster must already exist in the fake."""
    with (
        patch.object(server, 'internal_create_express_cluster'),
        patch.object(server, 'setup_aurora_iam_policy_for_current_user'),
    ):
        return json.loads(
            server.create_cluster(
                region=region, cluster_identifier=cluster_id, with_express_configuration=True
            )
        )


@pytest.fixture
def env(fake_aws):
    """Aurora, express and standalone targets; a least-privilege secret."""
    fake_aws.rds.add_aurora_cluster('prod')
    fake_aws.rds.add_express_cluster('exp1')
    fake_aws.rds.add_instance('db1', port=5433)
    fake_aws.secrets.add(APP_SECRET, 'app_ro')
    return fake_aws


class TestExpressFallbackScope:
    """Blocker 1: the master fallback applies only to express clusters this process created."""

    async def test_unpinned_express_cluster_not_created_here_is_refused(self, env):
        """An express-shaped cluster (for example a restored snapshot) is not trusted."""
        result = await connect(connection_method=PG_IAM, cluster_identifier='exp1')
        assert result == {
            'status': 'Failed',
            'error': (
                "No secret is configured for 'exp1'. The server operator must add "
                '--secret_arn exp1=<secret ARN> to the MCP server configuration and '
                'restart the server.'
            ),
        }
        assert cached_connections() == []

    async def test_express_cluster_created_by_this_process_falls_back(self, env):
        """After create_cluster, the unpinned express cluster connects as its master."""
        create_express()
        server.db_connection_map.map.clear()
        result = await connect(connection_method=PG_IAM, cluster_identifier='EXP1')
        assert result['cluster_identifier'] == 'exp1'
        (conn,) = cached_connections()
        assert conn.user == 'postgres'

    async def test_created_in_another_region_does_not_count(self, env):
        """The record of created clusters includes the region."""
        create_express(region=OTHER_REGION)
        server.db_connection_map.map.clear()
        result = await connect(connection_method=PG_IAM, cluster_identifier='exp1')
        assert result['error'].startswith("No secret is configured for 'exp1'.")

    def test_unpinned_express_startup_target_is_refused(self, env, monkeypatch):
        """At startup nothing has been created yet, so an unpinned express target is refused."""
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
                'PG_WIRE_IAM_PROTOCOL',
                '--database',
                'postgres',
                '--db_cluster_arn',
                f'arn:aws:rds:{REGION}:123456789012:cluster:exp1',
            ],
        )
        monkeypatch.setattr(server.mcp, 'run', lambda: None)
        with pytest.raises(SystemExit) as excinfo:
            server.main()
        assert excinfo.value.code == 1


class TestRegion:
    """Blocker 2: region is part of a target's identity."""

    async def test_same_name_in_another_region_is_refused(self, env):
        """The second region's connect must not get the first region's connection."""
        server.configured_secret_arns['prod'] = APP_SECRET
        first = await connect(connection_method=RDS_API, cluster_identifier='prod')
        assert 'status' not in first
        env.rds.calls.clear()
        # A secret in the other region, so only the region conflict is in play.
        other_secret = APP_SECRET.replace(REGION, OTHER_REGION)
        env.secrets.add(other_secret, 'app_ro')
        server.configured_secret_arns['prod'] = other_secret
        second = await connect(
            connection_method=RDS_API, cluster_identifier='prod', region=OTHER_REGION
        )
        assert second == {
            'status': 'Failed',
            'error': (
                f"A connection to 'prod' in region {REGION} already exists. Targets with "
                f'the same name in different regions cannot be used in one server '
                f'session; restart the server to switch to region {OTHER_REGION}.'
            ),
        }
        assert len(cached_connections()) == 1

    async def test_pin_in_another_region_is_refused(self, env):
        """A pin whose secret lives in another region does not apply to this target."""
        server.configured_secret_arns['prod'] = APP_SECRET  # us-east-1 secret
        result = await connect(
            connection_method=PG_WIRE, cluster_identifier='prod', region=OTHER_REGION
        )
        assert result == {
            'status': 'Failed',
            'error': (
                f"The secret pinned for 'prod' is in region {REGION}, but the target is in "
                f"{OTHER_REGION}. Pin a secret from the target's region."
            ),
        }
        assert env.secrets.calls == []
        assert cached_connections() == []

    async def test_store_path_checks_a_connection_saved_meanwhile(self, env):
        """When get_or_set returns an existing connection, it is checked like a cache hit."""
        server.configured_secret_arns['prod'] = APP_SECRET
        assert 'status' not in await connect(connection_method=RDS_API, cluster_identifier='prod')
        other_secret = APP_SECRET.replace(REGION, OTHER_REGION)
        env.secrets.add(other_secret, 'app_ro')
        server.configured_secret_arns['prod'] = other_secret
        with pytest.raises(ValueError, match=f"'prod' in region {REGION} already exists"):
            server.internal_create_connection(
                region=OTHER_REGION,
                database_type=DatabaseType.APG,
                connection_method=RDS_API,
                cluster_identifier='prod',
                reuse=False,
            )

    def test_pins_are_read_in_their_own_region_at_startup(self, env, monkeypatch):
        """A pin for a target in another region is checked in the secret's region."""
        other_secret = APP_SECRET.replace(REGION, OTHER_REGION)
        monkeypatch.setattr(
            sys, 'argv', ['server.py', '--region', REGION, '--secret_arn', f'prod={other_secret}']
        )
        monkeypatch.setattr(server.mcp, 'run', lambda: None)
        with patch.object(server, 'validate_secret_arn_at_startup') as check:
            server.main()
        check.assert_called_once_with(other_secret, OTHER_REGION, require_password=False)


async def test_connection_info_reports_the_real_port(env):
    """Finding 4: get_database_connection_info shows the port the target listens on."""
    host = env.rds.endpoint_of('db1')
    server.configured_secret_arns[host] = APP_SECRET
    await connect(
        connection_method=PG_WIRE,
        database_type=DatabaseType.RPG,
        cluster_identifier='',
        db_endpoint=host,
    )
    (info,) = json.loads(server.get_database_connection_info())
    assert info['port'] == 5433


class TestConcurrentConnects:
    """Finding 5: the call that loses a race still checks its own parameters."""

    async def test_losing_call_with_a_differing_rds_proxy_is_refused(self, env, monkeypatch):
        """'off' and 'auto' racing to the same target: the loser is told, not silently served."""
        host = env.rds.endpoint_of('db1')
        env.rds.add_instance_proxy('p1', 'db1', secret=APP_SECRET)
        server.configured_secret_arns[host] = APP_SECRET
        real_validate = server.validate_connection

        async def slow_validate(conn, policy):
            # The proxied (auto) call validates slower, so the direct one wins.
            await asyncio.sleep(0.05 if conn.proxy_endpoint else 0.01)
            await real_validate(conn, policy)

        monkeypatch.setattr(server, 'validate_connection', slow_validate)
        args = {
            'connection_method': PG_WIRE,
            'database_type': DatabaseType.RPG,
            'cluster_identifier': '',
            'db_endpoint': host,
        }
        direct, auto = await asyncio.gather(
            connect(**args, rds_proxy='off'), connect(**args, rds_proxy='auto')
        )
        assert 'status' not in direct
        assert auto['status'] == 'Failed'
        assert "rds_proxy='off'" in auto['error']
        assert len(cached_connections()) == 1

    async def test_close_error_on_the_losing_connection_does_not_fail_the_call(
        self, env, monkeypatch
    ):
        """The caller still gets the cached connection if closing its spare one fails."""
        server.configured_secret_arns['prod'] = APP_SECRET
        real_validate = server.validate_connection

        async def slow_validate(conn, policy):
            await asyncio.sleep(0.02)
            await real_validate(conn, policy)

        async def failing_close(conn):
            raise RuntimeError('close failed')

        monkeypatch.setattr(server, 'validate_connection', slow_validate)
        monkeypatch.setattr(PsycopgPoolConnection, 'close', failing_close)
        first, second = await asyncio.gather(
            connect(connection_method=PG_WIRE, cluster_identifier='prod'),
            connect(connection_method=PG_WIRE, cluster_identifier='prod'),
        )
        assert 'status' not in first and 'status' not in second
        assert len(cached_connections()) == 1


class TestProxyComparison:
    """Finding 6: compare whether a proxy is actually in use, not the requested mode."""

    async def test_direct_connection_saved_under_auto_accepts_off(self, env):
        """A custom endpoint is never proxied, so 'off' matches what is saved."""
        server.configured_rds_proxy_mode = server.RDS_PROXY_AUTO
        server.configured_secret_arns['prod'] = APP_SECRET
        custom = env.rds.clusters['prod']['CustomEndpoints'][0]
        first = await connect(
            connection_method=PG_WIRE, cluster_identifier='prod', db_endpoint=custom
        )
        assert 'proxy_endpoint' not in first
        again = await connect(
            connection_method=PG_WIRE,
            cluster_identifier='prod',
            db_endpoint=custom,
            rds_proxy='off',
        )
        assert 'status' not in again

    async def test_proxied_connection_refuses_off(self, env):
        """A saved proxied connection cannot satisfy rds_proxy='off'."""
        host = env.rds.endpoint_of('db1')
        proxy = env.rds.add_instance_proxy('p1', 'db1', secret=APP_SECRET)
        server.configured_secret_arns[host] = APP_SECRET
        args = {
            'connection_method': PG_WIRE,
            'database_type': DatabaseType.RPG,
            'cluster_identifier': '',
            'db_endpoint': host,
        }
        assert 'proxy_endpoint' in await connect(**args, rds_proxy='auto')
        refused = await connect(**args, rds_proxy='off')
        assert refused['error'] == (
            f'A connection to this target already exists through RDS Proxy '
            f"'{proxy['Endpoint']}'. Omit rds_proxy, or pass 'auto'."
        )

    async def test_connection_saved_under_off_refuses_auto(self, env):
        """'auto' might have found a proxy, so a connection made with 'off' does not satisfy it."""
        server.configured_secret_arns['prod'] = APP_SECRET
        assert 'status' not in await connect(connection_method=PG_WIRE, cluster_identifier='prod')
        refused = await connect(
            connection_method=PG_WIRE, cluster_identifier='prod', rds_proxy='auto'
        )
        assert refused['error'] == (
            'A connection to this target already exists without RDS Proxy detection '
            "(rds_proxy='off'). Omit rds_proxy, or pass 'off'."
        )


@pytest.fixture
def iam_clients():
    """Fake STS and IAM clients for setup_aurora_iam_policy_for_current_user."""
    sts, iam = MagicMock(), MagicMock()

    class _Exceptions:
        NoSuchEntityException = type('NoSuchEntityException', (ClientError,), {})
        EntityAlreadyExistsException = type('EntityAlreadyExistsException', (ClientError,), {})
        LimitExceededException = type('LimitExceededException', (ClientError,), {})

    iam.exceptions = _Exceptions()
    iam.get_policy.side_effect = iam.exceptions.NoSuchEntityException(
        {'Error': {'Code': 'NoSuchEntity'}}, 'GetPolicy'
    )
    iam.create_policy.return_value = {
        'Policy': {'Arn': 'arn:aws:iam::123456789012:policy/AuroraIAMAuth-postgres'}
    }
    with patch('boto3.client', side_effect=lambda name, **kw: sts if name == 'sts' else iam):
        yield sts, iam


def _setup_iam():
    return cp_api_connection.setup_aurora_iam_policy_for_current_user(
        db_user='postgres', cluster_resource_id='cluster-ABC', cluster_region=REGION
    )


class TestIamAccessDenied:
    """Finding 7: access denied is handled the same way for IAM users and roles."""

    def test_iam_user_without_attach_permission_is_tolerated(self, iam_clients):
        """An IAM user lacking iam:AttachUserPolicy gets the policy ARN back, not an error."""
        sts, iam = iam_clients
        sts.get_caller_identity.return_value = {
            'Account': '123456789012',
            'Arn': 'arn:aws:iam::123456789012:user/alice',
            'UserId': 'AIDAEXAMPLE',
        }
        iam.list_attached_user_policies.return_value = {'AttachedPolicies': []}
        iam.attach_user_policy.side_effect = client_error('AccessDenied', 'AttachUserPolicy')
        assert _setup_iam() == 'arn:aws:iam::123456789012:policy/AuroraIAMAuth-postgres'

    def test_role_summary_listing_failure_after_attach_is_not_reported_as_attach_failure(
        self, iam_clients
    ):
        """Attach succeeded; failing to list afterwards must not trigger 'manual steps'."""
        sts, iam = iam_clients
        sts.get_caller_identity.return_value = {
            'Account': '123456789012',
            'Arn': 'arn:aws:sts::123456789012:assumed-role/runner/s',
            'UserId': 'AROAEXAMPLE:s',
        }
        iam.list_attached_role_policies.side_effect = [
            {'AttachedPolicies': []},
            client_error('AccessDenied', 'ListAttachedRolePolicies'),
        ]
        messages: list = []
        sink = logger.add(lambda m: messages.append(str(m)), level='INFO', format='{message}')
        try:
            assert _setup_iam() == 'arn:aws:iam::123456789012:policy/AuroraIAMAuth-postgres'
        finally:
            logger.remove(sink)
        iam.attach_role_policy.assert_called_once()
        assert not any('MANUAL STEPS REQUIRED' in m for m in messages)


def run_main(monkeypatch, *args):
    """Run main() with argv; mcp.run is a no-op."""
    monkeypatch.setattr(sys, 'argv', ['server.py', '--region', REGION, *args])
    monkeypatch.setattr(server.mcp, 'run', lambda: None)
    server.main()


@pytest.fixture
def logs():
    """Capture loguru messages including any exception traceback."""
    captured: list = []
    sink = logger.add(
        lambda m: captured.append(str(m)), level='ERROR', format='{message}\n{exception}'
    )
    yield captured
    logger.remove(sink)


class TestStartupFlags:
    """Finding 8: bad enum flags are named; unexpected errors keep their traceback."""

    @pytest.mark.parametrize(
        'args,message',
        [
            (
                ['--db_type', 'APG', '--connection_method', 'pgwire'],
                "Invalid --connection_method 'pgwire': use RDS_API, PG_WIRE_PROTOCOL or "
                'PG_WIRE_IAM_PROTOCOL.',
            ),
            (
                ['--db_type', 'aurora', '--connection_method', 'RDS_API'],
                "Invalid --db_type 'aurora': use APG or RPG.",
            ),
            (['--db_type', 'APG'], '--connection_method is required with --db_type.'),
        ],
    )
    def test_bad_enum_flag_exits_2_naming_the_flag(self, env, monkeypatch, logs, args, message):
        """The error names the flag and the accepted values."""
        with pytest.raises(SystemExit) as excinfo:
            run_main(monkeypatch, *args, '--database', 'postgres')
        assert excinfo.value.code == 2
        assert any(message in line for line in logs), logs

    def test_unexpected_error_keeps_its_traceback(self, env, monkeypatch, logs):
        """A programming error is reported with its traceback, not just str(e)."""
        with patch.object(server, 'internal_create_connection', side_effect=RuntimeError('boom')):
            with pytest.raises(SystemExit) as excinfo:
                run_main(
                    monkeypatch,
                    '--db_type',
                    'APG',
                    '--connection_method',
                    'RDS_API',
                    '--db_cluster_arn',
                    f'arn:aws:rds:{REGION}:123456789012:cluster:prod',
                    '--database',
                    'postgres',
                )
        assert excinfo.value.code == 1
        assert any('Traceback' in line and 'RuntimeError: boom' in line for line in logs), logs


class TestNoRepeatedAwsCalls:
    """Finding 9: reconnecting does not repeat the AWS lookups or build a new connection."""

    async def test_reconnect_with_empty_endpoint_builds_nothing_new(self, env, monkeypatch):
        """Only the cluster describe needed to resolve the key is repeated."""
        server.configured_rds_proxy_mode = server.RDS_PROXY_AUTO
        server.configured_secret_arns['prod'] = APP_SECRET
        assert 'status' not in await connect(connection_method=PG_IAM, cluster_identifier='prod')
        built = []
        real_init = PsycopgPoolConnection.__init__

        def counting_init(self, *a, **kw):
            built.append(1)
            real_init(self, *a, **kw)

        monkeypatch.setattr(PsycopgPoolConnection, '__init__', counting_init)
        env.rds.calls.clear()
        env.secrets.calls.clear()
        again = await connect(connection_method=PG_IAM, cluster_identifier='prod')
        assert 'status' not in again
        assert built == []
        assert env.secrets.calls == []
        assert env.rds.proxy_calls() == []
        assert [name for name, _ in env.rds.calls] == ['describe_db_clusters']

    def test_express_create_builds_the_connection_once(self, env):
        """The probe's settings are reused for the saved connection; no second resolve."""
        with patch.object(
            server, 'internal_create_connection', wraps=server.internal_create_connection
        ) as spy:
            result = create_express()
        assert result['connection'] == 'saved'
        assert spy.call_count == 1


class TestLateCreateFailures:
    """Summary item: a failure inside a create helper after AWS accepted the create."""

    def test_express_helper_wait_failure_reports_the_created_cluster(self, env):
        """create_db_cluster succeeded but the wait failed: the cluster still exists."""
        rds = MagicMock()
        rds.get_waiter.return_value.wait.side_effect = RuntimeError('waiter gave up')
        with patch.object(cp_api_connection, 'internal_create_rds_client', return_value=rds):
            with pytest.raises(cp_api_connection.ClusterCreatedError) as excinfo:
                cp_api_connection.internal_create_express_cluster('exp9', REGION)
        assert excinfo.value.cluster_identifier == 'exp9'
        with patch.object(
            server,
            'internal_create_express_cluster',
            side_effect=cp_api_connection.ClusterCreatedError('exp9', RuntimeError('waiter')),
        ):
            result = json.loads(
                server.create_cluster(
                    region=REGION, cluster_identifier='exp9', with_express_configuration=True
                )
            )
        assert result['status'] == 'Completed'
        assert result['connection'] == 'not_saved'
        assert result['next_steps'].startswith("Cluster 'exp9' was created and is running")

    def test_serverless_helper_instance_failure_reports_the_created_cluster(self, env):
        """The cluster was created but its instance failed: the job says the cluster exists."""
        rds = MagicMock()
        rds.create_db_cluster.return_value = {'DBCluster': {'Status': 'creating'}}
        rds.create_db_instance.side_effect = client_error(
            'InsufficientCapacity', 'CreateDBInstance'
        )
        with patch.object(cp_api_connection, 'internal_create_rds_client', return_value=rds):
            with pytest.raises(cp_api_connection.ClusterCreatedError):
                cp_api_connection.internal_create_serverless_cluster(
                    region=REGION,
                    cluster_identifier='srv9',
                    engine_version='17.5',
                    database_name='postgres',
                )
        server.async_job_status['job-9'] = {'state': 'pending', 'result': None}
        with patch.object(
            server,
            'internal_create_serverless_cluster',
            side_effect=cp_api_connection.ClusterCreatedError('srv9', RuntimeError('capacity')),
        ):
            server.create_cluster_worker(
                job_id='job-9',
                region=REGION,
                cluster_identifier='srv9',
                engine_version='17.5',
                database='postgres',
            )
        status = server.get_job_status('job-9')
        assert status['state'] == 'failed'
        assert status['result'].startswith("Cluster 'srv9' was created and is still running")

    def test_failure_before_aws_accepted_the_create_claims_nothing(self, env):
        """If create_db_cluster itself fails, no cluster is claimed."""
        rds = MagicMock()
        rds.create_db_cluster.side_effect = client_error('DBClusterAlreadyExistsFault', 'Create')
        with patch.object(cp_api_connection, 'internal_create_rds_client', return_value=rds):
            with pytest.raises(ClientError):
                cp_api_connection.internal_create_express_cluster('exp9', REGION)


class TestExpressProbeRetry:
    """Summary item: the express login probe retries while IAM access propagates."""

    def test_login_failures_are_retried_until_one_succeeds(self, env, monkeypatch):
        """Two failed logins, then success: the connection is saved."""
        monkeypatch.setattr(server, 'EXPRESS_PROBE_RETRY_DELAY_SECONDS', 0)
        env.pg.fail_connect = None
        failures = {'left': 2}
        real_init = PsycopgPoolConnection.initialize_pool

        async def flaky(conn):
            if failures['left']:
                failures['left'] -= 1
                raise ConnectionError('PAM authentication failed')
            await real_init(conn)

        monkeypatch.setattr(PsycopgPoolConnection, 'initialize_pool', flaky)
        result = create_express()
        assert result['connection'] == 'saved'
        assert failures['left'] == 0

    def test_persistent_login_failure_says_to_retry_connect(self, env, monkeypatch):
        """When logins keep failing, next_steps says to try connect_to_database again."""
        monkeypatch.setattr(server, 'EXPRESS_PROBE_RETRY_DELAY_SECONDS', 0)
        env.pg.fail_connect = ConnectionError('PAM authentication failed')
        result = create_express()
        assert result['connection'] == 'not_saved'
        assert 'Try connect_to_database for this cluster again in a minute' in result['next_steps']

    def test_privilege_rejection_is_not_retried(self, env, monkeypatch):
        """Under enforce the master is refused at once; retrying would not change that."""
        monkeypatch.setattr(server, 'EXPRESS_PROBE_RETRY_DELAY_SECONDS', 0)
        server.privilege_check_policy = server.PRIVILEGE_CHECK_ENFORCE
        result = create_express()
        assert result['connection'] == 'not_saved'
        assert len(env.pg.opened) == 1

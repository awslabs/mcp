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

"""create_cluster under the pin model (CS-*, CE-*)."""

import asyncio
import json
import pytest
from awslabs.postgres_mcp_server import server
from awslabs.postgres_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
)
from conftest import DummyCtx
from pin_fakes import REGION, cached_connections, client_error, secret_arn
from unittest.mock import patch


PG_IAM = ConnectionMethod.PG_WIRE_IAM_PROTOCOL


class TestServerless:
    """CS-*: the serverless job saves no connection and says how to pin."""

    @pytest.fixture
    def created(self, fake_aws):
        """Run the serverless worker against the fakes."""
        props = fake_aws.rds.add_aurora_cluster('NewCluster')
        job_id = 'job-1'
        server.async_job_status[job_id] = {'state': 'pending', 'result': None}
        with (
            patch.object(server, 'internal_create_serverless_cluster', return_value=props),
            patch.object(server, 'setup_aurora_iam_policy_for_current_user') as iam_setup,
        ):
            server.create_cluster_worker(
                job_id=job_id,
                region=REGION,
                cluster_identifier='NewCluster',
                engine_version='17.5',
                database='postgres',
            )
        return fake_aws, props, server.get_job_status(job_id), iam_setup

    def test_nothing_is_cached_and_no_secret_or_role_is_created(self, created):
        """CS-1."""
        aws, _, status, _ = created
        assert status['state'] == 'succeeded'
        assert server.db_connection_map.list_connections() == []
        assert aws.secrets.calls == []
        assert aws.data_api.calls == []

    def test_job_result_names_the_master_secret_and_the_next_steps(self, created):
        """CS-2."""
        _, props, status, _ = created
        assert status['result'] == {
            'cluster_identifier': 'newcluster',
            'db_endpoint': props['Endpoint'],
            'database': 'postgres',
            'master_secret_arn': props['MasterUserSecret']['SecretArn'],
            'connection': 'not_saved',
            'next_steps': (
                'No connection was saved. To query this cluster, the server operator '
                'must add --secret_arn newcluster=<secret ARN> to the MCP server '
                'configuration and restart the server; then call connect_to_database. '
                'Use the secret of a least-privilege database role created for this '
                'purpose (recommended), or master_secret_arn, which logs in as the master '
                'user, a member of rds_superuser.'
            ),
        }

    async def test_query_and_connect_afterwards_are_refused(self, created):
        """CS-3, CS-4."""
        rows = await server.run_query(
            sql='SELECT 1',
            ctx=DummyCtx(),
            connection_method=ConnectionMethod.RDS_API,
            cluster_identifier='newcluster',
            database='postgres',
        )
        assert 'No database connection available' in rows[0]['error']
        result = json.loads(
            await server.connect_to_database(
                region=REGION,
                database_type=DatabaseType.APG,
                connection_method=ConnectionMethod.RDS_API,
                cluster_identifier='newcluster',
                database='postgres',
            )
        )
        assert result['error'].startswith("No secret is configured for 'newcluster'.")

    def test_iam_policy_setup_is_unchanged(self, created):
        """CS-6."""
        _, props, _, iam_setup = created
        iam_setup.assert_called_once_with(
            db_user='postgres',
            cluster_resource_id=props['DbClusterResourceId'],
            cluster_region=REGION,
        )

    def test_build_failure_marks_the_job_failed(self, fake_aws):
        """CS-5."""
        server.async_job_status['job-2'] = {'state': 'pending', 'result': None}
        with patch.object(
            server, 'internal_create_serverless_cluster', side_effect=RuntimeError('boom')
        ):
            server.create_cluster_worker(
                job_id='job-2',
                region=REGION,
                cluster_identifier='x',
                engine_version='17.5',
                database='postgres',
            )
        assert server.get_job_status('job-2') == {'state': 'failed', 'result': 'boom'}


def create_express(aws, cluster_id='Exp1'):
    """Run the express create_cluster path against the fakes."""
    props = aws.rds.add_express_cluster(cluster_id)
    with (
        patch.object(server, 'internal_create_express_cluster'),
        patch.object(server, 'setup_aurora_iam_policy_for_current_user') as iam_setup,
    ):
        result = json.loads(
            server.create_cluster(
                region=REGION, cluster_identifier=cluster_id, with_express_configuration=True
            )
        )
    return props, result, iam_setup


PIN_HINT = (
    'To connect as a non-master role instead, create the role with GRANT rds_iam, '
    'store a secret holding its username (and any password value), have the server '
    'operator add --secret_arn exp1=<secret ARN> to the MCP server configuration, and '
    'restart the server.'
)


class TestExpress:
    """CE-*: the express master connection is saved only after the guardrail."""

    @pytest.mark.parametrize('policy', [server.PRIVILEGE_CHECK_WARN, server.PRIVILEGE_CHECK_OFF])
    def test_saved_after_the_check_with_a_master_warning(self, fake_aws, policy):
        """CE-1."""
        server.privilege_check_policy = policy
        props, result, _ = create_express(fake_aws)
        assert result['status'] == 'Completed'
        assert result['cluster_identifier'] == 'exp1'
        assert result['connection'] == 'saved'
        assert result['connection_info']['db_endpoint'] == props['Endpoint']
        assert result['warning'] == (
            "The saved connection logs in as the cluster's master user, a member of "
            'rds_superuser (superuser privileges). ' + PIN_HINT
        )
        (conn,) = cached_connections()
        assert conn.user == 'postgres' and conn.is_iam_auth
        # Only the probe opened (and closed) a pool; the cached connection is unopened.
        assert len(fake_aws.pg.opened) == 1
        assert fake_aws.pg.opened[0][0] is not conn
        assert conn.pool is None

    def test_enforce_creates_the_cluster_but_saves_nothing(self, fake_aws):
        """CE-2."""
        server.privilege_check_policy = server.PRIVILEGE_CHECK_ENFORCE
        _, result, _ = create_express(fake_aws)
        assert result['status'] == 'Completed'
        assert result['connection'] == 'not_saved'
        assert 'over-privileged' in result['reason']
        assert result['next_steps'] == (
            'The cluster was created, but no connection was saved. ' + PIN_HINT
        )
        assert server.db_connection_map.list_connections() == []

    def test_connectivity_failure_saves_nothing(self, fake_aws):
        """CE-3."""
        fake_aws.pg.fail_connect = ConnectionError('TLS verification failed')
        _, result, _ = create_express(fake_aws)
        assert result['connection'] == 'not_saved'
        assert 'TLS verification failed' in result['reason']
        assert server.db_connection_map.list_connections() == []

    def test_pinned_express_cluster_uses_the_pin_and_has_no_master_warning(self, fake_aws):
        """CE-1 with a pin: no superuser warning."""
        arn = fake_aws.secrets.add(secret_arn('exp-app'), 'exp_app')
        server.configured_secret_arns['exp1'] = arn
        _, result, _ = create_express(fake_aws)
        assert result['connection'] == 'saved'
        assert 'warning' not in result
        (conn,) = cached_connections()
        assert conn.user == 'exp_app'

    async def test_saved_connection_opens_on_the_serving_loop(self, fake_aws):
        """CE-4: run create_cluster on a worker thread, as the MCP SDK does."""
        _, result, _ = await asyncio.to_thread(create_express, fake_aws)
        assert result['connection'] == 'saved'
        rows = await server.run_query(
            sql='SELECT 1',
            ctx=DummyCtx(),
            connection_method=PG_IAM,
            cluster_identifier='EXP1',
            database='postgres',
            db_endpoint=result['connection_info']['db_endpoint'].upper(),
        )
        assert rows == [{'one': 1}]
        (conn,) = cached_connections()
        serving_loop = id(asyncio.get_running_loop())
        probe_loop = fake_aws.pg.opened[0][1]
        assert fake_aws.pg.opened[-1] == (conn, serving_loop)
        assert probe_loop != serving_loop

    def test_cache_key_uses_the_aws_identity(self, fake_aws):
        """CE-5."""
        create_express(fake_aws, 'Exp1')
        keys = json.loads(server.get_database_connection_info())
        assert [(k['cluster_identifier'], k['connection_method']) for k in keys] == [
            ('exp1', 'pgwire_iam')
        ]

    def test_iam_policy_setup_is_unchanged(self, fake_aws):
        """CE-6."""
        props, _, iam_setup = create_express(fake_aws)
        iam_setup.assert_called_once_with(
            db_user='postgres',
            cluster_resource_id=props['DbClusterResourceId'],
            cluster_region=REGION,
        )


def test_failure_while_saving_still_reports_the_created_cluster(fake_aws):
    """M2 / CE-3: a failure after the probe passes still says the cluster exists."""
    real = fake_aws.rds.describe_db_clusters
    calls = {'n': 0}

    def throttled_on_third_call(**kwargs):
        # 1: create_cluster reads the new cluster, 2: probe, 3: the saved connection.
        calls['n'] += 1
        if calls['n'] == 3:
            raise client_error('ThrottlingException', 'DescribeDBClusters')
        return real(**kwargs)

    fake_aws.rds.describe_db_clusters = throttled_on_third_call
    _, result, _ = create_express(fake_aws)
    assert result['status'] == 'Completed'
    assert result['cluster_identifier'] == 'exp1'
    assert result['connection'] == 'not_saved'
    assert 'ThrottlingException' in result['reason']
    assert server.db_connection_map.list_connections() == []


class TestFailureAfterTheClusterExists:
    """Bug 2: a failure after the cluster was created still says it exists."""

    def test_express_setup_failure_reports_the_created_cluster(self, fake_aws):
        """An IAM error after the express cluster exists returns Completed, not a tool error."""
        fake_aws.rds.add_express_cluster('Exp1')
        denied = client_error('AccessDenied', 'GetPolicy')
        with (
            patch.object(server, 'internal_create_express_cluster'),
            patch.object(server, 'setup_aurora_iam_policy_for_current_user', side_effect=denied),
        ):
            result = json.loads(
                server.create_cluster(
                    region=REGION, cluster_identifier='Exp1', with_express_configuration=True
                )
            )
        assert result['status'] == 'Completed'
        assert result['cluster_identifier'] == 'exp1'
        assert result['connection'] == 'not_saved'
        assert 'AccessDenied' in result['reason']
        assert result['next_steps'].startswith(
            "Cluster 'exp1' was created and is running, but setting up IAM database access failed."
        )
        assert server.db_connection_map.list_connections() == []

    def test_serverless_setup_failure_says_the_cluster_is_running(self, fake_aws):
        """The job fails, and its result says the cluster exists and is billing."""
        props = fake_aws.rds.add_aurora_cluster('NewCluster')
        server.async_job_status['job-3'] = {'state': 'pending', 'result': None}
        with (
            patch.object(server, 'internal_create_serverless_cluster', return_value=props),
            patch.object(
                server,
                'setup_aurora_iam_policy_for_current_user',
                side_effect=client_error('AccessDenied', 'GetPolicy'),
            ),
        ):
            server.create_cluster_worker(
                job_id='job-3',
                region=REGION,
                cluster_identifier='NewCluster',
                engine_version='17.5',
                database='postgres',
            )
        status = server.get_job_status('job-3')
        assert status['state'] == 'failed'
        assert status['result'].startswith(
            "Cluster 'newcluster' was created and is still running (delete it if it is not "
            'needed), but a later step failed: '
        )
        assert 'AccessDenied' in status['result']

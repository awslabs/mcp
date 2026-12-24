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

"""Tests for resolving RDS MySQL/MariaDB instances by identifier alone (#4589).

A botocore Stubber backs the RDS client so the real lookup code runs.
"""

import boto3
import pytest
from awslabs.mysql_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
)
from awslabs.mysql_mcp_server.server import internal_connect_to_database
from botocore.stub import Stubber
from unittest.mock import MagicMock, patch


HOST = 'mydb.abc123.us-east-1.rds.amazonaws.com'


@pytest.fixture
def rds():
    """Stubbed RDS client wired into the connection module."""
    client = boto3.client(
        'rds',
        region_name='us-east-1',
        aws_access_key_id='x',  # pragma: allowlist secret
        aws_secret_access_key='x',  # pragma: allowlist secret
    )
    with Stubber(client) as stubber:
        with (
            patch(
                'awslabs.mysql_mcp_server.connection.cp_api_connection.internal_create_rds_client',
                return_value=client,
            ),
            patch('awslabs.mysql_mcp_server.server.db_connection_map') as cmap,
            patch('awslabs.mysql_mcp_server.server.AsyncmyPoolConnection') as pool,
        ):
            cmap.get.return_value = None
            pool.return_value = MagicMock()
            yield stubber, pool


def _no_cluster(stubber, ident):
    stubber.add_client_error(
        'describe_db_clusters',
        service_error_code='DBClusterNotFoundFault',
        service_message='not found',
        expected_params={'DBClusterIdentifier': ident},
    )


def _instance(stubber, ident, address=HOST, port=3306, engine='mysql', status='available'):
    stubber.add_response(
        'describe_db_instances',
        {
            'DBInstances': [
                {
                    'DBInstanceIdentifier': ident,
                    'Engine': engine,
                    'DBInstanceStatus': status,
                    'MasterUsername': 'admin',
                    'MasterUserSecret': {'SecretArn': 'arn:aws:secretsmanager:x:1:secret:s'},
                    'Endpoint': {'Address': address, 'Port': port},
                }
            ]
        },
        {'DBInstanceIdentifier': ident},
    )


def _connect(db_type, ident='mydb', endpoint=''):
    return internal_connect_to_database(
        region='us-east-1',
        database_type=db_type,
        connection_method=ConnectionMethod.MYSQL_WIRE_PROTOCOL,
        cluster_identifier=ident,
        db_endpoint=endpoint,
        port=3306,
        database='app',
    )


@pytest.mark.parametrize('db_type', [DatabaseType.RDS_MYSQL, DatabaseType.RDS_MARIADB])
def test_identifier_only_resolves_standalone_instance(rds, db_type):
    """An instance identifier with no endpoint resolves via describe_db_instances."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    _instance(stubber, 'mydb', port=3307)
    _connect(db_type)
    assert pool.call_args.kwargs['host'] == HOST
    assert pool.call_args.kwargs['port'] == 3307
    stubber.assert_no_pending_responses()


def test_matching_endpoint_with_instance_identifier(rds):
    """A supplied endpoint that belongs to the instance is accepted."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    _instance(stubber, 'mydb')
    _connect(DatabaseType.RDS_MYSQL, endpoint=HOST.upper())
    assert pool.call_args.kwargs['host'] == HOST


def test_foreign_endpoint_with_instance_identifier_rejected(rds):
    """An endpoint that is not the instance's own is refused (fail closed)."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    _instance(stubber, 'mydb')
    with pytest.raises(ValueError, match='does not match'):
        _connect(DatabaseType.RDS_MYSQL, endpoint='evil.example.com')
    pool.assert_not_called()


def test_other_cluster_errors_do_not_fall_back(rds):
    """Access denied on the cluster lookup propagates; no instance lookup."""
    from botocore.exceptions import ClientError

    stubber, pool = rds
    stubber.add_client_error(
        'describe_db_clusters',
        service_error_code='AccessDenied',
        service_message='no',
        expected_params={'DBClusterIdentifier': 'mydb'},
    )
    with pytest.raises(ClientError):
        _connect(DatabaseType.RDS_MYSQL)
    pool.assert_not_called()


def test_aurora_does_not_fall_back(rds):
    """Aurora keeps cluster-only behavior: a missing cluster is an error."""
    from botocore.exceptions import ClientError

    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    with pytest.raises(ClientError):
        _connect(DatabaseType.AURORA_MYSQL)
    pool.assert_not_called()


def test_rdsapi_does_not_fall_back(rds):
    """RDS Data API keeps the old behavior: cluster lookup error propagates."""
    from botocore.exceptions import ClientError

    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    with pytest.raises(ClientError) as exc:
        internal_connect_to_database(
            region='us-east-1',
            database_type=DatabaseType.AURORA_MYSQL,
            connection_method=ConnectionMethod.RDS_API,
            cluster_identifier='mydb',
            db_endpoint='',
            port=3306,
            database='app',
        )
    assert exc.value.response['Error']['Code'] == 'DBClusterNotFoundFault'
    # No describe_db_instances was queued; the Stubber would raise if it were called.
    stubber.assert_no_pending_responses()
    pool.assert_not_called()


def test_neither_cluster_nor_instance_found(rds):
    """Both lookups missing yields a clear error naming both."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    stubber.add_client_error(
        'describe_db_instances',
        service_error_code='DBInstanceNotFound',
        service_message='not found',
        expected_params={'DBInstanceIdentifier': 'mydb'},
    )
    with pytest.raises(ValueError, match=r"No DB cluster and no DB instance found.*'mydb'"):
        _connect(DatabaseType.RDS_MYSQL)
    pool.assert_not_called()


def test_empty_instances_response_uses_identifier_in_message(rds):
    """An empty DBInstances answer is reported with the identifier."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    stubber.add_response(
        'describe_db_instances', {'DBInstances': []}, {'DBInstanceIdentifier': 'mydb'}
    )
    with pytest.raises(ValueError, match="'mydb' not found"):
        _connect(DatabaseType.RDS_MYSQL)
    pool.assert_not_called()


def test_instance_without_address_names_identifier(rds):
    """Missing address error names the identifier, not the empty endpoint."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    _instance(stubber, 'mydb', address='')
    with pytest.raises(ValueError, match="no endpoint address for instance 'mydb'"):
        _connect(DatabaseType.RDS_MYSQL)
    pool.assert_not_called()


def test_endpoint_trailing_dot_and_whitespace_match(rds):
    """Trailing dot and surrounding whitespace do not defeat the match."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    _instance(stubber, 'mydb')
    _connect(DatabaseType.RDS_MYSQL, endpoint=f'  {HOST}.  ')
    assert pool.call_args.kwargs['host'] == HOST


def test_cluster_wins_when_identifier_names_cluster_and_instance(rds):
    """A cluster with the identifier is used; the instance lookup never runs."""
    stubber, pool = rds
    stubber.add_response(
        'describe_db_clusters',
        {
            'DBClusters': [
                {
                    'DBClusterIdentifier': 'mydb',
                    'Endpoint': 'mydb.cluster-abc123.us-east-1.rds.amazonaws.com',
                    'Port': 3306,
                    'MasterUsername': 'admin',
                    'MasterUserSecret': {'SecretArn': 'arn:aws:secretsmanager:x:1:secret:s'},
                }
            ]
        },
        {'DBClusterIdentifier': 'mydb'},
    )
    _connect(DatabaseType.RDS_MYSQL)
    assert pool.call_args.kwargs['host'] == 'mydb.cluster-abc123.us-east-1.rds.amazonaws.com'
    # No describe_db_instances was queued; the Stubber would raise if it were called.
    stubber.assert_no_pending_responses()


@pytest.mark.parametrize('engine', ['postgres', 'aurora-mysql', ''])
def test_instance_with_other_engine_rejected(rds, engine):
    """An instance found by identifier must be MySQL or MariaDB."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    _instance(stubber, 'mydb', engine=engine)
    with pytest.raises(ValueError, match=f"found, but its engine is '{engine}'"):
        _connect(DatabaseType.RDS_MYSQL)
    pool.assert_not_called()


@pytest.mark.parametrize('engine', ['mysql', 'mariadb'])
def test_instance_engine_mysql_or_mariadb_accepted(rds, engine):
    """Both MySQL-family engines are accepted."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    _instance(stubber, 'mydb', engine=engine)
    _connect(DatabaseType.RDS_MYSQL)
    assert pool.call_args.kwargs['host'] == HOST


@pytest.mark.parametrize('status', ['creating', 'deleting', 'stopped', 'failed'])
def test_instance_in_unusable_status_rejected(rds, status):
    """An instance that cannot accept connections fails with its status."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    _instance(stubber, 'mydb', status=status)
    with pytest.raises(ValueError, match=f"found, but its status is '{status}'"):
        _connect(DatabaseType.RDS_MYSQL)
    pool.assert_not_called()


@pytest.mark.parametrize('status', ['backing-up', 'storage-optimization'])
def test_instance_in_available_like_status_accepted(rds, status):
    """Statuses in which the instance stays available are not refused."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    _instance(stubber, 'mydb', status=status)
    _connect(DatabaseType.RDS_MYSQL)
    assert pool.call_args.kwargs['host'] == HOST


def test_endpoint_match_normalizes_aws_side(rds):
    """Normalization applies to the AWS-returned host as well as the caller's."""
    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    _instance(stubber, 'mydb', address=f'{HOST.upper()}.')
    _connect(DatabaseType.RDS_MYSQL, endpoint=HOST)
    pool.assert_called_once()


def test_rds_mysql_with_rdsapi_rejected_before_lookup(rds):
    """RDS MySQL + RDS Data API is refused before any AWS call."""
    stubber, pool = rds
    with pytest.raises(ValueError, match='is not supported'):
        internal_connect_to_database(
            region='us-east-1',
            database_type=DatabaseType.RDS_MYSQL,
            connection_method=ConnectionMethod.RDS_API,
            cluster_identifier='mydb',
            db_endpoint='',
            port=3306,
            database='app',
        )
    pool.assert_not_called()


def test_rdsapi_guard_alone_blocks_fallback_for_rds_mysql(rds):
    """The wire-protocol guard alone keeps RDS_API off the instance fallback.

    RDS MySQL + RDS_API is normally refused earlier by the support check, so
    that check is patched out here to reach the fallback guard directly.
    """
    from botocore.exceptions import ClientError

    stubber, pool = rds
    _no_cluster(stubber, 'mydb')
    with patch(
        'awslabs.mysql_mcp_server.server.is_connection_method_supported', return_value=True
    ):
        with pytest.raises(ClientError) as exc:
            internal_connect_to_database(
                region='us-east-1',
                database_type=DatabaseType.RDS_MYSQL,
                connection_method=ConnectionMethod.RDS_API,
                cluster_identifier='mydb',
                db_endpoint='',
                port=3306,
                database='app',
            )
    assert exc.value.response['Error']['Code'] == 'DBClusterNotFoundFault'
    # No describe_db_instances was queued; the Stubber would raise if it were called.
    stubber.assert_no_pending_responses()
    pool.assert_not_called()

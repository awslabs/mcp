"""Comprehensive test suite for RDS cluster management functions defined in cp_api_connection.py."""

import pytest
from awslabs.postgres_mcp_server.connection.cp_api_connection import (
    ClusterCreatedError,
    find_proxy_for_cluster,
    find_proxy_for_instance,
    internal_create_express_cluster,
    internal_create_rds_client,
    internal_create_serverless_cluster,
    internal_delete_cluster,
    internal_get_cluster_properties,
    internal_get_cluster_valid_endpoints,
    proxy_supports_connection,
    select_proxy_endpoint,
)
from awslabs.postgres_mcp_server.connection.db_connection_map import ConnectionMethod
from botocore.exceptions import ClientError, WaiterError
from typing import Dict, List, Optional
from unittest.mock import ANY, MagicMock, patch


# =============================================================================
# MOCK DATA FACTORIES
# =============================================================================


def create_mock_cluster_response(
    cluster_id: str = 'test-cluster',
    status: str = 'available',
    include_secret: bool = True,
    members: Optional[List[str]] = None,
) -> Dict:
    """Create a mock RDS cluster response."""
    cluster = {
        'DBCluster': {
            'DBClusterIdentifier': cluster_id,
            'DBClusterArn': f'arn:aws:rds:us-east-1:123456789012:cluster:{cluster_id}',
            'Status': status,
            'Endpoint': f'{cluster_id}.cluster-abc123.us-east-1.rds.amazonaws.com',
            'ReaderEndpoint': f'{cluster_id}.cluster-ro-abc123.us-east-1.rds.amazonaws.com',
            'Port': 5432,
            'Engine': 'aurora-postgresql',
            'EngineVersion': '15.3',
            'MasterUsername': 'postgres',
            'DatabaseName': 'postgres',
            'DBClusterMembers': [{'DBInstanceIdentifier': member} for member in (members or [])],
        }
    }

    if include_secret:
        cluster['DBCluster']['MasterUserSecret'] = {
            'SecretArn': f'arn:aws:secretsmanager:us-east-1:123456789012:secret:{cluster_id}-secret-abc123'
        }

    return cluster


def create_mock_instance_response(
    instance_id: str = 'test-instance', cluster_id: str = 'test-cluster', status: str = 'available'
) -> Dict:
    """Create a mock RDS instance response."""
    return {
        'DBInstance': {
            'DBInstanceIdentifier': instance_id,
            'DBInstanceArn': f'arn:aws:rds:us-east-1:123456789012:db:{instance_id}',
            'DBClusterIdentifier': cluster_id,
            'DBInstanceStatus': status,
            'Engine': 'aurora-postgresql',
            'DBInstanceClass': 'db.serverless',
        }
    }


def create_mock_tags(include_mcp: bool = True) -> Dict:
    """Create a mock tags response."""
    tags = [{'Key': 'Environment', 'Value': 'test'}]
    if include_mcp:
        tags.append({'Key': 'CreatedBy', 'Value': 'MCP'})
    return {'TagList': tags}


def create_client_error(error_code: str, message: str = 'Test error') -> ClientError:
    """Create a mock ClientError."""
    return ClientError(
        error_response={'Error': {'Code': error_code, 'Message': message}},
        operation_name='TestOperation',
    )


# =============================================================================
# FIXTURES
# =============================================================================


@pytest.fixture
def mock_rds_client():
    """Create a mock RDS client with proper waiter handling."""
    client = MagicMock()

    # Setup default successful responses
    client.create_db_cluster.return_value = create_mock_cluster_response(status='creating')
    client.create_db_instance.return_value = create_mock_instance_response(status='creating')
    client.describe_db_clusters.return_value = {
        'DBClusters': [create_mock_cluster_response()['DBCluster']]
    }
    client.describe_db_instances.return_value = {
        'DBInstances': [create_mock_instance_response()['DBInstance']]
    }
    client.list_tags_for_resource.return_value = create_mock_tags()
    client.delete_db_cluster.return_value = {}
    client.delete_db_instance.return_value = {}

    # Setup waiters - create new mock for each waiter type
    def get_waiter_side_effect(waiter_name):
        mock_waiter = MagicMock()
        mock_waiter.wait.return_value = None
        mock_waiter.name = waiter_name
        return mock_waiter

    client.get_waiter.side_effect = get_waiter_side_effect

    return client


@pytest.fixture
def mock_boto3_client(mock_rds_client):
    """Mock boto3.client to return our mock RDS client."""
    # NOTE: Change 'awslabs.postgres_mcp_server.connection.cp_api_connection' to actual module name
    with patch(
        'awslabs.postgres_mcp_server.connection.cp_api_connection.boto3.client',
        return_value=mock_rds_client,
    ) as mock:
        yield mock


@pytest.fixture
def mock_time_sleep():
    """Mock time.sleep to speed up tests."""
    # NOTE: Change 'awslabs.postgres_mcp_server.connection.cp_api_connection' to actual module name
    with patch('awslabs.postgres_mcp_server.connection.cp_api_connection.time.sleep') as mock:
        yield mock


@pytest.fixture
def mock_logger():
    """Mock loguru logger."""
    # NOTE: Change 'awslabs.postgres_mcp_server.connection.cp_api_connection' to actual module name
    with patch('awslabs.postgres_mcp_server.connection.cp_api_connection.logger') as mock:
        yield mock


@pytest.fixture
def mock_print():
    """Mock print to avoid cluttering test output."""
    with patch('builtins.print') as mock:
        yield mock


# =============================================================================
# TESTS FOR: internal_create_rds_client
# =============================================================================


class TestInternalCreateRdsClient:
    """Tests for internal_create_rds_client function."""

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.boto3.client')
    def test_create_rds_client_standard(self, mock_boto3_client):
        """Test creating standard RDS client."""
        internal_create_rds_client(region='us-west-2')

        mock_boto3_client.assert_called_once_with('rds', region_name='us-west-2', config=ANY)


# =============================================================================
# TESTS FOR: internal_get_cluster_properties
# =============================================================================


class TestInternalGetClusterProperties:
    """Tests for internal_get_cluster_properties function."""

    def test_get_cluster_properties_empty_cluster_id_raises_error(self):
        """Test that empty cluster_identifier raises ValueError."""
        with pytest.raises(ValueError, match='cluster_identifier and region are required'):
            internal_get_cluster_properties('', 'us-east-1')

    def test_get_cluster_properties_empty_region_raises_error(self):
        """Test that empty region raises ValueError."""
        with pytest.raises(ValueError, match='cluster_identifier and region are required'):
            internal_get_cluster_properties('test-cluster', '')

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_get_cluster_properties_empty_response(self, mock_create_client):
        """Test handling of empty DBClusters list."""
        mock_rds_client = MagicMock()
        mock_create_client.return_value = mock_rds_client
        mock_rds_client.describe_db_clusters.return_value = {'DBClusters': []}

        with pytest.raises(ValueError, match="Cluster 'test-cluster' not found"):
            internal_get_cluster_properties('test-cluster', 'us-east-1')

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_get_cluster_properties_success(self, mock_create_client):
        """Test successfully retrieving cluster properties."""
        # Setup mock
        mock_rds_client = MagicMock()
        mock_create_client.return_value = mock_rds_client
        mock_rds_client.describe_db_clusters.return_value = {
            'DBClusters': [
                {
                    'DBClusterIdentifier': 'test-cluster',
                    'Status': 'available',
                    'Engine': 'aurora-postgresql',
                }
            ]
        }

        # Execute
        result = internal_get_cluster_properties('test-cluster', 'us-west-2')

        # Verify
        assert result['DBClusterIdentifier'] == 'test-cluster'
        assert result['Status'] == 'available'
        mock_create_client.assert_called_once_with('us-west-2')
        mock_rds_client.describe_db_clusters.assert_called_once_with(
            DBClusterIdentifier='test-cluster'
        )

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_get_cluster_properties_with_express(self, mock_create_client):
        """Test retrieving cluster properties with express configuration."""
        mock_rds_client = MagicMock()
        mock_create_client.return_value = mock_rds_client
        mock_rds_client.describe_db_clusters.return_value = {
            'DBClusters': [{'DBClusterIdentifier': 'test-cluster'}]
        }

        internal_get_cluster_properties('test-cluster', 'us-west-2')

        mock_create_client.assert_called_once_with('us-west-2')

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_get_cluster_properties_client_error(self, mock_create_client):
        """Test handling of AWS ClientError."""
        mock_rds_client = MagicMock()
        mock_create_client.return_value = mock_rds_client
        mock_rds_client.describe_db_clusters.side_effect = ClientError(
            {'Error': {'Code': 'AccessDenied', 'Message': 'Access denied'}}, 'DescribeDBClusters'
        )

        with pytest.raises(ClientError):
            internal_get_cluster_properties('test-cluster', 'us-west-2')


# =============================================================================
# TESTS FOR: internal_create_express_cluster
# =============================================================================


class TestInternalCreateExpressCluster:
    """Tests for internal_create_express_cluster function."""

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.time')
    def test_create_express_cluster_success(self, mock_time, mock_create_client):
        """Test successful express cluster creation."""
        # Setup mocks
        mock_rds_client = MagicMock()
        mock_create_client.return_value = mock_rds_client
        mock_time.time.side_effect = [100.0, 200.0]  # Start and end times

        mock_rds_client.describe_db_clusters.return_value = {
            'DBClusters': [
                {
                    'DBClusterIdentifier': 'express-cluster',
                    'Status': 'creating',
                    'Engine': 'aurora-postgresql',
                }
            ]
        }

        mock_waiter = MagicMock()
        mock_rds_client.get_waiter.return_value = mock_waiter

        # Execute
        result = internal_create_express_cluster('express-cluster', 'us-east-2')

        # Verify
        assert result['DBClusterIdentifier'] == 'express-cluster'
        mock_create_client.assert_called_once_with('us-east-2')

        # Verify create_db_cluster was called with correct parameters
        mock_rds_client.create_db_cluster.assert_called_once()
        call_kwargs = mock_rds_client.create_db_cluster.call_args[1]
        assert call_kwargs['DBClusterIdentifier'] == 'express-cluster'
        assert call_kwargs['Engine'] == 'aurora-postgresql'
        assert call_kwargs['WithExpressConfiguration'] is True
        assert any(
            tag['Key'] == 'CreatedBy' and tag['Value'] == 'MCP' for tag in call_kwargs['Tags']
        )

        # Verify waiter was used
        mock_rds_client.get_waiter.assert_called_once_with('db_cluster_available')
        mock_waiter.wait.assert_called_once()

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_create_express_cluster_create_fails(self, mock_create_client):
        """Test handling of cluster creation failure."""
        mock_rds_client = MagicMock()
        mock_create_client.return_value = mock_rds_client
        mock_rds_client.create_db_cluster.side_effect = ClientError(
            {
                'Error': {
                    'Code': 'DBClusterAlreadyExistsFault',
                    'Message': 'Cluster already exists',
                }
            },
            'CreateDBCluster',
        )

        with pytest.raises(ClientError) as exc_info:
            internal_create_express_cluster('express-cluster', 'us-east-2')

        assert exc_info.value.response['Error']['Code'] == 'DBClusterAlreadyExistsFault'

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_create_express_cluster_waiter_timeout(self, mock_create_client):
        """Test handling of waiter timeout."""
        mock_rds_client = MagicMock()
        mock_create_client.return_value = mock_rds_client
        mock_rds_client.describe_db_clusters.return_value = {
            'DBClusters': [{'DBClusterIdentifier': 'express-cluster'}]
        }

        mock_waiter = MagicMock()
        mock_waiter.wait.side_effect = WaiterError(
            name='db_cluster_available', reason='Max attempts exceeded', last_response={}
        )
        mock_rds_client.get_waiter.return_value = mock_waiter

        # The create call succeeded, so the error says the cluster exists.
        with pytest.raises(ClusterCreatedError) as exc_info:
            internal_create_express_cluster('express-cluster', 'us-east-2')
        assert isinstance(exc_info.value.cause, WaiterError)
        assert exc_info.value.cluster_identifier == 'express-cluster'

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_create_express_cluster_unexpected_error(self, mock_create_client):
        """Test handling of unexpected errors."""
        mock_rds_client = MagicMock()
        mock_create_client.return_value = mock_rds_client
        mock_rds_client.create_db_cluster.side_effect = Exception('Unexpected error')

        with pytest.raises(Exception) as exc_info:
            internal_create_express_cluster('express-cluster', 'us-east-2')

        assert 'Unexpected error' in str(exc_info.value)


# =============================================================================
# TESTS FOR: internal_create_serverless_cluster
# =============================================================================


class TestInternalCreateServerlessCluster:
    """Tests for internal_create_serverless_cluster function."""

    def test_missing_region_raises_error(self):
        """Test that missing region raises ValueError."""
        with pytest.raises(ValueError, match='region is required'):
            internal_create_serverless_cluster(
                region='',
                cluster_identifier='test-cluster',
                engine_version='17.5',
                database_name='testdb',
            )

    def test_missing_cluster_identifier_raises_error(self):
        """Test that missing cluster_identifier raises ValueError."""
        with pytest.raises(ValueError, match='cluster_identifier is required'):
            internal_create_serverless_cluster(
                region='us-east-1',
                cluster_identifier='',
                engine_version='17.5',
                database_name='testdb',
            )

    def test_missing_engine_version_raises_error(self):
        """Test that missing engine_version raises ValueError."""
        with pytest.raises(ValueError, match='engine_version is required'):
            internal_create_serverless_cluster(
                region='us-east-1',
                cluster_identifier='test-cluster',
                engine_version='',
                database_name='testdb',
            )

    def test_missing_database_name_raises_error(self):
        """Test that missing database_name raises ValueError."""
        with pytest.raises(ValueError, match='database_name is required'):
            internal_create_serverless_cluster(
                region='us-east-1',
                cluster_identifier='test-cluster',
                engine_version='17.5',
                database_name='',
            )

    def test_successful_cluster_creation(
        self, mock_boto3_client, mock_rds_client, mock_logger, mock_print
    ):
        """Test successful cluster and instance creation."""
        # Execute
        result = internal_create_serverless_cluster(
            region='us-east-1',
            cluster_identifier='test-cluster',
            engine_version='15.3',
            database_name='testdb',
            master_username='admin',
            min_capacity=0.5,
            max_capacity=1.0,
            enable_cloudwatch_logs=True,
        )

        # Verify the function returns a dictionary (cluster object)
        assert isinstance(result, dict)
        assert result['DBClusterIdentifier'] == 'test-cluster'
        assert result['DBClusterArn'] == 'arn:aws:rds:us-east-1:123456789012:cluster:test-cluster'

        # Verify MasterUserSecret is present in the response
        assert 'MasterUserSecret' in result
        assert 'SecretArn' in result['MasterUserSecret']

        # Verify boto3.client was called correctly
        mock_boto3_client.assert_called_once_with('rds', region_name='us-east-1', config=ANY)

        # Verify create_db_cluster was called with correct params
        mock_rds_client.create_db_cluster.assert_called_once()
        cluster_call_kwargs = mock_rds_client.create_db_cluster.call_args[1]

        assert cluster_call_kwargs['DBClusterIdentifier'] == 'test-cluster'
        assert cluster_call_kwargs['Engine'] == 'aurora-postgresql'
        assert cluster_call_kwargs['EngineVersion'] == '15.3'
        assert cluster_call_kwargs['MasterUsername'] == 'admin'
        assert cluster_call_kwargs['DatabaseName'] == 'testdb'
        assert cluster_call_kwargs['ManageMasterUserPassword'] is True
        assert cluster_call_kwargs['EnableCloudwatchLogsExports'] == ['postgresql']
        assert cluster_call_kwargs['ServerlessV2ScalingConfiguration'] == {
            'MinCapacity': 0.5,
            'MaxCapacity': 1.0,
        }
        assert any(
            tag['Key'] == 'CreatedBy' and tag['Value'] == 'MCP'
            for tag in cluster_call_kwargs['Tags']
        )

        # Verify waiter was called for cluster
        assert any(
            call_args[0][0] == 'db_cluster_available'
            for call_args in mock_rds_client.get_waiter.call_args_list
        )

        # Verify create_db_instance was called
        mock_rds_client.create_db_instance.assert_called_once()
        instance_call_kwargs = mock_rds_client.create_db_instance.call_args[1]

        assert instance_call_kwargs['DBInstanceIdentifier'] == 'test-cluster-instance-1'
        assert instance_call_kwargs['DBInstanceClass'] == 'db.serverless'
        assert instance_call_kwargs['Engine'] == 'aurora-postgresql'
        assert instance_call_kwargs['DBClusterIdentifier'] == 'test-cluster'

        # Verify waiter was called for instance
        assert any(
            call_args[0][0] == 'db_instance_available'
            for call_args in mock_rds_client.get_waiter.call_args_list
        )

        # Verify describe_db_clusters was called to get final details
        mock_rds_client.describe_db_clusters.assert_called_with(DBClusterIdentifier='test-cluster')

        # Verify logging
        assert mock_logger.info.call_count > 0

    def test_cloudwatch_logs_disabled(self, mock_boto3_client, mock_rds_client, mock_print):
        """Test cluster creation with CloudWatch logs disabled."""
        internal_create_serverless_cluster(
            region='us-east-1',
            cluster_identifier='test-cluster',
            engine_version='15.3',
            database_name='testdb',
            master_username='testuser',
            min_capacity=0.5,
            max_capacity=1.0,
            enable_cloudwatch_logs=False,
        )

        cluster_call_kwargs = mock_rds_client.create_db_cluster.call_args[1]
        assert cluster_call_kwargs['EnableCloudwatchLogsExports'] == []

    def test_iam_auth_disabled_by_default(self, mock_boto3_client, mock_rds_client, mock_print):
        """By default IAM DB auth is NOT enabled on the created cluster."""
        internal_create_serverless_cluster(
            region='us-east-1',
            cluster_identifier='test-cluster',
            engine_version='15.3',
            database_name='testdb',
        )
        cluster_call_kwargs = mock_rds_client.create_db_cluster.call_args[1]
        # Absent (not False) -- we only add the key when explicitly enabling it.
        assert 'EnableIAMDatabaseAuthentication' not in cluster_call_kwargs

    def test_iam_auth_enabled_when_requested(self, mock_boto3_client, mock_rds_client, mock_print):
        """enable_iam_auth=True sets EnableIAMDatabaseAuthentication on the cluster."""
        internal_create_serverless_cluster(
            region='us-east-1',
            cluster_identifier='test-cluster',
            engine_version='15.3',
            database_name='testdb',
            enable_iam_auth=True,
        )
        cluster_call_kwargs = mock_rds_client.create_db_cluster.call_args[1]
        assert cluster_call_kwargs['EnableIAMDatabaseAuthentication'] is True

    def test_cluster_creation_fails(self, mock_boto3_client, mock_rds_client, mock_print):
        """Test handling of cluster creation failure."""
        # Setup mock to raise error
        mock_rds_client.create_db_cluster.side_effect = create_client_error(
            'InvalidParameterValue', 'Invalid engine version'
        )

        # Execute and verify exception
        with pytest.raises(ClientError) as exc_info:
            internal_create_serverless_cluster(
                region='us-east-1',
                cluster_identifier='test-cluster',
                engine_version='invalid',
                database_name='testdb',
                master_username='admin',
                min_capacity=0.5,
                max_capacity=1.0,
            )

        assert exc_info.value.response['Error']['Code'] == 'InvalidParameterValue'

        # Verify instance creation was not attempted
        mock_rds_client.create_db_instance.assert_not_called()

    def test_cluster_waiter_timeout(self, mock_boto3_client, mock_rds_client, mock_print):
        """Test handling of cluster waiter timeout."""

        # Setup waiter to raise timeout error
        def get_waiter_side_effect(waiter_name):
            mock_waiter = MagicMock()
            if waiter_name == 'db_cluster_available':
                mock_waiter.wait.side_effect = WaiterError(
                    name='db_cluster_available', reason='Max attempts exceeded', last_response={}
                )
            else:
                mock_waiter.wait.return_value = None
            return mock_waiter

        mock_rds_client.get_waiter.side_effect = get_waiter_side_effect
        with pytest.raises(ClusterCreatedError) as exc_info:
            internal_create_serverless_cluster(
                region='us-east-1',
                cluster_identifier='test-cluster',
                engine_version='15.3',
                database_name='testdb',
                master_username='admin',
                min_capacity=0.5,
                max_capacity=1.0,
            )
        assert isinstance(exc_info.value.cause, WaiterError)

        # Verify instance creation was not attempted
        mock_rds_client.create_db_instance.assert_not_called()

    def test_instance_creation_fails(self, mock_boto3_client, mock_rds_client, mock_print):
        """Test handling of instance creation failure after successful cluster creation."""
        # Setup instance creation to fail
        mock_rds_client.create_db_instance.side_effect = create_client_error(
            'InvalidParameterCombination', 'Invalid instance configuration'
        )

        with pytest.raises(ClusterCreatedError) as exc_info:
            internal_create_serverless_cluster(
                region='us-east-1',
                cluster_identifier='test-cluster',
                engine_version='15.3',
                database_name='testdb',
                master_username='admin',
                min_capacity=0.5,
                max_capacity=1.0,
            )
        cause = exc_info.value.cause
        assert isinstance(cause, ClientError)
        assert cause.response['Error']['Code'] == 'InvalidParameterCombination'

        # Verify cluster was created but instance failed
        mock_rds_client.create_db_cluster.assert_called_once()
        mock_rds_client.create_db_instance.assert_called_once()

    def test_instance_waiter_timeout(self, mock_boto3_client, mock_rds_client, mock_print):
        """Test handling of instance waiter timeout."""

        # Setup waiters - cluster succeeds, instance times out
        def get_waiter_side_effect(waiter_name):
            mock_waiter = MagicMock()
            if waiter_name == 'db_cluster_available':
                mock_waiter.wait.return_value = None
            elif waiter_name == 'db_instance_available':
                mock_waiter.wait.side_effect = WaiterError(
                    name='db_instance_available', reason='Max attempts exceeded', last_response={}
                )
            return mock_waiter

        mock_rds_client.get_waiter.side_effect = get_waiter_side_effect
        with pytest.raises(ClusterCreatedError) as exc_info:
            internal_create_serverless_cluster(
                region='us-east-1',
                cluster_identifier='test-cluster',
                engine_version='15.3',
                database_name='testdb',
                master_username='admin',
                min_capacity=0.5,
                max_capacity=1.0,
            )
        assert isinstance(exc_info.value.cause, WaiterError)

        # Verify both cluster and instance were created
        mock_rds_client.create_db_cluster.assert_called_once()
        mock_rds_client.create_db_instance.assert_called_once()

    def test_no_secret_arn_in_response(self, mock_boto3_client, mock_rds_client, mock_print):
        """Test handling when MasterUserSecret is not in response."""
        # Setup response without secret
        mock_rds_client.describe_db_clusters.return_value = {
            'DBClusters': [create_mock_cluster_response(include_secret=False)['DBCluster']]
        }

        result = internal_create_serverless_cluster(
            region='us-east-1',
            cluster_identifier='test-cluster',
            engine_version='15.3',
            database_name='testdb',
            master_username='admin',
            min_capacity=0.5,
            max_capacity=1.0,
        )

        # Verify the function returns a dictionary (cluster object)
        assert isinstance(result, dict)
        assert result['DBClusterArn'] == 'arn:aws:rds:us-east-1:123456789012:cluster:test-cluster'
        # Verify MasterUserSecret is not in the response
        assert 'MasterUserSecret' not in result

    def test_unexpected_exception(self, mock_boto3_client, mock_rds_client, mock_print):
        """Test handling of unexpected exceptions."""
        mock_rds_client.create_db_cluster.side_effect = Exception('Unexpected error')

        with pytest.raises(Exception) as exc_info:
            internal_create_serverless_cluster(
                region='us-east-1',
                cluster_identifier='test-cluster',
                engine_version='15.3',
                database_name='testdb',
                master_username='admin',
                min_capacity=0.5,
                max_capacity=1.0,
            )

        assert 'Unexpected error' in str(exc_info.value)


# =============================================================================
# TESTS FOR: setup_aurora_iam_policy_for_current_user
# =============================================================================


class TestSetupAuroraIamPolicy:
    """Tests for setup_aurora_iam_policy_for_current_user function."""

    @pytest.fixture
    def mock_sts_client(self):
        """Mock STS client."""
        from botocore.exceptions import ClientError

        with patch('boto3.client') as mock_client:
            mock_sts = MagicMock()
            mock_iam = MagicMock()

            # Mock IAM exceptions
            class MockIAMExceptions:
                NoSuchEntityException = type('NoSuchEntityException', (ClientError,), {})
                EntityAlreadyExistsException = type(
                    'EntityAlreadyExistsException', (ClientError,), {}
                )

            mock_iam.exceptions = MockIAMExceptions()

            def client_factory(service_name, **kwargs):
                if service_name == 'sts':
                    return mock_sts
                elif service_name == 'iam':
                    return mock_iam
                return MagicMock()

            mock_client.side_effect = client_factory
            yield mock_sts, mock_iam

    def test_iam_user_identity(self, mock_sts_client):
        """Test policy setup for IAM user identity."""
        from awslabs.postgres_mcp_server.connection.cp_api_connection import (
            setup_aurora_iam_policy_for_current_user,
        )

        mock_sts, mock_iam = mock_sts_client

        # Mock IAM user identity
        mock_sts.get_caller_identity.return_value = {
            'Account': '123456789012',
            'Arn': 'arn:aws:iam::123456789012:user/testuser',
            'UserId': 'AIDAI123456789EXAMPLE',
        }

        # Mock policy doesn't exist
        mock_iam.get_policy.side_effect = mock_iam.exceptions.NoSuchEntityException(
            {'Error': {'Code': 'NoSuchEntity'}}, 'GetPolicy'
        )

        # Mock policy creation
        mock_iam.create_policy.return_value = {
            'Policy': {'Arn': 'arn:aws:iam::123456789012:policy/AuroraIAMAuth-dbuser'}
        }

        # Mock policy attachment
        mock_iam.attach_user_policy.return_value = {}

        setup_aurora_iam_policy_for_current_user(
            db_user='dbuser', cluster_resource_id='cluster-ABC123', cluster_region='us-east-1'
        )

        # Verify policy was created
        assert mock_iam.create_policy.called
        create_call = mock_iam.create_policy.call_args
        assert create_call[1]['PolicyName'] == 'AuroraIAMAuth-dbuser'

        # Verify policy was attached to user
        mock_iam.attach_user_policy.assert_called_once()
        attach_call = mock_iam.attach_user_policy.call_args
        assert attach_call[1]['UserName'] == 'testuser'

    def test_assumed_role_identity(self, mock_sts_client):
        """Test policy setup for assumed role identity."""
        from awslabs.postgres_mcp_server.connection.cp_api_connection import (
            setup_aurora_iam_policy_for_current_user,
        )

        mock_sts, mock_iam = mock_sts_client

        # Mock assumed role identity
        mock_sts.get_caller_identity.return_value = {
            'Account': '123456789012',
            'Arn': 'arn:aws:sts::123456789012:assumed-role/MyRole/session-name',
            'UserId': 'AROAI123456789EXAMPLE:session-name',
        }

        # Mock policy doesn't exist
        mock_iam.get_policy.side_effect = mock_iam.exceptions.NoSuchEntityException(
            {'Error': {'Code': 'NoSuchEntity'}}, 'GetPolicy'
        )

        # Mock policy creation
        mock_iam.create_policy.return_value = {
            'Policy': {'Arn': 'arn:aws:iam::123456789012:policy/AuroraIAMAuth-dbuser'}
        }

        # Mock policy attachment
        mock_iam.attach_role_policy.return_value = {}

        setup_aurora_iam_policy_for_current_user(
            db_user='dbuser', cluster_resource_id='cluster-ABC123', cluster_region='us-east-1'
        )

        # Verify policy was attached to base role (not session)
        mock_iam.attach_role_policy.assert_called_once()
        attach_call = mock_iam.attach_role_policy.call_args
        assert attach_call[1]['RoleName'] == 'MyRole'

    def test_federated_user_raises_error(self, mock_sts_client):
        """Test that federated user identity raises ValueError."""
        from awslabs.postgres_mcp_server.connection.cp_api_connection import (
            setup_aurora_iam_policy_for_current_user,
        )

        mock_sts, mock_iam = mock_sts_client

        # Mock federated user identity
        mock_sts.get_caller_identity.return_value = {
            'Account': '123456789012',
            'Arn': 'arn:aws:sts::123456789012:federated-user/feduser',
            'UserId': 'FEDUSER123',
        }

        with pytest.raises(ValueError, match='Cannot attach policies to federated users'):
            setup_aurora_iam_policy_for_current_user(
                db_user='dbuser', cluster_resource_id='cluster-ABC123', cluster_region='us-east-1'
            )

    def test_root_user_raises_error(self, mock_sts_client):
        """Test that root user identity raises ValueError."""
        from awslabs.postgres_mcp_server.connection.cp_api_connection import (
            setup_aurora_iam_policy_for_current_user,
        )

        mock_sts, mock_iam = mock_sts_client

        # Mock root user identity
        mock_sts.get_caller_identity.return_value = {
            'Account': '123456789012',
            'Arn': 'arn:aws:iam::123456789012:root',
            'UserId': '123456789012',
        }

        with pytest.raises(ValueError, match='Cannot .* attach policies to root user'):
            setup_aurora_iam_policy_for_current_user(
                db_user='dbuser', cluster_resource_id='cluster-ABC123', cluster_region='us-east-1'
            )

    def test_invalid_db_user_raises_error(self, mock_sts_client):
        """Test that invalid db_user raises ValueError."""
        from awslabs.postgres_mcp_server.connection.cp_api_connection import (
            setup_aurora_iam_policy_for_current_user,
        )

        with pytest.raises(ValueError, match='db_user must be a non-empty string'):
            setup_aurora_iam_policy_for_current_user(
                db_user='', cluster_resource_id='cluster-ABC123', cluster_region='us-east-1'
            )

    def test_invalid_cluster_resource_id_raises_error(self, mock_sts_client):
        """Test that invalid cluster_resource_id raises ValueError."""
        from awslabs.postgres_mcp_server.connection.cp_api_connection import (
            setup_aurora_iam_policy_for_current_user,
        )

        with pytest.raises(ValueError, match='cluster_resource_id must be a non-empty string'):
            setup_aurora_iam_policy_for_current_user(
                db_user='dbuser', cluster_resource_id='', cluster_region='us-east-1'
            )

    def test_invalid_cluster_region_raises_error(self, mock_sts_client):
        """Test that invalid cluster_region raises ValueError."""
        from awslabs.postgres_mcp_server.connection.cp_api_connection import (
            setup_aurora_iam_policy_for_current_user,
        )

        with pytest.raises(ValueError, match='cluster_region must be a non-empty string'):
            setup_aurora_iam_policy_for_current_user(
                db_user='dbuser', cluster_resource_id='cluster-ABC123', cluster_region=''
            )

    def test_policy_update_adds_new_resource(self, mock_sts_client):
        """Test that existing policy is updated with new resource."""
        from awslabs.postgres_mcp_server.connection.cp_api_connection import (
            setup_aurora_iam_policy_for_current_user,
        )

        mock_sts, mock_iam = mock_sts_client

        # Mock IAM user identity
        mock_sts.get_caller_identity.return_value = {
            'Account': '123456789012',
            'Arn': 'arn:aws:iam::123456789012:user/testuser',
            'UserId': 'AIDAI123456789EXAMPLE',
        }

        # Mock existing policy
        mock_iam.get_policy.return_value = {
            'Policy': {
                'Arn': 'arn:aws:iam::123456789012:policy/AuroraIAMAuth-dbuser',
                'DefaultVersionId': 'v1',
            }
        }

        # Mock existing policy document with one resource
        mock_iam.get_policy_version.return_value = {
            'PolicyVersion': {
                'Document': {
                    'Version': '2012-10-17',
                    'Statement': [
                        {
                            'Effect': 'Allow',
                            'Action': 'rds-db:connect',
                            'Resource': [
                                'arn:aws:rds-db:us-east-1:123456789012:dbuser:cluster-OLD123/dbuser'
                            ],
                        }
                    ],
                }
            }
        }

        # Mock policy versions (less than 5)
        mock_iam.list_policy_versions.return_value = {
            'Versions': [{'VersionId': 'v1', 'IsDefaultVersion': True, 'CreateDate': '2024-01-01'}]
        }

        # Mock policy version creation
        mock_iam.create_policy_version.return_value = {'PolicyVersion': {'VersionId': 'v2'}}

        setup_aurora_iam_policy_for_current_user(
            db_user='dbuser', cluster_resource_id='cluster-NEW456', cluster_region='us-east-1'
        )

        # Verify new policy version was created
        assert mock_iam.create_policy_version.called
        create_call = mock_iam.create_policy_version.call_args

        # Parse the policy document
        import json

        policy_doc = json.loads(create_call[1]['PolicyDocument'])
        resources = policy_doc['Statement'][0]['Resource']

        # Verify both old and new resources are present
        assert len(resources) == 2
        assert 'cluster-OLD123' in str(resources)
        assert 'cluster-NEW456' in str(resources)

    def test_policy_already_includes_resource(self, mock_sts_client):
        """Test that no update occurs if resource already exists in policy."""
        from awslabs.postgres_mcp_server.connection.cp_api_connection import (
            setup_aurora_iam_policy_for_current_user,
        )

        mock_sts, mock_iam = mock_sts_client

        # Mock IAM user identity
        mock_sts.get_caller_identity.return_value = {
            'Account': '123456789012',
            'Arn': 'arn:aws:iam::123456789012:user/testuser',
            'UserId': 'AIDAI123456789EXAMPLE',
        }

        # Mock existing policy
        mock_iam.get_policy.return_value = {
            'Policy': {
                'Arn': 'arn:aws:iam::123456789012:policy/AuroraIAMAuth-dbuser',
                'DefaultVersionId': 'v1',
            }
        }

        # Mock policy document that already includes the resource
        mock_iam.get_policy_version.return_value = {
            'PolicyVersion': {
                'Document': {
                    'Version': '2012-10-17',
                    'Statement': [
                        {
                            'Effect': 'Allow',
                            'Action': 'rds-db:connect',
                            'Resource': [
                                'arn:aws:rds-db:us-east-1:123456789012:dbuser:cluster-ABC123/dbuser'
                            ],
                        }
                    ],
                }
            }
        }

        setup_aurora_iam_policy_for_current_user(
            db_user='dbuser', cluster_resource_id='cluster-ABC123', cluster_region='us-east-1'
        )

        # Verify no new policy version was created
        mock_iam.create_policy_version.assert_not_called()

    def test_policy_version_limit_deletes_oldest(self, mock_sts_client):
        """Test that oldest version is deleted when limit is reached."""
        from awslabs.postgres_mcp_server.connection.cp_api_connection import (
            setup_aurora_iam_policy_for_current_user,
        )

        mock_sts, mock_iam = mock_sts_client

        # Mock IAM user identity
        mock_sts.get_caller_identity.return_value = {
            'Account': '123456789012',
            'Arn': 'arn:aws:iam::123456789012:user/testuser',
            'UserId': 'AIDAI123456789EXAMPLE',
        }

        # Mock existing policy
        mock_iam.get_policy.return_value = {
            'Policy': {
                'Arn': 'arn:aws:iam::123456789012:policy/AuroraIAMAuth-dbuser',
                'DefaultVersionId': 'v5',
            }
        }

        # Mock existing policy document
        mock_iam.get_policy_version.return_value = {
            'PolicyVersion': {
                'Document': {
                    'Version': '2012-10-17',
                    'Statement': [
                        {
                            'Effect': 'Allow',
                            'Action': 'rds-db:connect',
                            'Resource': [
                                'arn:aws:rds-db:us-east-1:123456789012:dbuser:cluster-OLD/dbuser'
                            ],
                        }
                    ],
                }
            }
        }

        # Mock 5 policy versions (at limit)
        from datetime import datetime

        mock_iam.list_policy_versions.return_value = {
            'Versions': [
                {'VersionId': 'v1', 'IsDefaultVersion': False, 'CreateDate': datetime(2024, 1, 1)},
                {'VersionId': 'v2', 'IsDefaultVersion': False, 'CreateDate': datetime(2024, 1, 2)},
                {'VersionId': 'v3', 'IsDefaultVersion': False, 'CreateDate': datetime(2024, 1, 3)},
                {'VersionId': 'v4', 'IsDefaultVersion': False, 'CreateDate': datetime(2024, 1, 4)},
                {'VersionId': 'v5', 'IsDefaultVersion': True, 'CreateDate': datetime(2024, 1, 5)},
            ]
        }

        # Mock policy version creation
        mock_iam.create_policy_version.return_value = {'PolicyVersion': {'VersionId': 'v6'}}

        setup_aurora_iam_policy_for_current_user(
            db_user='dbuser', cluster_resource_id='cluster-NEW', cluster_region='us-east-1'
        )

        # Verify oldest version was deleted
        mock_iam.delete_policy_version.assert_called_once()
        delete_call = mock_iam.delete_policy_version.call_args
        assert delete_call[1]['VersionId'] == 'v1'  # Oldest non-default version


# =============================================================================
# TESTS FOR: internal_delete_cluster
# =============================================================================


class TestInternalDeleteCluster:
    """Tests for internal_delete_cluster function."""

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.time')
    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.boto3')
    def test_delete_cluster_success(self, mock_boto3, mock_time):
        """Test successful cluster deletion with one instance."""
        mock_rds = MagicMock()
        mock_boto3.client.return_value = mock_rds

        mock_rds.describe_db_clusters.side_effect = [
            # First call: cluster exists
            {
                'DBClusters': [
                    {
                        'DBClusterIdentifier': 'test-cluster',
                        'Status': 'available',
                        'DBClusterArn': 'arn:aws:rds:us-east-1:123456789012:cluster:test-cluster',
                        'DBClusterMembers': [{'DBInstanceIdentifier': 'test-instance-1'}],
                    }
                ]
            },
            # Second call (polling): cluster still exists
            {'DBClusters': [{'DBClusterIdentifier': 'test-cluster'}]},
            # Third call (polling): cluster gone
            ClientError(
                {'Error': {'Code': 'DBClusterNotFoundFault', 'Message': 'Not found'}},
                'DescribeDBClusters',
            ),
        ]

        mock_rds.list_tags_for_resource.return_value = {
            'TagList': [{'Key': 'CreatedBy', 'Value': 'MCP'}]
        }

        # Instance polling: first call exists, second call gone
        mock_rds.describe_db_instances.side_effect = [
            ClientError(
                {'Error': {'Code': 'DBInstanceNotFoundFault', 'Message': 'Not found'}},
                'DescribeDBInstances',
            ),
        ]

        internal_delete_cluster('us-east-1', 'test-cluster')

        mock_rds.delete_db_instance.assert_called_once_with(
            DBInstanceIdentifier='test-instance-1',
            SkipFinalSnapshot=True,
            DeleteAutomatedBackups=True,
        )
        mock_rds.delete_db_cluster.assert_called_once_with(
            DBClusterIdentifier='test-cluster',
            SkipFinalSnapshot=True,
        )

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.boto3')
    def test_delete_cluster_not_found(self, mock_boto3):
        """Test deletion when cluster doesn't exist — should return silently."""
        mock_rds = MagicMock()
        mock_boto3.client.return_value = mock_rds

        mock_rds.describe_db_clusters.side_effect = ClientError(
            {'Error': {'Code': 'DBClusterNotFoundFault', 'Message': 'Not found'}},
            'DescribeDBClusters',
        )

        # Should not raise
        internal_delete_cluster('us-east-1', 'nonexistent-cluster')

        mock_rds.delete_db_instance.assert_not_called()
        mock_rds.delete_db_cluster.assert_not_called()

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.boto3')
    def test_delete_cluster_not_created_by_mcp(self, mock_boto3):
        """Test deletion is rejected when cluster was not created by MCP."""
        mock_rds = MagicMock()
        mock_boto3.client.return_value = mock_rds

        mock_rds.describe_db_clusters.return_value = {
            'DBClusters': [
                {
                    'DBClusterIdentifier': 'test-cluster',
                    'Status': 'available',
                    'DBClusterArn': 'arn:aws:rds:us-east-1:123456789012:cluster:test-cluster',
                    'DBClusterMembers': [],
                }
            ]
        }

        mock_rds.list_tags_for_resource.return_value = {
            'TagList': [{'Key': 'Environment', 'Value': 'prod'}]
        }

        with pytest.raises(Exception, match='Can only delete clusters created by MCP tool'):
            internal_delete_cluster('us-east-1', 'test-cluster')

        mock_rds.delete_db_instance.assert_not_called()
        mock_rds.delete_db_cluster.assert_not_called()

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.boto3')
    def test_delete_cluster_no_tags(self, mock_boto3):
        """Test deletion is rejected when cluster has no tags."""
        mock_rds = MagicMock()
        mock_boto3.client.return_value = mock_rds

        mock_rds.describe_db_clusters.return_value = {
            'DBClusters': [
                {
                    'DBClusterIdentifier': 'test-cluster',
                    'Status': 'available',
                    'DBClusterArn': 'arn:aws:rds:us-east-1:123456789012:cluster:test-cluster',
                    'DBClusterMembers': [],
                }
            ]
        }

        mock_rds.list_tags_for_resource.return_value = {'TagList': []}

        with pytest.raises(Exception, match='Can only delete clusters created by MCP tool'):
            internal_delete_cluster('us-east-1', 'test-cluster')

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.boto3')
    def test_delete_cluster_describe_error(self, mock_boto3):
        """Test deletion when describe_db_clusters returns unexpected error."""
        mock_rds = MagicMock()
        mock_boto3.client.return_value = mock_rds

        mock_rds.describe_db_clusters.side_effect = ClientError(
            {'Error': {'Code': 'AccessDenied', 'Message': 'Access denied'}},
            'DescribeDBClusters',
        )

        with pytest.raises(ClientError):
            internal_delete_cluster('us-east-1', 'test-cluster')

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.boto3')
    def test_delete_cluster_instance_already_deleted(self, mock_boto3):
        """Test deletion when instance is already gone."""
        mock_rds = MagicMock()
        mock_boto3.client.return_value = mock_rds

        mock_rds.describe_db_clusters.side_effect = [
            {
                'DBClusters': [
                    {
                        'DBClusterIdentifier': 'test-cluster',
                        'Status': 'available',
                        'DBClusterArn': 'arn:aws:rds:us-east-1:123456789012:cluster:test-cluster',
                        'DBClusterMembers': [{'DBInstanceIdentifier': 'test-instance-1'}],
                    }
                ]
            },
            # Polling: cluster gone
            ClientError(
                {'Error': {'Code': 'DBClusterNotFoundFault', 'Message': 'Not found'}},
                'DescribeDBClusters',
            ),
        ]

        mock_rds.list_tags_for_resource.return_value = {
            'TagList': [{'Key': 'CreatedBy', 'Value': 'MCP'}]
        }

        # delete_db_instance returns "already deleted"
        mock_rds.delete_db_instance.side_effect = ClientError(
            {'Error': {'Code': 'DBInstanceNotFoundFault', 'Message': 'Not found'}},
            'DeleteDBInstance',
        )

        # Instance polling: already gone
        mock_rds.describe_db_instances.side_effect = ClientError(
            {'Error': {'Code': 'DBInstanceNotFoundFault', 'Message': 'Not found'}},
            'DescribeDBInstances',
        )

        internal_delete_cluster('us-east-1', 'test-cluster')

        # delete_db_instance was called but instance was already gone — that's OK
        mock_rds.delete_db_instance.assert_called_once()
        mock_rds.delete_db_cluster.assert_called_once()

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.boto3')
    def test_delete_cluster_instance_delete_error(self, mock_boto3):
        """Test deletion when instance deletion fails with unexpected error."""
        mock_rds = MagicMock()
        mock_boto3.client.return_value = mock_rds

        mock_rds.describe_db_clusters.return_value = {
            'DBClusters': [
                {
                    'DBClusterIdentifier': 'test-cluster',
                    'Status': 'available',
                    'DBClusterArn': 'arn:aws:rds:us-east-1:123456789012:cluster:test-cluster',
                    'DBClusterMembers': [{'DBInstanceIdentifier': 'test-instance-1'}],
                }
            ]
        }

        mock_rds.list_tags_for_resource.return_value = {
            'TagList': [{'Key': 'CreatedBy', 'Value': 'MCP'}]
        }

        mock_rds.delete_db_instance.side_effect = ClientError(
            {'Error': {'Code': 'InternalFailure', 'Message': 'Internal error'}},
            'DeleteDBInstance',
        )

        with pytest.raises(ClientError):
            internal_delete_cluster('us-east-1', 'test-cluster')

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.boto3')
    def test_delete_cluster_delete_cluster_error(self, mock_boto3):
        """Test deletion when delete_db_cluster fails."""
        mock_rds = MagicMock()
        mock_boto3.client.return_value = mock_rds

        mock_rds.describe_db_clusters.return_value = {
            'DBClusters': [
                {
                    'DBClusterIdentifier': 'test-cluster',
                    'Status': 'available',
                    'DBClusterArn': 'arn:aws:rds:us-east-1:123456789012:cluster:test-cluster',
                    'DBClusterMembers': [],
                }
            ]
        }

        mock_rds.list_tags_for_resource.return_value = {
            'TagList': [{'Key': 'CreatedBy', 'Value': 'MCP'}]
        }

        mock_rds.delete_db_cluster.side_effect = ClientError(
            {
                'Error': {
                    'Code': 'InvalidDBClusterStateFault',
                    'Message': 'Cluster is not in a valid state',
                }
            },
            'DeleteDBCluster',
        )

        with pytest.raises(ClientError):
            internal_delete_cluster('us-east-1', 'test-cluster')

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.time')
    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.boto3')
    def test_delete_cluster_no_instances(self, mock_boto3, mock_time):
        """Test deletion of cluster with no instances."""
        mock_rds = MagicMock()
        mock_boto3.client.return_value = mock_rds

        mock_rds.describe_db_clusters.side_effect = [
            {
                'DBClusters': [
                    {
                        'DBClusterIdentifier': 'test-cluster',
                        'Status': 'available',
                        'DBClusterArn': 'arn:aws:rds:us-east-1:123456789012:cluster:test-cluster',
                        'DBClusterMembers': [],
                    }
                ]
            },
            # Polling: cluster gone
            ClientError(
                {'Error': {'Code': 'DBClusterNotFoundFault', 'Message': 'Not found'}},
                'DescribeDBClusters',
            ),
        ]

        mock_rds.list_tags_for_resource.return_value = {
            'TagList': [{'Key': 'CreatedBy', 'Value': 'MCP'}]
        }

        internal_delete_cluster('us-east-1', 'test-cluster')

        mock_rds.delete_db_instance.assert_not_called()
        mock_rds.delete_db_cluster.assert_called_once()


# =============================================================================
# TESTS FOR: internal_get_cluster_valid_endpoints
# =============================================================================


class TestInternalGetClusterValidEndpoints:
    """Tests for internal_get_cluster_valid_endpoints function.

    Covers cluster-level dict parsing (writer, reader, custom endpoints, port
    parsing) and the member-instance lookup branch that queries
    describe_db_instances. Tests that don't exercise the member-instance
    branch don't need to patch the RDS client because the function only
    reaches AWS when DBClusterMembers contains an identifier.
    """

    def test_writer_and_reader_endpoints_included(self):
        """Writer and reader endpoints are both returned with the cluster port."""
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'ReaderEndpoint': 'cluster.reader.rds.amazonaws.com',
            'Port': 5432,
        }

        result = internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

        assert ('cluster.writer.rds.amazonaws.com', 5432) in result
        assert ('cluster.reader.rds.amazonaws.com', 5432) in result
        assert len(result) == 2

    def test_custom_endpoints_included(self):
        """Custom endpoints are included alongside writer/reader."""
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'ReaderEndpoint': 'cluster.reader.rds.amazonaws.com',
            'CustomEndpoints': [
                'cluster.custom-a.rds.amazonaws.com',
                'cluster.custom-b.rds.amazonaws.com',
            ],
            'Port': 5432,
        }

        result = internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

        assert ('cluster.custom-a.rds.amazonaws.com', 5432) in result
        assert ('cluster.custom-b.rds.amazonaws.com', 5432) in result
        assert len(result) == 4

    def test_custom_endpoints_none_is_treated_as_empty(self):
        """Explicit CustomEndpoints=None does not crash and yields no custom entries."""
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'ReaderEndpoint': 'cluster.reader.rds.amazonaws.com',
            'CustomEndpoints': None,
            'Port': 5432,
        }

        result = internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

        assert len(result) == 2

    def test_custom_endpoints_empty_list_yields_no_extras(self):
        """An empty CustomEndpoints list contributes nothing."""
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'ReaderEndpoint': 'cluster.reader.rds.amazonaws.com',
            'CustomEndpoints': [],
            'Port': 5432,
        }

        result = internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

        assert len(result) == 2

    def test_port_as_string_parses(self):
        """Port returned as a string (as the RDS API sometimes does) is parsed as int."""
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'Port': '5432',
        }

        result = internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

        assert ('cluster.writer.rds.amazonaws.com', 5432) in result

    def test_missing_port_raises_value_error(self):
        """Missing Port suppresses all cluster-level endpoints, yielding an empty list → ValueError."""
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'ReaderEndpoint': 'cluster.reader.rds.amazonaws.com',
        }

        with pytest.raises(ValueError, match='no valid connection endpoints'):
            internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

    def test_invalid_port_string_falls_back_to_default(self):
        """Unparseable Port falls back to DEFAULT_POSTGRES_PORT (5432)."""
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'Port': 'not-a-number',
        }

        result = internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

        assert ('cluster.writer.rds.amazonaws.com', 5432) in result

    def test_empty_cluster_properties_raises_value_error(self):
        """Empty cluster properties yield no endpoints and must raise ValueError."""
        with pytest.raises(ValueError, match='no valid connection endpoints'):
            internal_get_cluster_valid_endpoints({}, 'us-east-1')

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_members_included_when_describe_succeeds(self, mock_create_client):
        """Each member instance's endpoint is included in the valid list."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        mock_rds.describe_db_instances.side_effect = [
            {
                'DBInstances': [
                    {
                        'Endpoint': {
                            'Address': 'instance-1.abc.us-east-1.rds.amazonaws.com',
                            'Port': 5432,
                        }
                    }
                ]
            },
            {
                'DBInstances': [
                    {
                        'Endpoint': {
                            'Address': 'instance-2.abc.us-east-1.rds.amazonaws.com',
                            'Port': 5432,
                        }
                    }
                ]
            },
        ]
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'Port': 5432,
            'DBClusterMembers': [
                {'DBInstanceIdentifier': 'instance-1'},
                {'DBInstanceIdentifier': 'instance-2'},
            ],
        }

        result = internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

        assert ('instance-1.abc.us-east-1.rds.amazonaws.com', 5432) in result
        assert ('instance-2.abc.us-east-1.rds.amazonaws.com', 5432) in result
        assert mock_rds.describe_db_instances.call_count == 2

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_member_clienterror_is_logged_and_skipped(self, mock_create_client):
        """ClientError on one member does not abort processing of others."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        mock_rds.describe_db_instances.side_effect = [
            ClientError(
                {'Error': {'Code': 'AccessDenied', 'Message': 'denied'}},
                'DescribeDBInstances',
            ),
            {
                'DBInstances': [
                    {
                        'Endpoint': {
                            'Address': 'instance-2.abc.us-east-1.rds.amazonaws.com',
                            'Port': 5432,
                        }
                    }
                ]
            },
        ]
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'Port': 5432,
            'DBClusterMembers': [
                {'DBInstanceIdentifier': 'instance-1'},
                {'DBInstanceIdentifier': 'instance-2'},
            ],
        }

        result = internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

        # Writer endpoint is still there, and the second member's endpoint
        # is present even though the first member's lookup failed.
        assert ('cluster.writer.rds.amazonaws.com', 5432) in result
        assert ('instance-2.abc.us-east-1.rds.amazonaws.com', 5432) in result
        assert mock_rds.describe_db_instances.call_count == 2

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_member_missing_endpoint_fields_skipped(self, mock_create_client):
        """Member instance responses missing Address or Port are skipped."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        mock_rds.describe_db_instances.side_effect = [
            # No Endpoint at all
            {'DBInstances': [{}]},
            # Endpoint with no Address
            {'DBInstances': [{'Endpoint': {'Port': 5432}}]},
            # Endpoint with Address but no Port
            {
                'DBInstances': [
                    {'Endpoint': {'Address': 'instance-3.abc.us-east-1.rds.amazonaws.com'}}
                ]
            },
        ]
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'Port': 5432,
            'DBClusterMembers': [
                {'DBInstanceIdentifier': 'instance-1'},
                {'DBInstanceIdentifier': 'instance-2'},
                {'DBInstanceIdentifier': 'instance-3'},
            ],
        }

        result = internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

        # Writer endpoint is still present, but none of the malformed members
        # contributed entries.
        assert result == [('cluster.writer.rds.amazonaws.com', 5432)]

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_member_invalid_port_string_skipped(self, mock_create_client):
        """A member instance with an unparseable Port string is skipped."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        mock_rds.describe_db_instances.return_value = {
            'DBInstances': [
                {
                    'Endpoint': {
                        'Address': 'instance-1.abc.us-east-1.rds.amazonaws.com',
                        'Port': 'not-a-number',
                    }
                }
            ]
        }
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'Port': 5432,
            'DBClusterMembers': [{'DBInstanceIdentifier': 'instance-1'}],
        }

        result = internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

        # Writer endpoint is the only survivor; the member's bad port was rejected.
        assert result == [('cluster.writer.rds.amazonaws.com', 5432)]

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_members_without_identifier_are_skipped(self, mock_create_client):
        """DBClusterMembers entries lacking DBInstanceIdentifier trigger no API call."""
        cluster_properties = {
            'Endpoint': 'cluster.writer.rds.amazonaws.com',
            'Port': 5432,
            'DBClusterMembers': [{}, {'SomeOtherField': 'x'}],
        }

        result = internal_get_cluster_valid_endpoints(cluster_properties, 'us-east-1')

        assert ('cluster.writer.rds.amazonaws.com', 5432) in result
        mock_create_client.assert_not_called()


# =============================================================================
# TESTS FOR: find_proxy_for_instance
# =============================================================================


class TestFindProxyForInstance:
    """Tests for find_proxy_for_instance function."""

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_returns_endpoint_when_proxy_found(self, mock_create_client):
        """Test that the proxy endpoint is returned when a matching proxy is found."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds

        # Setup proxy paginator
        proxy_paginator = MagicMock()
        proxy_paginator.paginate.return_value = [
            {
                'DBProxies': [
                    {
                        'DBProxyName': 'my-proxy',
                        'Status': 'available',
                        'Endpoint': 'my-proxy.proxy-abc123.us-east-1.rds.amazonaws.com',
                    }
                ]
            }
        ]

        # Setup targets paginator
        targets_paginator = MagicMock()
        targets_paginator.paginate.return_value = [
            {
                'Targets': [
                    {
                        'RdsResourceId': 'my-instance',
                        'Type': 'RDS_INSTANCE',
                        'TargetHealth': {'State': 'AVAILABLE'},
                    },
                ]
            }
        ]

        def get_paginator(operation):
            if operation == 'describe_db_proxies':
                return proxy_paginator
            elif operation == 'describe_db_proxy_targets':
                return targets_paginator
            return MagicMock()

        mock_rds.get_paginator.side_effect = get_paginator

        result = find_proxy_for_instance('my-instance', 'us-east-1')

        assert result is not None
        assert result['Endpoint'] == 'my-proxy.proxy-abc123.us-east-1.rds.amazonaws.com'
        mock_create_client.assert_called_once_with(region='us-east-1')

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_returns_none_when_no_proxies_exist(self, mock_create_client):
        """Test that None is returned when no proxies exist in the region."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds

        proxy_paginator = MagicMock()
        proxy_paginator.paginate.return_value = [{'DBProxies': []}]
        mock_rds.get_paginator.return_value = proxy_paginator

        result = find_proxy_for_instance('my-instance', 'us-east-1')

        assert result is None

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_returns_none_when_proxy_targets_different_instance(self, mock_create_client):
        """Test that None is returned when proxy targets a different instance."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds

        proxy_paginator = MagicMock()
        proxy_paginator.paginate.return_value = [
            {
                'DBProxies': [
                    {
                        'DBProxyName': 'other-proxy',
                        'Status': 'available',
                        'Endpoint': 'other-proxy.proxy-abc123.us-east-1.rds.amazonaws.com',
                    }
                ]
            }
        ]

        targets_paginator = MagicMock()
        targets_paginator.paginate.return_value = [
            {
                'Targets': [
                    {
                        'RdsResourceId': 'different-instance',
                        'Type': 'RDS_INSTANCE',
                        'TargetHealth': {'State': 'AVAILABLE'},
                    },
                ]
            }
        ]

        def get_paginator(operation):
            if operation == 'describe_db_proxies':
                return proxy_paginator
            elif operation == 'describe_db_proxy_targets':
                return targets_paginator
            return MagicMock()

        mock_rds.get_paginator.side_effect = get_paginator

        result = find_proxy_for_instance('my-instance', 'us-east-1')

        assert result is None

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_skips_unavailable_proxies(self, mock_create_client):
        """Test that proxies with non-available status are skipped."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds

        proxy_paginator = MagicMock()
        proxy_paginator.paginate.return_value = [
            {
                'DBProxies': [
                    {
                        'DBProxyName': 'creating-proxy',
                        'Status': 'creating',
                        'Endpoint': 'creating-proxy.proxy-abc123.us-east-1.rds.amazonaws.com',
                    },
                    {
                        'DBProxyName': 'available-proxy',
                        'Status': 'available',
                        'Endpoint': 'available-proxy.proxy-abc123.us-east-1.rds.amazonaws.com',
                    },
                ]
            }
        ]

        targets_paginator = MagicMock()
        targets_paginator.paginate.return_value = [
            {
                'Targets': [
                    {
                        'RdsResourceId': 'my-instance',
                        'Type': 'RDS_INSTANCE',
                        'TargetHealth': {'State': 'AVAILABLE'},
                    },
                ]
            }
        ]

        def get_paginator(operation):
            if operation == 'describe_db_proxies':
                return proxy_paginator
            elif operation == 'describe_db_proxy_targets':
                return targets_paginator
            return MagicMock()

        mock_rds.get_paginator.side_effect = get_paginator

        result = find_proxy_for_instance('my-instance', 'us-east-1')

        # Should find the available proxy, not the creating one
        assert result is not None
        assert result['Endpoint'] == 'available-proxy.proxy-abc123.us-east-1.rds.amazonaws.com'
        # describe_db_proxy_targets should only be called for the available proxy
        targets_paginator.paginate.assert_called_once_with(DBProxyName='available-proxy')

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_continues_on_describe_targets_client_error(self, mock_create_client):
        """A per-proxy ClientError skips that proxy and keeps looking.

        Uses a proxy-specific fault rather than a permission error: a permission
        error means the caller can never list targets for any proxy, which is
        handled by short-circuiting instead (see the AccessDenied test below).
        """
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds

        proxy_paginator = MagicMock()
        proxy_paginator.paginate.return_value = [
            {
                'DBProxies': [
                    {
                        'DBProxyName': 'error-proxy',
                        'Status': 'available',
                        'Endpoint': 'error-proxy.proxy-abc123.us-east-1.rds.amazonaws.com',
                    },
                    {
                        'DBProxyName': 'good-proxy',
                        'Status': 'available',
                        'Endpoint': 'good-proxy.proxy-abc123.us-east-1.rds.amazonaws.com',
                    },
                ]
            }
        ]

        # First proxy's targets call raises ClientError, second succeeds
        error_targets_paginator = MagicMock()
        error_targets_paginator.paginate.side_effect = ClientError(
            {'Error': {'Code': 'InvalidDBProxyStateFault', 'Message': 'Proxy is modifying'}},
            'DescribeDBProxyTargets',
        )

        good_targets_paginator = MagicMock()
        good_targets_paginator.paginate.return_value = [
            {
                'Targets': [
                    {
                        'RdsResourceId': 'my-instance',
                        'Type': 'RDS_INSTANCE',
                        'TargetHealth': {'State': 'AVAILABLE'},
                    },
                ]
            }
        ]

        call_count = {'n': 0}

        def get_paginator(operation):
            if operation == 'describe_db_proxies':
                return proxy_paginator
            elif operation == 'describe_db_proxy_targets':
                call_count['n'] += 1
                if call_count['n'] == 1:
                    return error_targets_paginator
                return good_targets_paginator
            return MagicMock()

        mock_rds.get_paginator.side_effect = get_paginator

        result = find_proxy_for_instance('my-instance', 'us-east-1')

        # Should skip the errored proxy and find the good one
        assert result is not None
        assert result['Endpoint'] == 'good-proxy.proxy-abc123.us-east-1.rds.amazonaws.com'

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_access_denied_stops_after_one_attempt(self, mock_create_client):
        """A permissions failure must warn once and fall back, not retry per proxy.

        Lacking rds:DescribeDBProxyTargets is a property of the caller, not of any
        one proxy, so continuing the loop just multiplies identical warnings and
        wasted API calls across every proxy in the region.
        """
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds

        proxy_paginator = MagicMock()
        proxy_paginator.paginate.return_value = [
            {
                'DBProxies': [
                    {
                        'DBProxyName': f'proxy-{i}',
                        'Status': 'available',
                        'Endpoint': f'p{i}.example',
                    }
                    for i in range(4)
                ]
            }
        ]

        denied = MagicMock()
        denied.paginate.side_effect = ClientError(
            {'Error': {'Code': 'AccessDeniedException', 'Message': 'Not authorized'}},
            'DescribeDBProxyTargets',
        )

        target_calls = {'n': 0}

        def get_paginator(operation):
            if operation == 'describe_db_proxies':
                return proxy_paginator
            target_calls['n'] += 1
            return denied

        mock_rds.get_paginator.side_effect = get_paginator

        result = find_proxy_for_instance('my-instance', 'us-east-1')

        assert result is None
        assert target_calls['n'] == 1, (
            f'expected to stop after the first AccessDenied, but made '
            f'{target_calls["n"]} describe_db_proxy_targets calls'
        )

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_returns_none_on_describe_proxies_client_error(self, mock_create_client):
        """Test that a ClientError on describe_db_proxies returns None gracefully."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds

        proxy_paginator = MagicMock()
        proxy_paginator.paginate.side_effect = ClientError(
            {'Error': {'Code': 'AccessDenied', 'Message': 'Not authorized'}},
            'DescribeDBProxies',
        )
        mock_rds.get_paginator.return_value = proxy_paginator

        result = find_proxy_for_instance('my-instance', 'us-east-1')

        assert result is None

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_returns_none_on_unexpected_exception(self, mock_create_client):
        """Test that an unexpected exception returns None gracefully."""
        mock_create_client.side_effect = RuntimeError('Unexpected failure')

        result = find_proxy_for_instance('my-instance', 'us-east-1')

        assert result is None

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_paginates_across_multiple_proxy_pages(self, mock_create_client):
        """Test that pagination works across multiple pages of proxies."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds

        proxy_paginator = MagicMock()
        proxy_paginator.paginate.return_value = [
            {
                'DBProxies': [
                    {
                        'DBProxyName': 'proxy-page1',
                        'Status': 'available',
                        'Endpoint': 'proxy-page1.proxy-abc123.us-east-1.rds.amazonaws.com',
                    }
                ]
            },
            {
                'DBProxies': [
                    {
                        'DBProxyName': 'proxy-page2',
                        'Status': 'available',
                        'Endpoint': 'proxy-page2.proxy-abc123.us-east-1.rds.amazonaws.com',
                    }
                ]
            },
        ]

        # First proxy targets a different instance, second matches
        page1_targets = MagicMock()
        page1_targets.paginate.return_value = [
            {
                'Targets': [
                    {
                        'RdsResourceId': 'other-instance',
                        'Type': 'RDS_INSTANCE',
                        'TargetHealth': {'State': 'AVAILABLE'},
                    }
                ]
            }
        ]

        page2_targets = MagicMock()
        page2_targets.paginate.return_value = [
            {
                'Targets': [
                    {
                        'RdsResourceId': 'my-instance',
                        'Type': 'RDS_INSTANCE',
                        'TargetHealth': {'State': 'AVAILABLE'},
                    }
                ]
            }
        ]

        call_count = {'n': 0}

        def get_paginator(operation):
            if operation == 'describe_db_proxies':
                return proxy_paginator
            elif operation == 'describe_db_proxy_targets':
                call_count['n'] += 1
                if call_count['n'] == 1:
                    return page1_targets
                return page2_targets
            return MagicMock()

        mock_rds.get_paginator.side_effect = get_paginator

        result = find_proxy_for_instance('my-instance', 'us-east-1')

        assert result is not None
        assert result['Endpoint'] == 'proxy-page2.proxy-abc123.us-east-1.rds.amazonaws.com'

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_paginates_across_multiple_target_pages(self, mock_create_client):
        """Test that pagination works across multiple pages of targets."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds

        proxy_paginator = MagicMock()
        proxy_paginator.paginate.return_value = [
            {
                'DBProxies': [
                    {
                        'DBProxyName': 'my-proxy',
                        'Status': 'available',
                        'Endpoint': 'my-proxy.proxy-abc123.us-east-1.rds.amazonaws.com',
                    }
                ]
            }
        ]

        targets_paginator = MagicMock()
        targets_paginator.paginate.return_value = [
            {
                'Targets': [
                    {
                        'RdsResourceId': 'other-instance-1',
                        'Type': 'RDS_INSTANCE',
                        'TargetHealth': {'State': 'AVAILABLE'},
                    }
                ]
            },
            {
                'Targets': [
                    {
                        'RdsResourceId': 'my-instance',
                        'Type': 'RDS_INSTANCE',
                        'TargetHealth': {'State': 'AVAILABLE'},
                    }
                ]
            },
        ]

        def get_paginator(operation):
            if operation == 'describe_db_proxies':
                return proxy_paginator
            elif operation == 'describe_db_proxy_targets':
                return targets_paginator
            return MagicMock()

        mock_rds.get_paginator.side_effect = get_paginator

        result = find_proxy_for_instance('my-instance', 'us-east-1')

        assert result is not None
        assert result['Endpoint'] == 'my-proxy.proxy-abc123.us-east-1.rds.amazonaws.com'

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_empty_targets_list(self, mock_create_client):
        """Test handling of a proxy with no targets."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds

        proxy_paginator = MagicMock()
        proxy_paginator.paginate.return_value = [
            {
                'DBProxies': [
                    {
                        'DBProxyName': 'empty-proxy',
                        'Status': 'available',
                        'Endpoint': 'empty-proxy.proxy-abc123.us-east-1.rds.amazonaws.com',
                    }
                ]
            }
        ]

        targets_paginator = MagicMock()
        targets_paginator.paginate.return_value = [{'Targets': []}]

        def get_paginator(operation):
            if operation == 'describe_db_proxies':
                return proxy_paginator
            elif operation == 'describe_db_proxy_targets':
                return targets_paginator
            return MagicMock()

        mock_rds.get_paginator.side_effect = get_paginator

        result = find_proxy_for_instance('my-instance', 'us-east-1')

        assert result is None


# =============================================================================
# TESTS FOR: proxy_supports_connection
# =============================================================================

SECRET_A = 'arn:aws:secretsmanager:us-east-1:111122223333:secret:a'  # pragma: allowlist secret
SECRET_B = 'arn:aws:secretsmanager:us-east-1:111122223333:secret:b'  # pragma: allowlist secret


def _auth_proxy(*entries, name='p1'):
    """A DBProxy carrying the given Auth entries."""
    return {
        'DBProxyName': name,
        'Status': 'available',
        'Endpoint': 'p1.example',
        'Auth': list(entries),
    }


def _entry(secret_arn=SECRET_A, iam_auth='DISABLED', user='postgres'):
    """One UserAuthConfigInfo entry."""
    return {
        'UserName': user,
        'AuthScheme': 'SECRETS',
        'SecretArn': secret_arn,
        'IAMAuth': iam_auth,
    }


class TestProxySupportsConnection:
    """Whether a proxy will actually accept the connection we are about to make.

    This is what makes --rds_proxy=auto safe: a proxy can front the instance and
    still reject us, which would turn a working direct connection into an auth
    failure. Each case below is a configuration we would otherwise route into.
    """

    def test_password_auth_accepted_when_secret_is_registered(self):
        """The ordinary case: our secret is in the proxy's Auth list."""
        ok, reason = proxy_supports_connection(
            _auth_proxy(_entry(secret_arn=SECRET_A)),
            ConnectionMethod.PG_WIRE_PROTOCOL,
            SECRET_A,
        )
        assert ok is True
        assert SECRET_A in reason or 'postgres' in reason

    def test_password_auth_rejected_when_a_different_secret_is_registered(self):
        """The proxy-for-someone-else case that motivated making this opt-in.

        A proxy created for another consumer registers that consumer's secret. It
        fronts our instance, but has no credentials for us.
        """
        ok, reason = proxy_supports_connection(
            _auth_proxy(_entry(secret_arn=SECRET_B)),
            ConnectionMethod.PG_WIRE_PROTOCOL,
            SECRET_A,
        )
        assert ok is False
        assert 'different secret' in reason

    def test_password_auth_rejected_when_proxy_requires_iam(self):
        """IAMAuth=REQUIRED accepts only IAM tokens, so a password is refused."""
        ok, reason = proxy_supports_connection(
            _auth_proxy(_entry(iam_auth='REQUIRED')),
            ConnectionMethod.PG_WIRE_PROTOCOL,
            SECRET_A,
        )
        assert ok is False
        assert 'REQUIRED' in reason

    def test_password_auth_rejected_when_no_secret_is_configured(self):
        """Without a resolved secret there is nothing to match against."""
        ok, reason = proxy_supports_connection(
            _auth_proxy(_entry()), ConnectionMethod.PG_WIRE_PROTOCOL, ''
        )
        assert ok is False
        assert 'secret' in reason

    @pytest.mark.parametrize('iam_auth', ['REQUIRED', 'ENABLED'])
    def test_iam_auth_accepted_when_permitted(self, iam_auth):
        """Both REQUIRED and ENABLED allow an IAM token."""
        ok, _ = proxy_supports_connection(
            _auth_proxy(_entry(iam_auth=iam_auth)),
            ConnectionMethod.PG_WIRE_IAM_PROTOCOL,
            '',
        )
        assert ok is True

    def test_iam_auth_rejected_when_disabled(self):
        """IAMAuth=DISABLED refuses an IAM token even though the proxy fronts us."""
        ok, reason = proxy_supports_connection(
            _auth_proxy(_entry(iam_auth='DISABLED')),
            ConnectionMethod.PG_WIRE_IAM_PROTOCOL,
            '',
        )
        assert ok is False
        assert 'DISABLED' in reason

    def test_any_compatible_entry_is_enough(self):
        """A proxy with several users only needs one entry that fits."""
        ok, _ = proxy_supports_connection(
            _auth_proxy(
                _entry(secret_arn=SECRET_B, user='other'),
                _entry(secret_arn=SECRET_A, user='postgres'),
            ),
            ConnectionMethod.PG_WIRE_PROTOCOL,
            SECRET_A,
        )
        assert ok is True

    def test_rds_api_never_uses_a_proxy(self):
        """The Data API speaks HTTPS to the cluster, so a proxy is not on its path."""
        ok, reason = proxy_supports_connection(
            _auth_proxy(_entry()), ConnectionMethod.RDS_API, SECRET_A
        )
        assert ok is False
        assert 'does not use an RDS Proxy' in reason

    def test_proxy_with_no_auth_entries_is_rejected(self):
        """Nothing to authenticate against."""
        ok, reason = proxy_supports_connection(
            _auth_proxy(), ConnectionMethod.PG_WIRE_PROTOCOL, SECRET_A
        )
        assert ok is False
        assert 'no Auth entries' in reason

    def test_missing_iam_auth_field_is_treated_as_disabled(self):
        """Absent IAMAuth must not be read as permission to use IAM."""
        entry = {'UserName': 'postgres', 'SecretArn': SECRET_A}
        ok, _ = proxy_supports_connection(
            _auth_proxy(entry), ConnectionMethod.PG_WIRE_IAM_PROTOCOL, ''
        )
        assert ok is False
        # ... but password auth against the same entry is fine.
        ok, _ = proxy_supports_connection(
            _auth_proxy(entry), ConnectionMethod.PG_WIRE_PROTOCOL, SECRET_A
        )
        assert ok is True


# =============================================================================
# TESTS FOR: Aurora (APG) proxy discovery and endpoint selection
# =============================================================================
#
# Target shapes below are copied from a real Aurora proxy
# (describe-db-proxy-targets on a healthy db.t3.medium cluster). Two details are
# load-bearing and were both initially assumed wrong:
#   - the TRACKED_CLUSTER entry carries NO TargetHealth and NO Role, even when
#     every member is healthy;
#   - member Role is 'UNKNOWN' until the target finishes registering, then
#     becomes READ_WRITE / READ_ONLY.


def _cluster_target(cluster_id='my-cluster'):
    """The TRACKED_CLUSTER entry: no TargetHealth, no Role."""
    return {'RdsResourceId': cluster_id, 'Port': 5432, 'Type': 'TRACKED_CLUSTER'}


def _member_target(instance_id, role, cluster_id='my-cluster', state='AVAILABLE'):
    """One Aurora member instance entry."""
    return {
        'Endpoint': f'{instance_id}.abc.us-east-1.rds.amazonaws.com',
        'TrackedClusterId': cluster_id,
        'RdsResourceId': instance_id,
        'Port': 5432,
        'Type': 'RDS_INSTANCE',
        'Role': role,
        'TargetHealth': {'State': state},
    }


def _healthy_aurora_targets(cluster_id='my-cluster'):
    return [
        _cluster_target(cluster_id),
        _member_target('my-cluster-instance-1', 'READ_WRITE', cluster_id),
        _member_target('my-cluster-instance-1-reader', 'READ_ONLY', cluster_id),
    ]


def _proxy_paginators(mock_rds, proxies, targets):
    """Wire describe_db_proxies / describe_db_proxy_targets paginators."""
    proxy_pag = MagicMock()
    proxy_pag.paginate.return_value = [{'DBProxies': proxies}]
    target_pag = MagicMock()
    target_pag.paginate.return_value = [{'Targets': targets}]

    def get_paginator(op):
        if op == 'describe_db_proxies':
            return proxy_pag
        if op == 'describe_db_proxy_targets':
            return target_pag
        return MagicMock()

    mock_rds.get_paginator.side_effect = get_paginator


APG_PROXY = {
    'DBProxyName': 'my-cluster',
    'Status': 'available',
    'Endpoint': 'my-cluster.proxy-abc.us-east-1.rds.amazonaws.com',
}


class TestFindProxyForCluster:
    """Aurora matches on the cluster entry, with health taken from the members."""

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_matches_tracked_cluster_entry(self, mock_create_client):
        """The cluster entry has no TargetHealth, so requiring it would reject Aurora."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        _proxy_paginators(mock_rds, [APG_PROXY], _healthy_aurora_targets())

        result = find_proxy_for_cluster('my-cluster', 'us-east-1', want_read_only=False)

        assert result is not None
        assert result['DBProxyName'] == 'my-cluster'

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_read_only_request_needs_a_healthy_reader(self, mock_create_client):
        """A read-only request must not be satisfied by a writer-only cluster.

        Otherwise reads would be served by the primary, which is exactly what
        asking for the reader endpoint is meant to avoid.
        """
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        _proxy_paginators(
            mock_rds,
            [APG_PROXY],
            [
                _cluster_target(),
                _member_target('my-cluster-instance-1', 'READ_WRITE'),
            ],
        )

        assert find_proxy_for_cluster('my-cluster', 'us-east-1', want_read_only=True) is None
        # The same cluster is still usable for writes.
        assert find_proxy_for_cluster('my-cluster', 'us-east-1', want_read_only=False) is not None

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_unhealthy_members_mean_no_proxy(self, mock_create_client):
        """Health comes from the members, since the cluster entry reports none."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        _proxy_paginators(
            mock_rds,
            [APG_PROXY],
            [
                _cluster_target(),
                _member_target('my-cluster-instance-1', 'READ_WRITE', state='UNAVAILABLE'),
            ],
        )

        assert find_proxy_for_cluster('my-cluster', 'us-east-1', want_read_only=False) is None

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_registering_members_mean_no_proxy(self, mock_create_client):
        """Role is 'UNKNOWN' while registering, and health is UNAVAILABLE.

        Observed live as PENDING_PROXY_CAPACITY while the proxy scaled up.
        """
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        _proxy_paginators(
            mock_rds,
            [APG_PROXY],
            [
                _cluster_target(),
                _member_target('my-cluster-instance-1', 'UNKNOWN', state='UNAVAILABLE'),
                _member_target('my-cluster-instance-1-reader', 'UNKNOWN', state='UNAVAILABLE'),
            ],
        )

        assert find_proxy_for_cluster('my-cluster', 'us-east-1', want_read_only=False) is None

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_other_cluster_does_not_match(self, mock_create_client):
        """Matching is by identifier, not "any Aurora proxy will do"."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        _proxy_paginators(mock_rds, [APG_PROXY], _healthy_aurora_targets('someone-elses-cluster'))

        assert find_proxy_for_cluster('my-cluster', 'us-east-1', want_read_only=False) is None

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_aurora_member_is_not_matched_as_a_standalone_instance(self, mock_create_client):
        """An Aurora member must not match the instance lookup.

        Members appear as RDS_INSTANCE targets, but a proxy fronting a cluster
        chooses the backend, so it cannot be asked for one specific member.
        Matching one would promise routing the proxy does not honor.
        """
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        _proxy_paginators(mock_rds, [APG_PROXY], _healthy_aurora_targets())

        assert find_proxy_for_instance('my-cluster-instance-1', 'us-east-1') is None


class TestSelectProxyEndpoint:
    """Picking the proxy endpoint whose TargetRole matches what was asked for."""

    def test_read_write_uses_the_default_endpoint_without_an_api_call(self):
        """The default endpoint is READ_WRITE, so no enumeration is needed."""
        endpoint, reason = select_proxy_endpoint(APG_PROXY, 'us-east-1', want_read_only=False)
        assert endpoint == 'my-cluster.proxy-abc.us-east-1.rds.amazonaws.com'
        assert 'default read/write' in reason

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_read_only_picks_a_read_only_endpoint(self, mock_create_client):
        """Shape taken from a real describe-db-proxy-endpoints response."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        pag = MagicMock()
        pag.paginate.return_value = [
            {
                'DBProxyEndpoints': [
                    {
                        'DBProxyEndpointName': 'default',
                        'Status': 'available',
                        'TargetRole': 'READ_WRITE',
                        'IsDefault': True,
                        'Endpoint': 'my-cluster.proxy-abc.us-east-1.rds.amazonaws.com',
                    },
                    {
                        'DBProxyEndpointName': 'my-cluster-read-only',
                        'Status': 'available',
                        'TargetRole': 'READ_ONLY',
                        'IsDefault': False,
                        'Endpoint': 'my-cluster-read-only.endpoint.proxy-abc.us-east-1.rds.amazonaws.com',
                    },
                ]
            }
        ]
        mock_rds.get_paginator.return_value = pag

        endpoint, reason = select_proxy_endpoint(APG_PROXY, 'us-east-1', want_read_only=True)

        assert endpoint == 'my-cluster-read-only.endpoint.proxy-abc.us-east-1.rds.amazonaws.com'
        assert 'READ_ONLY' in reason

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_no_read_only_endpoint_returns_none_rather_than_the_default(self, mock_create_client):
        """This is the decision that keeps reads off the writer.

        Falling back to the default endpoint would silently turn a read-only
        connection into a writer connection; returning None sends the caller
        direct instead.
        """
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        pag = MagicMock()
        pag.paginate.return_value = [
            {
                'DBProxyEndpoints': [
                    {
                        'DBProxyEndpointName': 'default',
                        'Status': 'available',
                        'TargetRole': 'READ_WRITE',
                        'IsDefault': True,
                        'Endpoint': 'my-cluster.proxy-abc.us-east-1.rds.amazonaws.com',
                    }
                ]
            }
        ]
        mock_rds.get_paginator.return_value = pag

        endpoint, reason = select_proxy_endpoint(APG_PROXY, 'us-east-1', want_read_only=True)

        assert endpoint is None
        assert 'READ_ONLY' in reason

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_unavailable_read_only_endpoint_is_not_used(self, mock_create_client):
        """An endpoint still being created cannot serve traffic."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        pag = MagicMock()
        pag.paginate.return_value = [
            {
                'DBProxyEndpoints': [
                    {
                        'DBProxyEndpointName': 'ro',
                        'Status': 'creating',
                        'TargetRole': 'READ_ONLY',
                        'Endpoint': 'ro.endpoint.proxy-abc.us-east-1.rds.amazonaws.com',
                    }
                ]
            }
        ]
        mock_rds.get_paginator.return_value = pag

        endpoint, _ = select_proxy_endpoint(APG_PROXY, 'us-east-1', want_read_only=True)
        assert endpoint is None

    @patch('awslabs.postgres_mcp_server.connection.cp_api_connection.internal_create_rds_client')
    def test_api_failure_falls_back_to_no_endpoint(self, mock_create_client):
        """Best-effort: a describe failure means direct, not a crash."""
        mock_rds = MagicMock()
        mock_create_client.return_value = mock_rds
        pag = MagicMock()
        pag.paginate.side_effect = ClientError(
            {'Error': {'Code': 'AccessDenied', 'Message': 'nope'}}, 'DescribeDBProxyEndpoints'
        )
        mock_rds.get_paginator.return_value = pag

        endpoint, reason = select_proxy_endpoint(APG_PROXY, 'us-east-1', want_read_only=True)
        assert endpoint is None
        assert 'AccessDenied' in reason

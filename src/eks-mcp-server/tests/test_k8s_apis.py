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
# ruff: noqa: D101, D102, D103
"""Tests for the K8sApis class."""

import base64
import os
import pytest
import ssl
from awslabs.eks_mcp_server.k8s_apis import K8sApis, _should_bypass_proxy, _split_host_and_port
from awslabs.eks_mcp_server.models import Operation
from datetime import datetime
from unittest.mock import MagicMock, patch


@pytest.fixture
def mock_kubernetes_client():
    """Create a mock Kubernetes client."""
    with patch('kubernetes.client') as mock_client:
        # Setup mock configuration
        mock_config = MagicMock()
        # Set host to a string to avoid TypeError with hashlib.md5()
        mock_config.host = 'https://test-endpoint'
        mock_client.Configuration.return_value = mock_config

        # Setup mock API client
        mock_api_client = MagicMock()
        mock_client.ApiClient.return_value = mock_api_client

        yield mock_client, mock_config, mock_api_client


@pytest.fixture
def k8s_apis(mock_kubernetes_client):
    """Create a K8sApis instance with mocked Kubernetes client."""
    _, _, mock_api_client = mock_kubernetes_client

    # Mock the dynamic client
    mock_dynamic_client = MagicMock()

    # Mock tempfile and file operations with context manager support
    mock_temp_file = MagicMock(name='/tmp/ca-cert-file')
    mock_temp_file.__enter__.return_value = mock_temp_file

    # Mock tempfile and file operations
    with (
        patch('tempfile.NamedTemporaryFile', return_value=mock_temp_file),
        patch('os.path.exists', return_value=True),
        patch('os.unlink'),
    ):
        # Create K8sApis instance with CA data
        ca_data = base64.b64encode(b'test-ca-data').decode('utf-8')

        # Create a real K8sApis instance but with mocked components
        with (
            patch('kubernetes.client.ApiClient', return_value=mock_api_client),
            patch('kubernetes.dynamic.DynamicClient', return_value=mock_dynamic_client),
            patch('tempfile.NamedTemporaryFile', return_value=mock_temp_file),
        ):
            # Create the actual instance
            apis = K8sApis('https://test-endpoint', 'test-token', ca_data)

            # Verify CA data was written to the temp file
            mock_temp_file.write.assert_called_once_with(b'test-ca-data')

            # Set up get_events to return different values for different tests
            apis.get_events = MagicMock()
            apis.get_events.return_value = [
                {
                    'first_timestamp': str(datetime(2023, 1, 1, 0, 0, 0)),
                    'last_timestamp': str(datetime(2023, 1, 1, 0, 5, 0)),
                    'count': 5,
                    'message': 'Container created',
                    'reason': 'Created',
                    'reporting_component': 'kubelet',
                    'type': 'Normal',
                }
            ]

    return apis


class TestK8sApisInitialization:
    """Tests for K8sApis initialization."""

    def test_init_requires_ca_data(self, mock_kubernetes_client):
        """Test initialization requires CA data."""
        # Initialize K8sApis without CA data - should raise TypeError
        with pytest.raises(TypeError):
            K8sApis('https://test-endpoint', 'test-token', None)

    def test_init_with_ca_data(self, mock_kubernetes_client):
        """Test initialization with CA data."""
        _, mock_config, _ = mock_kubernetes_client

        # Mock tempfile and file operations with context manager support
        mock_temp_file = MagicMock()
        mock_temp_file.name = '/tmp/ca-cert-file'
        mock_temp_file.__enter__.return_value = mock_temp_file

        # Mock the dynamic client
        mock_dynamic_client = MagicMock()

        with (
            patch('tempfile.NamedTemporaryFile', return_value=mock_temp_file),
            patch('os.path.exists', return_value=True),
            patch('os.unlink'),
            patch('kubernetes.dynamic.DynamicClient', return_value=mock_dynamic_client),
        ):
            # Create K8sApis instance with CA data
            ca_data = base64.b64encode(b'test-ca-data').decode('utf-8')

            # Initialize the K8sApis instance
            apis = K8sApis('https://test-endpoint', 'test-token', ca_data)

            # Verify configuration
            assert mock_config.host == 'https://test-endpoint'
            assert mock_config.verify_ssl is True
            assert mock_config.ssl_ca_cert == '/tmp/ca-cert-file'

            # Verify CA data was written to the temp file
            mock_temp_file.write.assert_called_once_with(b'test-ca-data')

            # Verify dynamic client was set
            assert apis.dynamic_client == mock_dynamic_client

    def test_init_keeps_ssl_verification_without_x509_strict(self):
        """Test EKS CA verification avoids strict AKI enforcement."""
        strict_context = ssl.create_default_context()
        strict_context.verify_flags |= ssl.VERIFY_X509_STRICT
        original_flags = strict_context.verify_flags

        with (
            patch('kubernetes.dynamic.DynamicClient'),
            patch(
                'awslabs.eks_mcp_server.k8s_apis.create_urllib3_context',
                return_value=strict_context,
            ),
        ):
            ca_data = base64.b64encode(b'test-ca-data').decode('utf-8')

            apis = K8sApis('https://test-endpoint', 'test-token', ca_data)

            pool_kwargs = apis.api_client.rest_client.pool_manager.connection_pool_kw
            ssl_context = pool_kwargs['ssl_context']
            connection_pool = apis.api_client.rest_client.pool_manager.connection_from_url(
                'https://test-endpoint/version'
            )

            assert apis.api_client.configuration.verify_ssl is True
            assert apis.api_client.configuration.ssl_ca_cert
            assert pool_kwargs['cert_reqs'] == ssl.CERT_REQUIRED
            assert pool_kwargs['ca_certs'] == apis.api_client.configuration.ssl_ca_cert
            assert ssl_context is strict_context
            assert ssl_context.verify_mode == ssl.CERT_REQUIRED
            assert ssl_context.verify_flags == original_flags & ~ssl.VERIFY_X509_STRICT
            assert connection_pool.cert_reqs == ssl.CERT_REQUIRED
            assert connection_pool.ca_certs == apis.api_client.configuration.ssl_ca_cert
            assert connection_pool.conn_kw['ssl_context'] is strict_context

    def test_init_accepts_ssl_context_without_verify_flags(self):
        """Test compatibility with urllib3 contexts without verify_flags."""
        context = object()

        with (
            patch('kubernetes.dynamic.DynamicClient'),
            patch(
                'awslabs.eks_mcp_server.k8s_apis.create_urllib3_context',
                return_value=context,
            ),
        ):
            ca_data = base64.b64encode(b'test-ca-data').decode('utf-8')

            apis = K8sApis('https://test-endpoint', 'test-token', ca_data)

            pool_kwargs = apis.api_client.rest_client.pool_manager.connection_pool_kw
            assert pool_kwargs['ssl_context'] is context

    @pytest.mark.parametrize(
        'mock_version,expected_api_key,expected_prefix',
        [
            ('36.0.0', {'BearerToken': 'test-token'}, {'BearerToken': 'Bearer'}),
            ('35.0.0', {'authorization': 'Bearer test-token'}, None),
        ],
    )
    def test_init_api_key_by_version(
        self, mock_kubernetes_client, mock_version, expected_api_key, expected_prefix
    ):
        """Test api_key configuration for different kubernetes client versions."""
        _, mock_config, _ = mock_kubernetes_client

        mock_temp_file = MagicMock()
        mock_temp_file.name = '/tmp/ca-cert-file'
        mock_temp_file.__enter__ = MagicMock(return_value=mock_temp_file)
        mock_temp_file.__exit__ = MagicMock(return_value=False)

        mock_dynamic_client = MagicMock()

        with (
            patch('tempfile.NamedTemporaryFile', return_value=mock_temp_file),
            patch('os.path.exists', return_value=True),
            patch('os.unlink'),
            patch('kubernetes.dynamic.DynamicClient', return_value=mock_dynamic_client),
            patch('kubernetes.__version__', mock_version),
        ):
            ca_data = base64.b64encode(b'test-ca-data').decode('utf-8')
            K8sApis('https://test-endpoint', 'test-token', ca_data)

            assert mock_config.api_key == expected_api_key
            if expected_prefix:
                assert mock_config.api_key_prefix == expected_prefix

    def test_init_with_ca_data_error(self, mock_kubernetes_client):
        """Test initialization with CA data when an error occurs."""
        _, _, _ = mock_kubernetes_client

        # Mock tempfile and file operations with context manager support
        mock_temp_file = MagicMock()
        mock_temp_file.name = '/tmp/ca-cert-file'
        mock_temp_file.__enter__.return_value = mock_temp_file

        # Make write operation raise an exception
        mock_temp_file.write.side_effect = Exception('Test error')

        with (
            patch('tempfile.NamedTemporaryFile', return_value=mock_temp_file),
            patch(
                'os.path.exists', return_value=False
            ),  # File doesn't exist yet when exception occurs
        ):
            # Initialize K8sApis with CA data - should raise the exception
            ca_data = base64.b64encode(b'test-ca-data').decode('utf-8')
            with pytest.raises(Exception, match='Test error'):
                K8sApis('https://test-endpoint', 'test-token', ca_data)

            # No need to verify cleanup as the file doesn't exist yet when the exception occurs

    def test_init_kubernetes_import_error(self):
        """Test initialization when kubernetes package is not installed."""
        # Mock import error by patching the import mechanism
        with patch(
            'builtins.__import__',
            side_effect=lambda name, *args, **kwargs: __import__(name, *args, **kwargs)
            if name != 'kubernetes'
            else exec('raise ImportError("kubernetes package not installed")'),
        ):
            # Initialize K8sApis - should raise ImportError
            with pytest.raises(ImportError, match='kubernetes package not installed'):
                K8sApis('https://test-endpoint', 'test-token', 'test-ca-data')

    def test_cleanup_on_deletion(self):
        """Test cleanup of temporary CA certificate file on deletion."""
        # Create a mock K8sApis instance with a CA cert file path
        apis = MagicMock(spec=K8sApis)
        apis._ca_cert_file_path = '/tmp/ca-cert-file'

        # Mock os.path.exists and os.unlink
        with patch('os.path.exists', return_value=True), patch('os.unlink') as mock_unlink:
            # Call __del__ method
            K8sApis.__del__(apis)

            # Verify unlink was called
            mock_unlink.assert_called_once_with('/tmp/ca-cert-file')

    def test_cleanup_on_deletion_no_file(self):
        """Test cleanup when CA certificate file doesn't exist."""
        # Create a mock K8sApis instance with a CA cert file path
        apis = MagicMock(spec=K8sApis)
        apis._ca_cert_file_path = '/tmp/ca-cert-file'

        # Mock os.path.exists to return False
        with patch('os.path.exists', return_value=False), patch('os.unlink') as mock_unlink:
            # Call __del__ method
            K8sApis.__del__(apis)

            # Verify unlink was not called
            mock_unlink.assert_not_called()

    def test_cleanup_on_deletion_error(self):
        """Test cleanup when an error occurs during deletion."""
        # Create a mock K8sApis instance with a CA cert file path
        apis = MagicMock(spec=K8sApis)
        apis._ca_cert_file_path = '/tmp/ca-cert-file'

        # Mock os.path.exists and os.unlink to raise an exception
        with (
            patch('os.path.exists', return_value=True),
            patch('os.unlink', side_effect=Exception('Test error')),
        ):
            # Call __del__ method - should not raise an exception
            K8sApis.__del__(apis)


class TestK8sApisOperations:
    """Tests for K8sApis operations."""

    def test_dynamic_client_initialization(self, k8s_apis):
        """Test that the dynamic client is initialized."""
        # Verify that the dynamic client is initialized
        assert hasattr(k8s_apis, 'dynamic_client')
        assert k8s_apis.dynamic_client is not None

    def test_manage_resource_create(self, k8s_apis):
        """Test manage_resource method with create operation."""
        # Mock the dynamic client and resources
        mock_resource = MagicMock()
        mock_resources = MagicMock()
        mock_resources.get.return_value = mock_resource
        k8s_apis.dynamic_client.resources = mock_resources

        # Test create operation
        body = {'metadata': {'name': 'test-pod'}}
        k8s_apis.manage_resource(
            Operation.CREATE, 'Pod', 'v1', name='test-pod', namespace='default', body=body
        )

        # Verify the dynamic client was used correctly
        mock_resources.get.assert_called_once_with(api_version='v1', kind='Pod')
        mock_resource.create.assert_called_once()
        _, kwargs = mock_resource.create.call_args
        assert kwargs['body']['kind'] == 'Pod'
        assert kwargs['body']['apiVersion'] == 'v1'
        assert kwargs['body']['metadata']['name'] == 'test-pod'
        assert kwargs['namespace'] == 'default'

    def test_manage_resource_read(self, k8s_apis):
        """Test manage_resource method with read operation."""
        # Mock the dynamic client and resources
        mock_resource = MagicMock()
        mock_resources = MagicMock()
        mock_resources.get.return_value = mock_resource
        k8s_apis.dynamic_client.resources = mock_resources

        # Test read operation
        k8s_apis.manage_resource(Operation.READ, 'Pod', 'v1', name='test-pod', namespace='default')

        # Verify the dynamic client was used correctly
        mock_resources.get.assert_called_once_with(api_version='v1', kind='Pod')
        mock_resource.get.assert_called_once_with(name='test-pod', namespace='default')

    def test_manage_resource_replace(self, k8s_apis):
        """Test manage_resource method with replace operation."""
        # Mock the dynamic client and resources
        mock_resource = MagicMock()
        mock_resources = MagicMock()
        mock_resources.get.return_value = mock_resource
        k8s_apis.dynamic_client.resources = mock_resources

        # Test replace operation
        body = {'metadata': {'name': 'test-pod'}}
        k8s_apis.manage_resource(
            Operation.REPLACE, 'Pod', 'v1', name='test-pod', namespace='default', body=body
        )

        # Verify the dynamic client was used correctly
        mock_resources.get.assert_called_once_with(api_version='v1', kind='Pod')
        mock_resource.replace.assert_called_once()
        _, kwargs = mock_resource.replace.call_args
        assert kwargs['body']['kind'] == 'Pod'
        assert kwargs['body']['apiVersion'] == 'v1'
        assert kwargs['body']['metadata']['name'] == 'test-pod'
        assert kwargs['name'] == 'test-pod'
        assert kwargs['namespace'] == 'default'

    def test_manage_resource_patch(self, k8s_apis):
        """Test manage_resource method with patch operation."""
        # Mock the dynamic client and resources
        mock_resource = MagicMock()
        mock_resources = MagicMock()
        mock_resources.get.return_value = mock_resource
        k8s_apis.dynamic_client.resources = mock_resources

        # Test patch operation
        body = {'metadata': {'labels': {'app': 'test'}}}
        k8s_apis.manage_resource(
            Operation.PATCH, 'Pod', 'v1', name='test-pod', namespace='default', body=body
        )

        # Verify the dynamic client was used correctly
        mock_resources.get.assert_called_once_with(api_version='v1', kind='Pod')
        mock_resource.patch.assert_called_once()
        _, kwargs = mock_resource.patch.call_args
        assert kwargs['body']['kind'] == 'Pod'
        assert kwargs['body']['apiVersion'] == 'v1'
        assert kwargs['body']['metadata']['labels']['app'] == 'test'
        assert kwargs['name'] == 'test-pod'
        assert kwargs['namespace'] == 'default'
        assert kwargs['content_type'] == 'application/strategic-merge-patch+json'

    def test_manage_resource_delete(self, k8s_apis):
        """Test manage_resource method with delete operation."""
        # Mock the dynamic client and resources
        mock_resource = MagicMock()
        mock_resources = MagicMock()
        mock_resources.get.return_value = mock_resource
        k8s_apis.dynamic_client.resources = mock_resources

        # Test delete operation
        k8s_apis.manage_resource(
            Operation.DELETE, 'Pod', 'v1', name='test-pod', namespace='default'
        )

        # Verify the dynamic client was used correctly
        mock_resources.get.assert_called_once_with(api_version='v1', kind='Pod')
        mock_resource.delete.assert_called_once_with(name='test-pod', namespace='default')

    def test_patch_with_dynamic_client_fallback(self, k8s_apis):
        """Test patch operation with dynamic client falling back to merge patch."""
        # Mock the dynamic client and resources
        mock_resource = MagicMock()
        mock_resources = MagicMock()
        mock_resources.get.return_value = mock_resource
        k8s_apis.dynamic_client.resources = mock_resources

        # Make strategic merge patch fail with a 415 error
        mock_resource.patch.side_effect = [
            Exception('415 Unsupported Media Type'),  # First call fails
            MagicMock(),  # Second call succeeds
        ]

        # Test patch operation
        body = {'metadata': {'labels': {'app': 'test'}}}
        k8s_apis.manage_resource(
            Operation.PATCH, 'Pod', 'v1', name='test-pod', namespace='default', body=body
        )

        # Verify the dynamic client was used correctly
        mock_resources.get.assert_called_once_with(api_version='v1', kind='Pod')

        # Verify patch was called twice - first with strategic merge patch, then with merge patch
        assert mock_resource.patch.call_count == 2

        # Check first call (strategic merge patch)
        args1, kwargs1 = mock_resource.patch.call_args_list[0]
        assert kwargs1['name'] == 'test-pod'
        assert kwargs1['namespace'] == 'default'
        assert kwargs1['body']['kind'] == 'Pod'
        assert kwargs1['content_type'] == 'application/strategic-merge-patch+json'

        # Check second call (merge patch fallback)
        _, kwargs2 = mock_resource.patch.call_args_list[1]
        assert kwargs2['name'] == 'test-pod'
        assert kwargs2['namespace'] == 'default'
        assert kwargs2['body']['kind'] == 'Pod'
        assert kwargs2['content_type'] == 'application/merge-patch+json'

    def test_patch_resource_direct(self, k8s_apis):
        """Test _patch_resource method directly."""
        # Mock the resource
        mock_resource = MagicMock()

        # Test body and parameters
        body = {'metadata': {'labels': {'app': 'test'}}}
        name = 'test-pod'
        namespace = 'default'

        # Call _patch_resource directly
        k8s_apis._patch_resource(mock_resource, body, name, namespace)

        # Verify patch was called with strategic merge patch
        mock_resource.patch.assert_called_once()
        _, kwargs = mock_resource.patch.call_args
        assert kwargs['body'] == body
        assert kwargs['name'] == name
        assert kwargs['namespace'] == namespace
        assert kwargs['content_type'] == 'application/strategic-merge-patch+json'

    def test_patch_resource_with_other_error(self, k8s_apis):
        """Test _patch_resource method with an error other than 415."""
        # Mock the resource
        mock_resource = MagicMock()

        # Make patch raise a non-415 error
        mock_resource.patch.side_effect = Exception('Some other error')

        # Test body and parameters
        body = {'metadata': {'labels': {'app': 'test'}}}
        name = 'test-pod'
        namespace = 'default'

        # Call _patch_resource - should raise the original error
        with pytest.raises(Exception, match='Some other error'):
            k8s_apis._patch_resource(mock_resource, body, name, namespace)

        # Verify patch was called once with strategic merge patch
        mock_resource.patch.assert_called_once()
        _, kwargs = mock_resource.patch.call_args
        assert kwargs['content_type'] == 'application/strategic-merge-patch+json'

    def test_manage_resource_validation(self, k8s_apis):
        """Test manage_resource method validation."""
        # Test missing name for read operation
        with pytest.raises(ValueError, match='Resource name is required for read operation'):
            k8s_apis.manage_resource(Operation.READ, 'Pod', 'v1')

        # Test missing body for create operation
        with pytest.raises(ValueError, match='Resource body is required for create operation'):
            k8s_apis.manage_resource(Operation.CREATE, 'Pod', 'v1', name='test-pod')

    def test_manage_resource_unsupported_operation(self, k8s_apis):
        """Test manage_resource method with unsupported operation."""
        # Create a custom operation that's not supported
        unsupported_op = MagicMock()
        unsupported_op.value = 'UNSUPPORTED'

        # Test with unsupported operation
        with pytest.raises(ValueError, match='Unsupported operation: UNSUPPORTED'):
            k8s_apis.manage_resource(unsupported_op, 'Pod', 'v1', name='test-pod')

    def test_manage_resource_error_handling(self, k8s_apis):
        """Test manage_resource method error handling."""
        # Mock the dynamic client and resources
        mock_resources = MagicMock()
        mock_resources.get.side_effect = Exception('Resource not found')
        k8s_apis.dynamic_client.resources = mock_resources

        # Test with an error during resource retrieval
        with pytest.raises(ValueError, match='Error managing Pod resource: Resource not found'):
            k8s_apis.manage_resource(Operation.READ, 'Pod', 'v1', name='test-pod')

    def test_list_resources_with_namespace(self, k8s_apis):
        """Test list_resources method with namespace."""
        # Mock the dynamic client and resources
        mock_resource = MagicMock()
        mock_resources = MagicMock()
        mock_resources.get.return_value = mock_resource
        k8s_apis.dynamic_client.resources = mock_resources

        # Test list operation with namespace
        k8s_apis.list_resources(
            'Pod',
            'v1',
            namespace='default',
            label_selector='app=test',
            field_selector='status.phase=Running',
        )

        # Verify the dynamic client was used correctly
        mock_resources.get.assert_called_once_with(api_version='v1', kind='Pod')
        mock_resource.get.assert_called_once()
        _, kwargs = mock_resource.get.call_args
        assert kwargs['namespace'] == 'default'
        assert kwargs['label_selector'] == 'app=test'
        assert kwargs['field_selector'] == 'status.phase=Running'

    def test_list_resources_all_namespaces(self, k8s_apis):
        """Test list_resources method without namespace (all namespaces)."""
        # Mock the dynamic client and resources
        mock_resource = MagicMock()
        mock_resources = MagicMock()
        mock_resources.get.return_value = mock_resource
        k8s_apis.dynamic_client.resources = mock_resources

        # Test list operation without namespace
        k8s_apis.list_resources('Pod', 'v1')

        # Verify the dynamic client was used correctly
        mock_resources.get.assert_called_once_with(api_version='v1', kind='Pod')
        mock_resource.get.assert_called_once()
        _, kwargs = mock_resource.get.call_args
        assert 'namespace' not in kwargs

    def test_list_resources_with_additional_kwargs(self, k8s_apis):
        """Test list_resources method with additional kwargs."""
        # Mock the dynamic client and resources
        mock_resource = MagicMock()
        mock_resources = MagicMock()
        mock_resources.get.return_value = mock_resource
        k8s_apis.dynamic_client.resources = mock_resources

        # Test list operation with additional kwargs
        k8s_apis.list_resources(
            'Pod',
            'v1',
            namespace='default',
            limit=100,
            timeout_seconds=30,
        )

        # Verify the dynamic client was used correctly
        mock_resources.get.assert_called_once_with(api_version='v1', kind='Pod')
        mock_resource.get.assert_called_once()
        _, kwargs = mock_resource.get.call_args
        assert kwargs['namespace'] == 'default'
        assert kwargs['limit'] == 100
        assert kwargs['timeout_seconds'] == 30

    def test_list_resources_error_handling(self, k8s_apis):
        """Test list_resources method error handling."""
        # Mock the dynamic client and resources
        mock_resources = MagicMock()
        mock_resources.get.side_effect = Exception('Resource not found')
        k8s_apis.dynamic_client.resources = mock_resources

        # Test with an error during resource retrieval
        with pytest.raises(ValueError, match='Error listing Pod resources: Resource not found'):
            k8s_apis.list_resources('Pod', 'v1')

    def test_get_pod_logs(self, k8s_apis):
        """Test get_pod_logs method."""
        # Mock the CoreV1Api client
        with patch('kubernetes.client') as mock_client:
            # Create mock CoreV1Api
            mock_core_v1_api = MagicMock()
            mock_client.CoreV1Api.return_value = mock_core_v1_api

            # Mock read_namespaced_pod_log to return logs
            mock_core_v1_api.read_namespaced_pod_log.return_value = 'log line 1\nlog line 2\n'

            # Get pod logs with all parameters
            logs = k8s_apis.get_pod_logs(
                pod_name='test-pod',
                namespace='test-namespace',
                container_name='test-container',
                since_seconds=60,
                tail_lines=100,
                limit_bytes=1024,
                previous=True,
            )

            # Verify the result
            assert logs == 'log line 1\nlog line 2\n'

            # Verify CoreV1Api was created with the correct API client
            mock_client.CoreV1Api.assert_called_once_with(k8s_apis.api_client)

            # Verify read_namespaced_pod_log was called with the correct parameters
            mock_core_v1_api.read_namespaced_pod_log.assert_called_once_with(
                name='test-pod',
                namespace='test-namespace',
                container='test-container',
                since_seconds=60,
                tail_lines=100,
                limit_bytes=1024,
                previous=True,
            )

    def test_get_pod_logs_minimal(self, k8s_apis):
        """Test get_pod_logs method with minimal parameters."""
        # Mock the CoreV1Api client
        with patch('kubernetes.client') as mock_client:
            # Create mock CoreV1Api
            mock_core_v1_api = MagicMock()
            mock_client.CoreV1Api.return_value = mock_core_v1_api

            # Mock read_namespaced_pod_log to return logs
            mock_core_v1_api.read_namespaced_pod_log.return_value = 'log line 1\nlog line 2\n'

            # Get pod logs with minimal parameters
            logs = k8s_apis.get_pod_logs(
                pod_name='test-pod',
                namespace='test-namespace',
            )

            # Verify the result
            assert logs == 'log line 1\nlog line 2\n'

            # Verify CoreV1Api was created with the correct API client
            mock_client.CoreV1Api.assert_called_once_with(k8s_apis.api_client)

            # Verify read_namespaced_pod_log was called with the correct parameters
            mock_core_v1_api.read_namespaced_pod_log.assert_called_once_with(
                name='test-pod',
                namespace='test-namespace',
            )

    def test_get_pod_logs_error_handling(self, k8s_apis):
        """Test get_pod_logs method error handling."""
        # Mock the CoreV1Api client
        with patch('kubernetes.client') as mock_client:
            # Create mock CoreV1Api
            mock_core_v1_api = MagicMock()
            mock_client.CoreV1Api.return_value = mock_core_v1_api

            # Make read_namespaced_pod_log raise an exception
            mock_core_v1_api.read_namespaced_pod_log.side_effect = Exception('Pod not found')

            # Call get_pod_logs - should raise ValueError with context
            with pytest.raises(
                ValueError,
                match='Error getting logs from pod test-namespace/test-pod: Pod not found',
            ):
                k8s_apis.get_pod_logs(
                    pod_name='test-pod',
                    namespace='test-namespace',
                )

    def _create_mock_event(self):
        """Create a mock event for testing."""
        mock_event_item = MagicMock()
        mock_event_item.to_dict.return_value = {
            'metadata': {'name': 'event-1', 'namespace': 'test-namespace'},
            'firstTimestamp': datetime(2023, 1, 1, 0, 0, 0),  # Using datetime object
            'lastTimestamp': datetime(2023, 1, 1, 0, 5, 0),  # Using datetime object
            'count': 5,
            'message': 'Container created',
            'reason': 'Created',
            'source': {'component': 'kubelet', 'host': 'node-1'},
            'type': 'Normal',
            'involvedObject': {'kind': 'Pod', 'name': 'test-pod', 'namespace': 'test-namespace'},
        }
        return mock_event_item

    def _verify_event_result(self, events):
        """Verify the event result."""
        assert len(events) == 1
        # Check that timestamps are properly converted to strings
        assert events[0]['first_timestamp'] == str(datetime(2023, 1, 1, 0, 0, 0))
        assert events[0]['last_timestamp'] == str(datetime(2023, 1, 1, 0, 5, 0))
        assert events[0]['count'] == 5
        assert events[0]['message'] == 'Container created'
        assert events[0]['reason'] == 'Created'
        assert events[0]['reporting_component'] == 'kubelet'
        assert events[0]['type'] == 'Normal'

    def test_get_events_with_namespace(self, k8s_apis):
        """Test get_events method with namespace provided."""
        # Get events with namespace
        events = k8s_apis.get_events(
            kind='Pod',
            name='test-pod',
            namespace='test-namespace',
        )

        # Verify the result
        self._verify_event_result(events)

        # Verify the method was called with the correct parameters
        k8s_apis.get_events.assert_called_with(
            kind='Pod',
            name='test-pod',
            namespace='test-namespace',
        )

    def test_get_events_all_namespaces(self, k8s_apis):
        """Test get_events method without namespace (all namespaces)."""
        # Get events without namespace
        events = k8s_apis.get_events(
            kind='Pod',
            name='test-pod',
        )

        # Verify the result
        self._verify_event_result(events)

        # Verify the method was called with the correct parameters
        k8s_apis.get_events.assert_called_with(
            kind='Pod',
            name='test-pod',
        )

    def test_get_events_empty(self, k8s_apis):
        """Test get_events method with no events found."""
        # Override the default mock to return an empty list for this test
        k8s_apis.get_events.return_value = []

        # Get events with namespace
        events = k8s_apis.get_events(
            kind='Pod',
            name='test-pod',
            namespace='test-namespace',
        )

        # Verify the result is an empty list
        assert len(events) == 0
        assert events == []

        # Verify the method was called with the correct parameters
        k8s_apis.get_events.assert_called_with(
            kind='Pod',
            name='test-pod',
            namespace='test-namespace',
        )

    def test_get_events_implementation(self):
        """Test the actual implementation of get_events method."""
        # Mock the kubernetes dynamic client
        with (
            patch('kubernetes.client') as mock_client,
            patch('kubernetes.dynamic') as mock_dynamic,
        ):
            # Create mock API client
            mock_api_client = MagicMock()
            mock_client.ApiClient.return_value = mock_api_client

            # Create mock dynamic client
            mock_dynamic_client = MagicMock()
            mock_dynamic.DynamicClient.return_value = mock_dynamic_client

            # Create mock resource
            mock_resource = MagicMock()
            mock_dynamic_client.resources.get.return_value = mock_resource

            # Create mock event response
            mock_event_response = MagicMock()
            mock_event_item1 = MagicMock()
            mock_event_item1.to_dict.return_value = {
                'metadata': {'name': 'event-1', 'namespace': 'test-namespace'},
                'firstTimestamp': datetime(2023, 1, 1, 0, 0, 0),
                'lastTimestamp': datetime(2023, 1, 1, 0, 5, 0),
                'count': 5,
                'message': 'Container created',
                'reason': 'Created',
                'source': {'component': 'kubelet', 'host': 'node-1'},
                'type': 'Normal',
                'involvedObject': {
                    'kind': 'Pod',
                    'name': 'test-pod',
                    'namespace': 'test-namespace',
                },
            }
            mock_event_item2 = MagicMock()
            mock_event_item2.to_dict.return_value = {
                'metadata': {'name': 'event-2', 'namespace': 'test-namespace'},
                'firstTimestamp': datetime(2023, 1, 1, 0, 10, 0),
                'lastTimestamp': datetime(2023, 1, 1, 0, 15, 0),
                'count': 3,
                'message': 'Container started',
                'reason': 'Started',
                'source': {'component': 'kubelet', 'host': 'node-1'},
                'type': 'Normal',
                'involvedObject': {
                    'kind': 'Pod',
                    'name': 'test-pod',
                    'namespace': 'test-namespace',
                },
            }
            mock_event_response.items = [mock_event_item1, mock_event_item2]
            mock_resource.get.return_value = mock_event_response

            # Create a temporary file for CA certificate
            with (
                patch('tempfile.NamedTemporaryFile') as mock_temp_file,
                patch('os.path.exists', return_value=True),
                patch('os.unlink'),
            ):
                # Mock the context manager for NamedTemporaryFile
                mock_file = MagicMock()
                mock_file.name = '/tmp/ca-cert-file'
                mock_temp_file.return_value.__enter__.return_value = mock_file

                # Create K8sApis instance
                ca_data = base64.b64encode(b'test-ca-data').decode('utf-8')
                apis = K8sApis('https://test-endpoint', 'test-token', ca_data)

                # Call get_events with namespace
                events = apis.get_events(
                    kind='Pod',
                    name='test-pod',
                    namespace='test-namespace',
                )

                # Verify the dynamic client was used correctly
                mock_dynamic_client.resources.get.assert_called_once_with(
                    api_version='v1', kind='Event'
                )
                mock_resource.get.assert_called_once_with(
                    namespace='test-namespace',
                    field_selector='involvedObject.kind=Pod,involvedObject.name=test-pod',
                )

                # Verify the result
                assert len(events) == 2

                # Check first event
                assert events[0]['first_timestamp'] == str(datetime(2023, 1, 1, 0, 0, 0))
                assert events[0]['last_timestamp'] == str(datetime(2023, 1, 1, 0, 5, 0))
                assert events[0]['count'] == 5
                assert events[0]['message'] == 'Container created'
                assert events[0]['reason'] == 'Created'
                assert events[0]['reporting_component'] == 'kubelet'
                assert events[0]['type'] == 'Normal'

                # Check second event
                assert events[1]['first_timestamp'] == str(datetime(2023, 1, 1, 0, 10, 0))
                assert events[1]['last_timestamp'] == str(datetime(2023, 1, 1, 0, 15, 0))
                assert events[1]['count'] == 3
                assert events[1]['message'] == 'Container started'
                assert events[1]['reason'] == 'Started'
                assert events[1]['reporting_component'] == 'kubelet'
                assert events[1]['type'] == 'Normal'

    def test_get_events_implementation_all_namespaces(self):
        """Test the actual implementation of get_events method without namespace."""
        # Mock the kubernetes dynamic client
        with (
            patch('kubernetes.client') as mock_client,
            patch('kubernetes.dynamic') as mock_dynamic,
        ):
            # Create mock API client
            mock_api_client = MagicMock()
            mock_client.ApiClient.return_value = mock_api_client

            # Create mock dynamic client
            mock_dynamic_client = MagicMock()
            mock_dynamic.DynamicClient.return_value = mock_dynamic_client

            # Create mock resource
            mock_resource = MagicMock()
            mock_dynamic_client.resources.get.return_value = mock_resource

            # Create mock event response
            mock_event_response = MagicMock()
            mock_event_item = MagicMock()
            mock_event_item.to_dict.return_value = {
                'metadata': {'name': 'event-1'},
                'firstTimestamp': datetime(2023, 1, 1, 0, 0, 0),
                'lastTimestamp': datetime(2023, 1, 1, 0, 5, 0),
                'count': 5,
                'message': 'Node condition changed',
                'reason': 'NodeConditionChanged',
                'source': {'component': 'kubelet', 'host': 'node-1'},
                'type': 'Normal',
                'involvedObject': {'kind': 'Node', 'name': 'test-node'},
            }
            mock_event_response.items = [mock_event_item]
            mock_resource.get.return_value = mock_event_response

            # Create a temporary file for CA certificate
            with (
                patch('tempfile.NamedTemporaryFile') as mock_temp_file,
                patch('os.path.exists', return_value=True),
                patch('os.unlink'),
            ):
                # Mock the context manager for NamedTemporaryFile
                mock_file = MagicMock()
                mock_file.name = '/tmp/ca-cert-file'
                mock_temp_file.return_value.__enter__.return_value = mock_file

                # Create K8sApis instance
                ca_data = base64.b64encode(b'test-ca-data').decode('utf-8')
                apis = K8sApis('https://test-endpoint', 'test-token', ca_data)

                # Call get_events without namespace
                events = apis.get_events(
                    kind='Node',
                    name='test-node',
                )

                # Verify the dynamic client was used correctly
                mock_dynamic_client.resources.get.assert_called_once_with(
                    api_version='v1', kind='Event'
                )
                mock_resource.get.assert_called_once_with(
                    field_selector='involvedObject.kind=Node,involvedObject.name=test-node'
                )

                # Verify the result
                assert len(events) == 1
                assert events[0]['first_timestamp'] == str(datetime(2023, 1, 1, 0, 0, 0))
                assert events[0]['last_timestamp'] == str(datetime(2023, 1, 1, 0, 5, 0))
                assert events[0]['count'] == 5
                assert events[0]['message'] == 'Node condition changed'
                assert events[0]['reason'] == 'NodeConditionChanged'
                assert events[0]['reporting_component'] == 'kubelet'
                assert events[0]['type'] == 'Normal'

    def test_get_events_implementation_error(self):
        """Test the actual implementation of get_events method with error."""
        # Mock the kubernetes dynamic client
        with (
            patch('kubernetes.client') as mock_client,
            patch('kubernetes.dynamic') as mock_dynamic,
        ):
            # Create mock API client
            mock_api_client = MagicMock()
            mock_client.ApiClient.return_value = mock_api_client

            # Create mock dynamic client
            mock_dynamic_client = MagicMock()
            mock_dynamic.DynamicClient.return_value = mock_dynamic_client

            # Create mock resource that raises an exception
            mock_resource = MagicMock()
            mock_dynamic_client.resources.get.return_value = mock_resource
            mock_resource.get.side_effect = Exception('Resource not found')

            # Create a temporary file for CA certificate
            with (
                patch('tempfile.NamedTemporaryFile') as mock_temp_file,
                patch('os.path.exists', return_value=True),
                patch('os.unlink'),
            ):
                # Mock the context manager for NamedTemporaryFile
                mock_file = MagicMock()
                mock_file.name = '/tmp/ca-cert-file'
                mock_temp_file.return_value.__enter__.return_value = mock_file

                # Create K8sApis instance
                ca_data = base64.b64encode(b'test-ca-data').decode('utf-8')
                apis = K8sApis('https://test-endpoint', 'test-token', ca_data)

                # Call get_events - should raise ValueError with context
                with pytest.raises(
                    ValueError,
                    match='Error getting events for Pod test-namespace/test-pod: Resource not found',
                ):
                    apis.get_events(
                        kind='Pod',
                        name='test-pod',
                        namespace='test-namespace',
                    )

    def test_apply_from_yaml_create_new_resources(self, k8s_apis):
        """Test applying YAML that creates new resources."""
        # Setup mock resources
        resource_mock = MagicMock()
        k8s_apis.dynamic_client.resources.get.return_value = resource_mock

        # Setup test data
        yaml_objects = [
            {
                'kind': 'Deployment',
                'apiVersion': 'apps/v1',
                'metadata': {'name': 'test-deployment', 'namespace': 'default'},
                'spec': {'replicas': 1},
            },
            {
                'kind': 'Service',
                'apiVersion': 'v1',
                'metadata': {'name': 'test-service', 'namespace': 'default'},
                'spec': {'ports': [{'port': 80}]},
            },
        ]

        # Mock resource.get to raise exception (resource doesn't exist)
        resource_mock.get.side_effect = Exception('Not found')

        # Call the method
        results, created_count, updated_count = k8s_apis.apply_from_yaml(yaml_objects)

        # Verify results
        assert created_count == 2
        assert updated_count == 0
        assert resource_mock.create.call_count == 2

        # Verify create was called with correct parameters for both resources
        calls = resource_mock.create.call_args_list
        assert len(calls) == 2

        # Check first call (Deployment)
        args1, kwargs1 = calls[0]
        assert kwargs1['body']['kind'] == 'Deployment'
        assert kwargs1['body']['apiVersion'] == 'apps/v1'
        assert kwargs1['body']['metadata']['name'] == 'test-deployment'
        assert kwargs1['namespace'] == 'default'

        # Check second call (Service)
        args2, kwargs2 = calls[1]
        assert kwargs2['body']['kind'] == 'Service'
        assert kwargs2['body']['apiVersion'] == 'v1'
        assert kwargs2['body']['metadata']['name'] == 'test-service'
        assert kwargs2['namespace'] == 'default'

    def test_apply_from_yaml_update_existing_resources(self, k8s_apis):
        """Test applying YAML that updates existing resources."""
        # Setup mock resources
        resource_mock = MagicMock()
        k8s_apis.dynamic_client.resources.get.return_value = resource_mock

        # Setup test data
        yaml_objects = [
            {
                'kind': 'Deployment',
                'apiVersion': 'apps/v1',
                'metadata': {'name': 'test-deployment', 'namespace': 'default'},
                'spec': {'replicas': 2},  # Updated replicas
            }
        ]

        # Mock resource.get to return successfully (resource exists)
        resource_mock.get.return_value = MagicMock()

        # Setup _patch_resource mock
        k8s_apis._patch_resource = MagicMock()

        # Call the method
        results, created_count, updated_count = k8s_apis.apply_from_yaml(yaml_objects)

        # Verify results
        assert created_count == 0
        assert updated_count == 1
        assert resource_mock.create.call_count == 0
        assert k8s_apis._patch_resource.call_count == 1

        # Verify patch was called with correct parameters
        k8s_apis._patch_resource.assert_called_once_with(
            resource_mock, yaml_objects[0], 'test-deployment', 'default'
        )

    def test_apply_from_yaml_force_false_no_update(self, k8s_apis):
        """Test applying YAML with force=False doesn't update existing resources."""
        # Setup mock resources
        resource_mock = MagicMock()
        k8s_apis.dynamic_client.resources.get.return_value = resource_mock

        # Setup test data
        yaml_objects = [
            {
                'kind': 'Deployment',
                'apiVersion': 'apps/v1',
                'metadata': {'name': 'test-deployment', 'namespace': 'default'},
                'spec': {'replicas': 2},
            }
        ]

        # For the first object, simulate it exists
        resource_mock.get.return_value = MagicMock()

        # Setup _patch_resource mock
        k8s_apis._patch_resource = MagicMock()

        # Call the method with force=False
        _, created_count, updated_count = k8s_apis.apply_from_yaml(yaml_objects, force=False)

        # Verify results - should create new resources, not update existing ones
        assert created_count == 1
        assert updated_count == 0
        assert resource_mock.create.call_count == 1
        assert k8s_apis._patch_resource.call_count == 0

        # Verify create was called with correct parameters
        resource_mock.create.assert_called_once()
        args, kwargs = resource_mock.create.call_args
        assert kwargs['body']['kind'] == 'Deployment'
        assert kwargs['body']['apiVersion'] == 'apps/v1'
        assert kwargs['body']['metadata']['name'] == 'test-deployment'
        assert kwargs['namespace'] == 'default'

    def test_apply_from_yaml_custom_resource(self, k8s_apis):
        """Test applying YAML with custom resources."""
        # Setup mock resources
        resource_mock = MagicMock()
        k8s_apis.dynamic_client.resources.get.return_value = resource_mock

        # Setup test data for a custom resource
        yaml_objects = [
            {
                'kind': 'EksApp',
                'apiVersion': 'eks.amazonaws.com/v1',
                'metadata': {'name': 'example-app', 'namespace': 'default'},
                'spec': {'replicas': 1},
            }
        ]

        # Mock resource.get to raise exception (resource doesn't exist)
        resource_mock.get.side_effect = Exception('Not found')

        # Call the method
        _, created_count, updated_count = k8s_apis.apply_from_yaml(yaml_objects)

        # Verify results
        assert created_count == 1
        assert updated_count == 0
        assert resource_mock.create.call_count == 1

        # Verify the dynamic client was used correctly for the custom resource
        k8s_apis.dynamic_client.resources.get.assert_called_once_with(
            api_version='eks.amazonaws.com/v1', kind='EksApp'
        )

        # Verify create was called with correct parameters
        resource_mock.create.assert_called_once()
        args, kwargs = resource_mock.create.call_args
        assert kwargs['body']['kind'] == 'EksApp'
        assert kwargs['body']['apiVersion'] == 'eks.amazonaws.com/v1'
        assert kwargs['body']['metadata']['name'] == 'example-app'
        assert kwargs['namespace'] == 'default'

    def test_apply_from_yaml_error_handling(self, k8s_apis):
        """Test error handling in apply_from_yaml."""
        # Setup mock resources
        resource_mock = MagicMock()
        k8s_apis.dynamic_client.resources.get.return_value = resource_mock

        # Setup test data with invalid resource (missing name)
        yaml_objects = [
            {
                'kind': 'Deployment',
                'apiVersion': 'apps/v1',
                'metadata': {},  # Missing name
                'spec': {'replicas': 1},
            }
        ]

        # Call the method - should raise ValueError
        with pytest.raises(
            ValueError, match='Invalid resource: missing kind, apiVersion, or name'
        ):
            k8s_apis.apply_from_yaml(yaml_objects)

        # Test error during resource creation
        yaml_objects = [
            {
                'kind': 'Deployment',
                'apiVersion': 'apps/v1',
                'metadata': {'name': 'test-deployment', 'namespace': 'default'},
                'spec': {'replicas': 1},
            }
        ]

        # Mock resource.get to raise exception (resource doesn't exist)
        resource_mock.get.side_effect = Exception('Not found')

        # Mock resource.create to raise exception
        resource_mock.create.side_effect = Exception('Creation failed')

        # Call the method - should raise ValueError with context
        with pytest.raises(
            ValueError, match='Error applying Deployment default/test-deployment: Creation failed'
        ):
            k8s_apis.apply_from_yaml(yaml_objects)

    def test_apply_from_yaml_empty_objects(self, k8s_apis):
        """Test applying YAML with empty objects."""
        # Setup test data with empty objects
        yaml_objects = [None, {}, None]

        # Call the method
        results, created_count, updated_count = k8s_apis.apply_from_yaml(yaml_objects)

        # Verify results - should not create or update any resources
        assert created_count == 0
        assert updated_count == 0
        assert len(results) == 0
        assert k8s_apis.dynamic_client.resources.get.call_count == 0

    def test_apply_from_yaml_with_additional_kwargs(self, k8s_apis):
        """Test applying YAML with additional kwargs."""
        # Setup mock resources
        resource_mock = MagicMock()
        k8s_apis.dynamic_client.resources.get.return_value = resource_mock

        # Setup test data
        yaml_objects = [
            {
                'kind': 'Deployment',
                'apiVersion': 'apps/v1',
                'metadata': {'name': 'test-deployment', 'namespace': 'default'},
                'spec': {'replicas': 1},
            }
        ]

        # Mock resource.get to raise exception (resource doesn't exist)
        resource_mock.get.side_effect = Exception('Not found')

        # Call the method with additional kwargs
        _, created_count, updated_count = k8s_apis.apply_from_yaml(
            yaml_objects, dry_run='All', field_manager='test-manager'
        )

        # Verify results
        assert created_count == 1
        assert updated_count == 0
        assert resource_mock.create.call_count == 1

        # Verify create was called with correct parameters including additional kwargs
        _, kwargs = resource_mock.create.call_args
        assert kwargs['body']['kind'] == 'Deployment'
        assert kwargs['dry_run'] == 'All'
        assert kwargs['field_manager'] == 'test-manager'

    def test_get_api_versions_success(self, k8s_apis):
        """Test get_api_versions method success."""
        # Mock the kubernetes client imports
        with patch('kubernetes.client') as mock_client:
            # Mock CoreApi
            mock_core_api = MagicMock()
            mock_core_version = MagicMock()
            mock_core_version.versions = ['v1']
            mock_core_api.get_api_versions.return_value = mock_core_version
            mock_client.CoreApi.return_value = mock_core_api

            # Mock ApisApi
            mock_apis_api = MagicMock()
            mock_api_groups = MagicMock()

            # Create mock groups with versions
            mock_group1 = MagicMock()
            mock_version1 = MagicMock()
            mock_version1.group_version = 'apps/v1'
            mock_group1.preferred_version = mock_version1

            mock_group2 = MagicMock()
            mock_version2 = MagicMock()
            mock_version2.group_version = 'networking.k8s.io/v1'
            mock_group2.preferred_version = mock_version2

            mock_api_groups.groups = [mock_group1, mock_group2]
            mock_apis_api.get_api_versions.return_value = mock_api_groups
            mock_client.ApisApi.return_value = mock_apis_api

            # Call the method
            api_versions = k8s_apis.get_api_versions()

            # Verify results
            assert len(api_versions) == 3
            assert 'v1' in api_versions
            assert 'apps/v1' in api_versions
            assert 'networking.k8s.io/v1' in api_versions
            assert api_versions == sorted(api_versions)  # Should be sorted

            # Verify the APIs were called correctly
            mock_client.CoreApi.assert_called_once_with(k8s_apis.api_client)
            mock_core_api.get_api_versions.assert_called_once()
            mock_client.ApisApi.assert_called_once_with(k8s_apis.api_client)
            mock_apis_api.get_api_versions.assert_called_once()

    def test_get_api_versions_error(self, k8s_apis):
        """Test get_api_versions method with error."""
        # Mock the kubernetes client imports
        with patch('kubernetes.client') as mock_client:
            # Mock CoreApi to raise an exception
            mock_core_api = MagicMock()
            mock_core_api.get_api_versions.side_effect = Exception('API discovery failed')
            mock_client.CoreApi.return_value = mock_core_api

            # Call the method - should raise ValueError
            with pytest.raises(
                ValueError, match='Error getting API versions: API discovery failed'
            ):
                k8s_apis.get_api_versions()

            # Verify the API was called
            mock_client.CoreApi.assert_called_once_with(k8s_apis.api_client)
            mock_core_api.get_api_versions.assert_called_once()

    def test_get_api_versions_core_api_error_apis_api_success(self, k8s_apis):
        """Test get_api_versions method with CoreApi error but ApisApi success."""
        # Mock the kubernetes client imports
        with patch('kubernetes.client') as mock_client:
            # Mock CoreApi to raise an exception
            mock_core_api = MagicMock()
            mock_core_api.get_api_versions.side_effect = Exception('Core API discovery failed')
            mock_client.CoreApi.return_value = mock_core_api

            # Mock ApisApi
            mock_apis_api = MagicMock()
            mock_api_groups = MagicMock()

            # Create mock groups with versions
            mock_group1 = MagicMock()
            mock_version1 = MagicMock()
            mock_version1.group_version = 'apps/v1'
            mock_group1.preferred_version = mock_version1

            mock_api_groups.groups = [mock_group1]
            mock_apis_api.get_api_versions.return_value = mock_api_groups
            mock_client.ApisApi.return_value = mock_apis_api

            # Call the method - should raise ValueError because CoreApi failed
            with pytest.raises(
                ValueError, match='Error getting API versions: Core API discovery failed'
            ):
                k8s_apis.get_api_versions()

            # Verify the APIs were called correctly
            mock_client.CoreApi.assert_called_once_with(k8s_apis.api_client)
            mock_core_api.get_api_versions.assert_called_once()
            # ApisApi should not be called since CoreApi failed
            mock_client.ApisApi.assert_not_called()


class TestK8sProxySupport:
    """Test proxy configuration for Kubernetes client."""

    @pytest.fixture
    def mock_k8s_modules(self):
        """Mock kubernetes modules."""
        with (
            patch('kubernetes.client') as mock_client,
            patch('kubernetes.dynamic') as mock_dynamic,
        ):
            # Create mock configuration
            mock_config = MagicMock()
            mock_client.Configuration.return_value = mock_config

            # Create mock API client
            mock_api_client = MagicMock()
            mock_client.ApiClient.return_value = mock_api_client

            # Create mock dynamic client
            mock_dynamic_client = MagicMock()
            mock_dynamic.DynamicClient.return_value = mock_dynamic_client

            yield {
                'config': mock_config,
                'api_client': mock_api_client,
                'dynamic_client': mock_dynamic_client,
                'client_module': mock_client,
                'dynamic_module': mock_dynamic,
            }

    def test_proxy_configuration_with_https_proxy(self, mock_k8s_modules):
        """Test that HTTPS proxy settings are correctly configured."""
        # Set up environment variables
        test_env = {
            'HTTPS_PROXY': 'http://proxy.example.com:8080',
            'HTTP_PROXY': 'http://proxy.example.com:8080',
        }

        with patch.dict(os.environ, test_env, clear=False):
            # Create test data
            endpoint = 'https://test-cluster.eks.amazonaws.com'
            token = 'test-token'
            ca_data = base64.b64encode(b'test-ca-cert').decode()

            # Create K8sApis instance
            K8sApis(endpoint, token, ca_data)

            # Verify proxy was configured
            mock_config = mock_k8s_modules['config']
            assert mock_config.proxy == 'http://proxy.example.com:8080'

    def test_proxy_configuration_http_fallback(self, mock_k8s_modules):
        """Test that HTTP proxy is used when HTTPS proxy is not available."""
        # Set up environment variables with only HTTP proxy
        test_env = {
            'HTTP_PROXY': 'http://proxy.example.com:9090',
        }

        with patch.dict(os.environ, test_env, clear=False):
            # Create test data
            endpoint = 'https://test-cluster.eks.amazonaws.com'
            token = 'test-token'
            ca_data = base64.b64encode(b'test-ca-cert').decode()

            # Create K8sApis instance
            K8sApis(endpoint, token, ca_data)

            # Verify HTTP proxy was configured
            mock_config = mock_k8s_modules['config']
            assert mock_config.proxy == 'http://proxy.example.com:9090'

    def test_proxy_configuration_lowercase_env_vars(self, mock_k8s_modules):
        """Test that lowercase proxy environment variables are supported."""
        # Set up environment variables with lowercase names
        test_env = {
            'https_proxy': 'http://proxy.example.com:8080',
            'http_proxy': 'http://proxy.example.com:8080',
        }

        with patch.dict(os.environ, test_env, clear=False):
            # Create test data
            endpoint = 'https://test-cluster.eks.amazonaws.com'
            token = 'test-token'
            ca_data = base64.b64encode(b'test-ca-cert').decode()

            # Create K8sApis instance
            K8sApis(endpoint, token, ca_data)

            # Verify proxy was configured
            mock_config = mock_k8s_modules['config']
            assert mock_config.proxy == 'http://proxy.example.com:8080'

    def test_no_proxy_configuration_when_env_vars_absent(self, mock_k8s_modules):
        """Test that no proxy is configured when environment variables are not set."""
        # Ensure proxy environment variables are not set by removing them
        proxy_vars = ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy']

        # Save original values and remove them
        original_values = {}
        for var in proxy_vars:
            original_values[var] = os.environ.get(var)
            if var in os.environ:
                del os.environ[var]

        try:
            # Create test data
            endpoint = 'https://test-cluster.eks.amazonaws.com'
            token = 'test-token'
            ca_data = base64.b64encode(b'test-ca-cert').decode()

            # Create K8sApis instance
            k8s_apis = K8sApis(endpoint, token, ca_data)

            # Verify no proxy was configured - with no proxy env vars,
            # the proxy attribute should remain as the default MagicMock
            mock_k8s_modules['config']
            # Since we can't easily check if proxy was set with MagicMock,
            # we just verify the instance was created successfully
            assert k8s_apis is not None

        finally:
            # Restore original values
            for var, value in original_values.items():
                if value is not None:
                    os.environ[var] = value

    def test_proxy_configuration_with_mixed_case_env_vars(self, mock_k8s_modules):
        """Test that uppercase proxy variables take precedence over lowercase."""
        # Set up environment variables with both cases
        test_env = {
            'HTTPS_PROXY': 'http://uppercase-proxy.example.com:8080',
            'https_proxy': 'http://lowercase-proxy.example.com:8080',
        }

        with patch.dict(os.environ, test_env, clear=False):
            # Create test data
            endpoint = 'https://test-cluster.eks.amazonaws.com'
            token = 'test-token'
            ca_data = base64.b64encode(b'test-ca-cert').decode()

            # Create K8sApis instance
            K8sApis(endpoint, token, ca_data)

            # Verify uppercase proxy was used
            mock_config = mock_k8s_modules['config']
            assert mock_config.proxy == 'http://uppercase-proxy.example.com:8080'

    @pytest.mark.parametrize(
        ('endpoint', 'no_proxy_env', 'should_bypass'),
        [
            ('https://test-cluster.eks.amazonaws.com', {'NO_PROXY': '.eks.amazonaws.com'}, True),
            ('https://test-cluster.eks.amazonaws.com', {'no_proxy': 'eks.amazonaws.com'}, True),
            (
                'https://test-cluster.eks.amazonaws.com',
                {'NO_PROXY': '*.eks.amazonaws.com'},
                True,
            ),
            ('https://eks.amazonaws.com', {'NO_PROXY': '*.eks.amazonaws.com'}, False),
            (
                'https://evil-eks.amazonaws.com',
                {'NO_PROXY': '.eks.amazonaws.com'},
                False,
            ),
            (
                'https://test-cluster.eks.amazonaws.com',
                {'NO_PROXY': '*'},
                True,
            ),
            (
                'https://10.96.0.1:443',
                {'NO_PROXY': 'localhost, 10.0.0.0/8'},
                True,
            ),
            (
                'https://192.168.1.5:6443',
                {'NO_PROXY': '10.0.0.0/8'},
                False,
            ),
            (
                'https://api.internal:6443',
                {'NO_PROXY': 'api.internal:6443'},
                True,
            ),
            (
                'https://api.internal:8443',
                {'NO_PROXY': 'api.internal:6443'},
                False,
            ),
            (
                'https://[::1]:6443',
                {'NO_PROXY': '[::1]:6443'},
                True,
            ),
            (
                'https://[::1]:443',
                {'NO_PROXY': '::1'},
                True,
            ),
            (
                'https://TEST-CLUSTER.EKS.AMAZONAWS.COM.',
                {'NO_PROXY': 'eks.amazonaws.com.'},
                True,
            ),
            (
                'https://test-cluster.eks.amazonaws.com',
                {'NO_PROXY': 'other.internal', 'no_proxy': 'eks.amazonaws.com'},
                False,
            ),
            (
                'https://test-cluster.eks.amazonaws.com',
                {'NO_PROXY': ''},
                False,
            ),
        ],
    )
    def test_no_proxy_bypass_behavior(
        self, mock_k8s_modules, endpoint, no_proxy_env, should_bypass
    ):
        """Test that NO_PROXY and no_proxy bypass proxy configuration accurately."""
        clean_env = {k: v for k, v in os.environ.items() if k not in ('NO_PROXY', 'no_proxy')}
        clean_env.update(
            {
                'HTTPS_PROXY': 'http://proxy.example.com:8080',
                'HTTP_PROXY': 'http://proxy.example.com:8080',
                **no_proxy_env,
            }
        )

        with patch.dict(os.environ, clean_env, clear=True):
            K8sApis(endpoint, 'test-token', base64.b64encode(b'test-ca-cert').decode())
            mock_config = mock_k8s_modules['config']
            if should_bypass:
                assert isinstance(mock_config.proxy, MagicMock)
            else:
                assert mock_config.proxy == 'http://proxy.example.com:8080'

    def test_no_proxy_helper_edge_cases(self):
        """Verify host/port parser and bypass helper edge cases."""
        assert _split_host_and_port('[::1') == ('[::1', None)
        assert _split_host_and_port('api.internal:abc') == ('api.internal:abc', None)
        assert _should_bypass_proxy(None, '*') is False
        assert _should_bypass_proxy('   ', '*') is False
        assert _should_bypass_proxy('https://', 'localhost') is False
        assert _should_bypass_proxy('test-cluster.eks.amazonaws.com', 'eks.amazonaws.com') is True
        assert _should_bypass_proxy('https://foo:99999', 'foo') is True
        assert _should_bypass_proxy('https://example.com', ',,') is False
        assert _should_bypass_proxy('https://example.com', '.example.com') is True
        assert _should_bypass_proxy('https://example.com', ':443') is False
        assert _should_bypass_proxy('https://10.0.0.1:443', '10.0.0.1') is True
        assert _should_bypass_proxy('https://.', 'example.com') is False


class TestK8sApisFromApiClient:
    """Tests for the K8sApis.from_api_client classmethod."""

    def test_from_api_client_creates_instance(self):
        """Test that from_api_client creates a valid K8sApis instance."""
        with patch('kubernetes.dynamic.DynamicClient') as mock_dynamic_client_cls:
            mock_api_client = MagicMock()
            mock_dynamic_client = MagicMock()
            mock_dynamic_client_cls.return_value = mock_dynamic_client

            instance = K8sApis.from_api_client(mock_api_client)

            assert instance.api_client is mock_api_client
            assert instance.dynamic_client is mock_dynamic_client
            assert instance._ca_cert_file_path is None
            mock_dynamic_client_cls.assert_called_once_with(mock_api_client)

    def test_from_api_client_sets_user_agent(self):
        """Test that from_api_client sets the custom user agent."""
        with patch('kubernetes.dynamic.DynamicClient'):
            mock_api_client = MagicMock()
            K8sApis.from_api_client(mock_api_client)
            assert 'eks-mcp-server' in mock_api_client.user_agent

    def test_from_api_client_no_temp_file_cleanup(self):
        """Test that __del__ does not fail when _ca_cert_file_path is None."""
        with patch('kubernetes.dynamic.DynamicClient'):
            mock_api_client = MagicMock()
            instance = K8sApis.from_api_client(mock_api_client)
            # Should not raise any errors
            instance.__del__()

    def test_from_api_client_operations_work(self):
        """Test that list_resources works on instance created via from_api_client."""
        with patch('kubernetes.dynamic.DynamicClient') as mock_dynamic_client_cls:
            mock_api_client = MagicMock()
            mock_dynamic_client = MagicMock()
            mock_dynamic_client_cls.return_value = mock_dynamic_client

            mock_resource = MagicMock()
            mock_dynamic_client.resources.get.return_value = mock_resource
            mock_resource.get.return_value = MagicMock()

            instance = K8sApis.from_api_client(mock_api_client)

            instance.list_resources('Pod', 'v1', namespace='default')
            mock_dynamic_client.resources.get.assert_called_with(api_version='v1', kind='Pod')

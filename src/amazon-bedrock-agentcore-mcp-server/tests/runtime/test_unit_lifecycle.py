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

"""Tests for lifecycle.py — create, get, update, delete, list runtimes."""

import pytest
from awslabs.amazon_bedrock_agentcore_mcp_server.tools.runtime.lifecycle import (
    LifecycleTools,
)
from awslabs.amazon_bedrock_agentcore_mcp_server.tools.runtime.models import (
    CreateRuntimeResponse,
    DeleteRuntimeResponse,
    ErrorResponse,
    GetRuntimeResponse,
    ListRuntimesResponse,
    ListRuntimeVersionsResponse,
    UpdateRuntimeResponse,
)
from botocore.exceptions import ClientError


def _client_error(code='ValidationException', message='bad request', status=400):
    """Create a ClientError for testing."""
    return ClientError(
        {
            'Error': {'Code': code, 'Message': message},
            'ResponseMetadata': {'HTTPStatusCode': status},
        },
        'TestOp',
    )


_DEFAULT_CREATE_RESPONSE = {
    'agentRuntimeArn': 'arn:test',
    'agentRuntimeId': 'id-1',
    'agentRuntimeVersion': '1',
    'status': 'CREATING',
    'createdAt': '2025-01-01T00:00:00Z',
}


class TestCreateAgentRuntime:
    """Tests for create_agent_runtime."""

    @pytest.mark.asyncio
    async def test_success_container(self, mock_ctx, control_factory, mock_control_client):
        """Container-based creation returns CREATING status."""
        mock_control_client.create_agent_runtime.return_value = {
            **_DEFAULT_CREATE_RESPONSE,
            'workloadIdentityDetails': {'workloadIdentityArn': 'arn:wid'},
        }
        tools = LifecycleTools(control_factory)
        result = await tools.create_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_name='test_agent',
            role_arn='arn:aws:iam::123:role/TestRole',
            container_uri='123.dkr.ecr.us-west-2.amazonaws.com/test:latest',
        )
        assert isinstance(result, CreateRuntimeResponse)
        assert result.status == 'CREATING'
        assert result.agent_runtime_id == 'id-1'

    @pytest.mark.asyncio
    async def test_success_code_deploy(self, mock_ctx, control_factory, mock_control_client):
        """Code deploy sends codeConfiguration in the artifact."""
        mock_control_client.create_agent_runtime.return_value = _DEFAULT_CREATE_RESPONSE
        tools = LifecycleTools(control_factory)
        result = await tools.create_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_name='code_agent',
            role_arn='arn:role',
            code_s3_bucket='my-bucket',
            code_s3_prefix='agent/code.zip',
            code_runtime='PYTHON_3_13',
            code_entry_point='main.py',
        )
        assert isinstance(result, CreateRuntimeResponse)
        call_kwargs = mock_control_client.create_agent_runtime.call_args[1]
        code_cfg = call_kwargs['agentRuntimeArtifact']['codeConfiguration']
        assert code_cfg['runtime'] == 'PYTHON_3_13'
        assert code_cfg['entryPoint'] == ['main.py']

    @pytest.mark.asyncio
    async def test_code_deploy_multi_entry_point(
        self,
        mock_ctx,
        control_factory,
        mock_control_client,
    ):
        """Comma-separated entry point is split into a list."""
        mock_control_client.create_agent_runtime.return_value = _DEFAULT_CREATE_RESPONSE
        tools = LifecycleTools(control_factory)
        await tools.create_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_name='otel',
            role_arn='arn:role',
            code_s3_bucket='b',
            code_s3_prefix='p',
            code_entry_point='opentelemetry-instrument,main.py',
        )
        call_kwargs = mock_control_client.create_agent_runtime.call_args[1]
        ep = call_kwargs['agentRuntimeArtifact']['codeConfiguration']['entryPoint']
        assert ep == ['opentelemetry-instrument', 'main.py']

    @pytest.mark.asyncio
    async def test_code_deploy_no_optional_fields(
        self,
        mock_ctx,
        control_factory,
        mock_control_client,
    ):
        """Code deploy without runtime or entry_point omits those keys."""
        mock_control_client.create_agent_runtime.return_value = _DEFAULT_CREATE_RESPONSE
        tools = LifecycleTools(control_factory)
        await tools.create_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_name='bare',
            role_arn='arn:role',
            code_s3_bucket='b',
            code_s3_prefix='p',
        )
        call_kwargs = mock_control_client.create_agent_runtime.call_args[1]
        code_cfg = call_kwargs['agentRuntimeArtifact']['codeConfiguration']
        assert 'runtime' not in code_cfg
        assert 'entryPoint' not in code_cfg

    @pytest.mark.asyncio
    async def test_error_no_artifact(self, mock_ctx, control_factory):
        """Missing both container_uri and s3 fields returns error."""
        tools = LifecycleTools(control_factory)
        result = await tools.create_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_name='bad',
            role_arn='arn:role',
        )
        assert isinstance(result, CreateRuntimeResponse)
        assert result.status == 'error'

    @pytest.mark.asyncio
    async def test_handles_client_error(self, mock_ctx, control_factory, mock_control_client):
        """ClientError is caught and returned as ErrorResponse."""
        mock_control_client.create_agent_runtime.side_effect = _client_error(
            'ValidationException',
            'Name is invalid',
            400,
        )
        tools = LifecycleTools(control_factory)
        result = await tools.create_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_name='bad!',
            role_arn='arn:role',
            container_uri='uri',
        )
        assert isinstance(result, ErrorResponse)
        assert 'Name is invalid' in result.message

    @pytest.mark.asyncio
    async def test_vpc_mode(self, mock_ctx, control_factory, mock_control_client):
        """VPC mode passes subnets and security groups."""
        mock_control_client.create_agent_runtime.return_value = _DEFAULT_CREATE_RESPONSE
        tools = LifecycleTools(control_factory)
        await tools.create_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_name='vpc_agent',
            role_arn='arn:role',
            container_uri='uri',
            network_mode='VPC',
            subnets='subnet-abc, subnet-def',
            security_groups='sg-123',
        )
        call_kwargs = mock_control_client.create_agent_runtime.call_args[1]
        net = call_kwargs['networkConfiguration']
        assert net['networkMode'] == 'VPC'
        assert 'subnet-abc' in net['networkModeConfig']['subnets']
        assert 'sg-123' in net['networkModeConfig']['securityGroups']

    @pytest.mark.asyncio
    async def test_all_optional_params(self, mock_ctx, control_factory, mock_control_client):
        """Description, protocol, and lifecycle params are forwarded."""
        mock_control_client.create_agent_runtime.return_value = _DEFAULT_CREATE_RESPONSE
        tools = LifecycleTools(control_factory)
        await tools.create_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_name='full',
            role_arn='arn:role',
            container_uri='uri',
            description='My agent',
            server_protocol='MCP',
            idle_timeout=300,
            max_lifetime=3600,
        )
        call_kwargs = mock_control_client.create_agent_runtime.call_args[1]
        assert call_kwargs['description'] == 'My agent'
        assert call_kwargs['protocolConfiguration'] == {'serverProtocol': 'MCP'}
        assert call_kwargs['lifecycleConfiguration'] == {
            'idleRuntimeSessionTimeout': 300,
            'maxLifetime': 3600,
        }

    @pytest.mark.asyncio
    async def test_no_workload_identity(self, mock_ctx, control_factory, mock_control_client):
        """Response without workloadIdentityDetails still works."""
        mock_control_client.create_agent_runtime.return_value = _DEFAULT_CREATE_RESPONSE
        tools = LifecycleTools(control_factory)
        result = await tools.create_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_name='a',
            role_arn='arn:role',
            container_uri='uri',
        )
        assert isinstance(result, CreateRuntimeResponse)
        assert result.workload_identity_arn == ''


class TestGetAgentRuntime:
    """Tests for get_agent_runtime."""

    @pytest.mark.asyncio
    async def test_success(self, mock_ctx, control_factory, mock_control_client):
        """Successful get returns runtime details."""
        mock_control_client.get_agent_runtime.return_value = {
            'agentRuntimeArn': 'arn:test',
            'agentRuntimeId': 'id-1',
            'agentRuntimeName': 'my_agent',
            'agentRuntimeVersion': '2',
            'status': 'READY',
            'protocolConfiguration': {'serverProtocol': 'HTTP'},
            'networkConfiguration': {'networkMode': 'PUBLIC'},
            'workloadIdentityDetails': {'workloadIdentityArn': 'arn:wid'},
            'lifecycleConfiguration': {'idleRuntimeSessionTimeout': 900},
            'environmentVariables': {'KEY': 'val'},
        }
        tools = LifecycleTools(control_factory)
        result = await tools.get_agent_runtime(ctx=mock_ctx, agent_runtime_id='id-1')
        assert isinstance(result, GetRuntimeResponse)
        assert result.status == 'success'
        assert result.protocol == 'HTTP'
        assert result.workload_identity_arn == 'arn:wid'

    @pytest.mark.asyncio
    async def test_with_version(self, mock_ctx, control_factory, mock_control_client):
        """Version parameter is forwarded to API."""
        mock_control_client.get_agent_runtime.return_value = {
            'agentRuntimeId': 'id-1',
            'agentRuntimeVersion': '1',
            'status': 'READY',
        }
        tools = LifecycleTools(control_factory)
        await tools.get_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
            agent_runtime_version='1',
        )
        call_kwargs = mock_control_client.get_agent_runtime.call_args[1]
        assert call_kwargs['agentRuntimeVersion'] == '1'

    @pytest.mark.asyncio
    async def test_minimal_response(self, mock_ctx, control_factory, mock_control_client):
        """Response without optional fields uses defaults."""
        mock_control_client.get_agent_runtime.return_value = {
            'agentRuntimeId': 'id-1',
            'status': 'READY',
        }
        tools = LifecycleTools(control_factory)
        result = await tools.get_agent_runtime(ctx=mock_ctx, agent_runtime_id='id-1')
        assert isinstance(result, GetRuntimeResponse)
        assert result.protocol == ''
        assert result.network_mode == ''
        assert result.workload_identity_arn == ''

    @pytest.mark.asyncio
    async def test_not_found(self, mock_ctx, control_factory, mock_control_client):
        """ResourceNotFoundException is returned as ErrorResponse."""
        mock_control_client.get_agent_runtime.side_effect = _client_error(
            'ResourceNotFoundException',
            'Not found',
            404,
        )
        tools = LifecycleTools(control_factory)
        result = await tools.get_agent_runtime(ctx=mock_ctx, agent_runtime_id='x')
        assert isinstance(result, ErrorResponse)
        assert result.error_type == 'ResourceNotFoundException'


class TestUpdateAgentRuntime:
    """Tests for update_agent_runtime."""

    @pytest.mark.asyncio
    async def test_success_container(self, mock_ctx, control_factory, mock_control_client):
        """Successful container update returns new version."""
        mock_control_client.get_agent_runtime.return_value = {}
        mock_control_client.update_agent_runtime.return_value = {
            'agentRuntimeArn': 'arn:test',
            'agentRuntimeId': 'id-1',
            'agentRuntimeVersion': '2',
            'status': 'UPDATING',
        }
        tools = LifecycleTools(control_factory)
        result = await tools.update_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
            role_arn='arn:role',
            container_uri='new-uri',
        )
        assert isinstance(result, UpdateRuntimeResponse)
        assert result.status == 'UPDATING'
        mock_control_client.get_agent_runtime.assert_called_once_with(agentRuntimeId='id-1')

    @pytest.mark.asyncio
    async def test_success_code_deploy(self, mock_ctx, control_factory, mock_control_client):
        """Code deploy update sends codeConfiguration."""
        mock_control_client.get_agent_runtime.return_value = {}
        mock_control_client.update_agent_runtime.return_value = {
            'agentRuntimeArn': 'arn:test',
            'agentRuntimeId': 'id-1',
            'agentRuntimeVersion': '3',
            'status': 'UPDATING',
        }
        tools = LifecycleTools(control_factory)
        result = await tools.update_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
            role_arn='arn:role',
            code_s3_bucket='b',
            code_s3_prefix='p',
            code_runtime='PYTHON_3_12',
            code_entry_point='main.py',
        )
        assert isinstance(result, UpdateRuntimeResponse)
        call_kwargs = mock_control_client.update_agent_runtime.call_args[1]
        assert 'codeConfiguration' in call_kwargs['agentRuntimeArtifact']

    @pytest.mark.asyncio
    async def test_code_deploy_no_optional(self, mock_ctx, control_factory, mock_control_client):
        """Code deploy update without runtime/entry_point omits them."""
        mock_control_client.get_agent_runtime.return_value = {}
        mock_control_client.update_agent_runtime.return_value = {
            'agentRuntimeArn': 'arn:test',
            'agentRuntimeId': 'id-1',
            'agentRuntimeVersion': '3',
            'status': 'UPDATING',
        }
        tools = LifecycleTools(control_factory)
        await tools.update_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
            role_arn='arn:role',
            code_s3_bucket='b',
            code_s3_prefix='p',
        )
        call_kwargs = mock_control_client.update_agent_runtime.call_args[1]
        code_cfg = call_kwargs['agentRuntimeArtifact']['codeConfiguration']
        assert 'runtime' not in code_cfg
        assert 'entryPoint' not in code_cfg

    @pytest.mark.asyncio
    async def test_all_optional_params(self, mock_ctx, control_factory, mock_control_client):
        """All optional update params are forwarded."""
        mock_control_client.get_agent_runtime.return_value = {}
        mock_control_client.update_agent_runtime.return_value = {
            'agentRuntimeArn': 'arn:test',
            'agentRuntimeId': 'id-1',
            'agentRuntimeVersion': '4',
            'status': 'UPDATING',
        }
        tools = LifecycleTools(control_factory)
        await tools.update_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
            role_arn='arn:role',
            container_uri='uri',
            description='Updated desc',
            server_protocol='A2A',
            idle_timeout=600,
            max_lifetime=7200,
            network_mode='VPC',
            subnets='subnet-a',
            security_groups='sg-1,sg-2',
        )
        call_kwargs = mock_control_client.update_agent_runtime.call_args[1]
        assert call_kwargs['description'] == 'Updated desc'
        assert call_kwargs['protocolConfiguration'] == {'serverProtocol': 'A2A'}
        assert call_kwargs['lifecycleConfiguration'] == {
            'idleRuntimeSessionTimeout': 600,
            'maxLifetime': 7200,
        }
        net = call_kwargs['networkConfiguration']
        assert net['networkMode'] == 'VPC'
        assert 'subnet-a' in net['networkModeConfig']['subnets']
        assert 'sg-2' in net['networkModeConfig']['securityGroups']

    @pytest.mark.asyncio
    async def test_preserves_existing_config_when_updating_image(
        self, mock_ctx, control_factory, mock_control_client
    ):
        """Updating container_uri preserves all existing updatable config fields."""
        existing_env = {'API_KEY': 'secret', 'STAGE': 'prod'}
        existing_auth = {
            'customJWTAuthorizer': {
                'discoveryUrl': 'https://issuer.example.com/.well-known/openid-configuration',
                'allowedAudience': ['my-app'],
            }
        }
        existing_headers = {'requestHeaderAllowlist': ['X-Custom-Header']}
        existing_fs = [
            {
                'sessionStorage': {
                    'mountPath': '/mnt/data',
                }
            }
        ]
        existing_meta = {'allowedRequestHeaders': ['Authorization']}
        existing_net = {
            'networkMode': 'VPC',
            'networkModeConfig': {
                'subnets': ['subnet-1', 'subnet-2'],
                'securityGroups': ['sg-1'],
            },
        }
        existing_lc = {'idleRuntimeSessionTimeout': 900, 'maxLifetime': 28800}
        existing_proto = {'serverProtocol': 'MCP'}
        existing_hooks = {'preInvocation': {'target': 'arn:hook'}}
        existing_capacity = {'capacityProvider': 'default'}
        existing_ports = [8080]
        existing_resources = [{'resourceArn': 'arn:resource'}]

        mock_control_client.get_agent_runtime.return_value = {
            'agentRuntimeId': 'id-1',
            'agentRuntimeArn': 'arn:test',
            'agentRuntimeName': 'my_agent',
            'agentRuntimeVersion': '1',
            'status': 'READY',
            'description': 'Existing description',
            'environmentVariables': existing_env,
            'authorizerConfiguration': existing_auth,
            'requestHeaderConfiguration': existing_headers,
            'filesystemConfigurations': existing_fs,
            'metadataConfiguration': existing_meta,
            'networkConfiguration': existing_net,
            'lifecycleConfiguration': existing_lc,
            'protocolConfiguration': existing_proto,
            'hooksConfiguration': existing_hooks,
            'capacityProviderConfiguration': existing_capacity,
            'platformVersion': '2.0',
            'allowedPorts': existing_ports,
            'resourceConfigurations': existing_resources,
        }
        mock_control_client.update_agent_runtime.return_value = {
            'agentRuntimeArn': 'arn:test',
            'agentRuntimeId': 'id-1',
            'agentRuntimeVersion': '2',
            'status': 'UPDATING',
        }
        tools = LifecycleTools(control_factory)
        result = await tools.update_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
            role_arn='arn:role',
            container_uri='new-uri:v2',
        )
        assert isinstance(result, UpdateRuntimeResponse)
        assert result.status == 'UPDATING'
        call_kwargs = mock_control_client.update_agent_runtime.call_args[1]
        assert call_kwargs['agentRuntimeArtifact'] == {
            'containerConfiguration': {'containerUri': 'new-uri:v2'}
        }
        assert call_kwargs['description'] == 'Existing description'
        assert call_kwargs['environmentVariables'] == existing_env
        assert call_kwargs['authorizerConfiguration'] == existing_auth
        assert call_kwargs['requestHeaderConfiguration'] == existing_headers
        assert call_kwargs['filesystemConfigurations'] == existing_fs
        assert call_kwargs['metadataConfiguration'] == existing_meta
        assert call_kwargs['networkConfiguration'] == existing_net
        assert call_kwargs['lifecycleConfiguration'] == existing_lc
        assert call_kwargs['protocolConfiguration'] == existing_proto
        assert call_kwargs['hooksConfiguration'] == existing_hooks
        assert call_kwargs['capacityProviderConfiguration'] == existing_capacity
        assert call_kwargs['platformVersion'] == '2.0'
        assert call_kwargs['allowedPorts'] == existing_ports
        assert call_kwargs['resourceConfigurations'] == existing_resources

    @pytest.mark.asyncio
    async def test_explicit_overrides_win_while_preserving_other_fields(
        self, mock_ctx, control_factory, mock_control_client
    ):
        """Explicitly passed fields override existing values; others are preserved."""
        mock_control_client.get_agent_runtime.return_value = {
            'agentRuntimeId': 'id-1',
            'description': 'Old desc',
            'protocolConfiguration': {'serverProtocol': 'HTTP'},
            'lifecycleConfiguration': {'idleRuntimeSessionTimeout': 900, 'maxLifetime': 28800},
            'environmentVariables': {'KEEP': 'yes'},
            'authorizerConfiguration': {'customJWTAuthorizer': {'discoveryUrl': 'https://a'}},
            'networkConfiguration': {
                'networkMode': 'VPC',
                'networkModeConfig': {
                    'subnets': ['subnet-old'],
                    'securityGroups': ['sg-old'],
                },
            },
        }
        mock_control_client.update_agent_runtime.return_value = {
            'agentRuntimeArn': 'arn:test',
            'agentRuntimeId': 'id-1',
            'agentRuntimeVersion': '2',
            'status': 'UPDATING',
        }
        tools = LifecycleTools(control_factory)
        await tools.update_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
            role_arn='arn:role',
            container_uri='uri:v2',
            description='New desc',
            server_protocol='MCP',
            idle_timeout=300,
            subnets='subnet-new',
        )
        call_kwargs = mock_control_client.update_agent_runtime.call_args[1]
        assert call_kwargs['description'] == 'New desc'
        assert call_kwargs['protocolConfiguration'] == {'serverProtocol': 'MCP'}
        assert call_kwargs['lifecycleConfiguration'] == {
            'idleRuntimeSessionTimeout': 300,
            'maxLifetime': 28800,
        }
        assert call_kwargs['environmentVariables'] == {'KEEP': 'yes'}
        assert call_kwargs['authorizerConfiguration'] == {
            'customJWTAuthorizer': {'discoveryUrl': 'https://a'}
        }
        assert call_kwargs['networkConfiguration'] == {
            'networkMode': 'VPC',
            'networkModeConfig': {
                'subnets': ['subnet-new'],
                'securityGroups': ['sg-old'],
            },
        }

    @pytest.mark.asyncio
    async def test_explicit_public_switches_from_vpc(
        self, mock_ctx, control_factory, mock_control_client
    ):
        """Passing network_mode='PUBLIC' explicitly switches a VPC runtime to PUBLIC."""
        mock_control_client.get_agent_runtime.return_value = {
            'agentRuntimeId': 'id-1',
            'networkConfiguration': {
                'networkMode': 'VPC',
                'networkModeConfig': {
                    'subnets': ['subnet-1'],
                    'securityGroups': ['sg-1'],
                },
            },
            'environmentVariables': {'KEEP': 'yes'},
        }
        mock_control_client.update_agent_runtime.return_value = {
            'agentRuntimeArn': 'arn:test',
            'agentRuntimeId': 'id-1',
            'agentRuntimeVersion': '2',
            'status': 'UPDATING',
        }
        tools = LifecycleTools(control_factory)
        await tools.update_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
            role_arn='arn:role',
            container_uri='uri:v2',
            network_mode='PUBLIC',
        )
        call_kwargs = mock_control_client.update_agent_runtime.call_args[1]
        assert call_kwargs['networkConfiguration'] == {'networkMode': 'PUBLIC'}
        assert call_kwargs['environmentVariables'] == {'KEEP': 'yes'}

    @pytest.mark.asyncio
    async def test_error_no_artifact(self, mock_ctx, control_factory, mock_control_client):
        """Missing artifact fields returns error without calling API."""
        tools = LifecycleTools(control_factory)
        result = await tools.update_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
            role_arn='arn:role',
        )
        assert isinstance(result, UpdateRuntimeResponse)
        assert result.status == 'error'
        mock_control_client.get_agent_runtime.assert_not_called()
        mock_control_client.update_agent_runtime.assert_not_called()

    @pytest.mark.asyncio
    async def test_handles_get_client_error(self, mock_ctx, control_factory, mock_control_client):
        """ClientError during initial get_agent_runtime returns ErrorResponse."""
        mock_control_client.get_agent_runtime.side_effect = _client_error(
            'ResourceNotFoundException',
            'Not found',
            404,
        )
        tools = LifecycleTools(control_factory)
        result = await tools.update_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_id='missing-id',
            role_arn='arn:role',
            container_uri='uri',
        )
        assert isinstance(result, ErrorResponse)
        assert result.error_type == 'ResourceNotFoundException'
        mock_control_client.update_agent_runtime.assert_not_called()

    @pytest.mark.asyncio
    async def test_handles_client_error(self, mock_ctx, control_factory, mock_control_client):
        """ClientError during update is returned as ErrorResponse."""
        mock_control_client.get_agent_runtime.return_value = {}
        mock_control_client.update_agent_runtime.side_effect = _client_error(
            'ConflictException',
            'In progress',
            409,
        )
        tools = LifecycleTools(control_factory)
        result = await tools.update_agent_runtime(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
            role_arn='arn:role',
            container_uri='uri',
        )
        assert isinstance(result, ErrorResponse)
        assert result.error_type == 'ConflictException'


class TestDeleteAgentRuntime:
    """Tests for delete_agent_runtime."""

    @pytest.mark.asyncio
    async def test_success(self, mock_ctx, control_factory, mock_control_client):
        """Successful delete returns DELETING status."""
        mock_control_client.delete_agent_runtime.return_value = {
            'agentRuntimeId': 'id-1',
            'status': 'DELETING',
        }
        tools = LifecycleTools(control_factory)
        result = await tools.delete_agent_runtime(ctx=mock_ctx, agent_runtime_id='id-1')
        assert isinstance(result, DeleteRuntimeResponse)
        assert result.runtime_status == 'DELETING'

    @pytest.mark.asyncio
    async def test_handles_client_error(self, mock_ctx, control_factory, mock_control_client):
        """ClientError during delete is returned as ErrorResponse."""
        mock_control_client.delete_agent_runtime.side_effect = _client_error(
            'ConflictException',
            'Has endpoints',
            409,
        )
        tools = LifecycleTools(control_factory)
        result = await tools.delete_agent_runtime(ctx=mock_ctx, agent_runtime_id='id-1')
        assert isinstance(result, ErrorResponse)
        assert result.error_type == 'ConflictException'


class TestListAgentRuntimes:
    """Tests for list_agent_runtimes."""

    @pytest.mark.asyncio
    async def test_success(self, mock_ctx, control_factory, mock_control_client):
        """Lists runtimes with pagination token."""
        mock_control_client.list_agent_runtimes.return_value = {
            'agentRuntimes': [{'agentRuntimeId': 'id-1', 'status': 'READY'}],
            'nextToken': 'tok123',
        }
        tools = LifecycleTools(control_factory)
        result = await tools.list_agent_runtimes(ctx=mock_ctx)
        assert isinstance(result, ListRuntimesResponse)
        assert len(result.runtimes) == 1
        assert result.next_token == 'tok123'

    @pytest.mark.asyncio
    async def test_pagination(self, mock_ctx, control_factory, mock_control_client):
        """Pagination params are forwarded to the API."""
        mock_control_client.list_agent_runtimes.return_value = {'agentRuntimes': []}
        tools = LifecycleTools(control_factory)
        await tools.list_agent_runtimes(ctx=mock_ctx, max_results=10, next_token='p2')
        call_kwargs = mock_control_client.list_agent_runtimes.call_args[1]
        assert call_kwargs['maxResults'] == 10
        assert call_kwargs['nextToken'] == 'p2'

    @pytest.mark.asyncio
    async def test_handles_client_error(self, mock_ctx, control_factory, mock_control_client):
        """ClientError during list is returned as ErrorResponse."""
        mock_control_client.list_agent_runtimes.side_effect = _client_error(
            'ThrottlingException',
            'Rate exceeded',
            429,
        )
        tools = LifecycleTools(control_factory)
        result = await tools.list_agent_runtimes(ctx=mock_ctx)
        assert isinstance(result, ErrorResponse)


class TestListAgentRuntimeVersions:
    """Tests for list_agent_runtime_versions."""

    @pytest.mark.asyncio
    async def test_success(self, mock_ctx, control_factory, mock_control_client):
        """Lists multiple versions."""
        mock_control_client.list_agent_runtime_versions.return_value = {
            'agentRuntimes': [
                {'agentRuntimeVersion': '1', 'status': 'READY'},
                {'agentRuntimeVersion': '2', 'status': 'READY'},
            ]
        }
        tools = LifecycleTools(control_factory)
        result = await tools.list_agent_runtime_versions(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
        )
        assert isinstance(result, ListRuntimeVersionsResponse)
        assert len(result.versions) == 2

    @pytest.mark.asyncio
    async def test_pagination(self, mock_ctx, control_factory, mock_control_client):
        """Pagination params are forwarded."""
        mock_control_client.list_agent_runtime_versions.return_value = {
            'agentRuntimes': [],
        }
        tools = LifecycleTools(control_factory)
        await tools.list_agent_runtime_versions(
            ctx=mock_ctx,
            agent_runtime_id='id-1',
            max_results=5,
            next_token='page3',
        )
        call_kwargs = mock_control_client.list_agent_runtime_versions.call_args[1]
        assert call_kwargs['maxResults'] == 5
        assert call_kwargs['nextToken'] == 'page3'

    @pytest.mark.asyncio
    async def test_handles_client_error(self, mock_ctx, control_factory, mock_control_client):
        """ClientError during list versions is returned as ErrorResponse."""
        mock_control_client.list_agent_runtime_versions.side_effect = _client_error(
            'ResourceNotFoundException',
            'Not found',
            404,
        )
        tools = LifecycleTools(control_factory)
        result = await tools.list_agent_runtime_versions(
            ctx=mock_ctx,
            agent_runtime_id='nope',
        )
        assert isinstance(result, ErrorResponse)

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
# This file is part of the awslabs namespace.
# It is intentionally minimal to support PEP 420 namespace packages.

import pytest
from unittest.mock import MagicMock, patch


with pytest.MonkeyPatch().context() as CTX:
    CTX.setattr('boto3.Session', MagicMock)
    CTX.setattr('boto3.client', MagicMock)
    from awslabs.amazon_mq_mcp_server.consts import MCP_SERVER_VERSION
    from awslabs.amazon_mq_mcp_server.server import (
        allow_mutative_action_only_on_tagged_configuration,
        allow_mutative_action_only_on_tagged_resource,
        create_broker_override,
        create_configuration_override,
        main,
        mcp,
    )


class TestCreateBrokerOverride:
    """Tests for the create_broker_override function."""

    def test_create_broker_override_function(self):
        """Test that create_broker_override creates a tool function."""
        mock_mcp = MagicMock()
        mock_client_getter = MagicMock()
        mock_region = 'us-east-1'

        # Call the function
        create_broker_override(mock_mcp, mock_client_getter, mock_region)

        # Check that mcp.tool was called
        mock_mcp.tool.assert_called_once()

        # Get the decorator function
        decorator = mock_mcp.tool()

        # Check that the decorator was applied to a function
        assert callable(decorator)

    @patch('boto3.client')
    def test_handle_create_broker(self, mock_boto3_client):
        """Test the handle_create_broker function created by create_broker_override."""
        # Setup mock MCP
        mock_mcp = MagicMock()
        mock_tool_decorator = MagicMock()
        mock_mcp.tool.return_value = mock_tool_decorator

        # Setup mock client getter
        mock_client = MagicMock()
        mock_client_getter = MagicMock(return_value=mock_client)

        # Call create_broker_override to get the decorated function
        create_broker_override(mock_mcp, mock_client_getter, 'us-east-1')

        # Get the decorated function
        handle_create_broker = mock_tool_decorator.call_args[0][0]

        # Test parameters for the handle_create_broker function
        broker_name = 'test-broker'
        engine_type = 'RABBITMQ'
        engine_version = '3.10.20'
        host_instance_type = 'mq.t3.micro'
        deployment_mode = 'SINGLE_INSTANCE'
        publicly_accessible = False
        auto_minor_version_upgrade = True
        username = 'tu'
        password = 'tp'  # pragma: allowlist secret
        region = 'us-west-2'

        # Call the function
        handle_create_broker(
            broker_name=broker_name,
            engine_type=engine_type,
            engine_version=engine_version,
            host_instance_type=host_instance_type,
            deployment_mode=deployment_mode,
            publicly_accessible=publicly_accessible,
            auto_minor_version_upgrade=auto_minor_version_upgrade,
            username=username,
            password=password,
            region=region,
        )

        # Check that the client getter was called with the correct region
        mock_client_getter.assert_called_once_with(region)

        # Check that create_broker was called with the correct parameters
        mock_client.create_broker.assert_called_once_with(
            BrokerName=broker_name,
            EngineType=engine_type,
            EngineVersion=engine_version,
            HostInstanceType=host_instance_type,
            DeploymentMode=deployment_mode,
            PubliclyAccessible=publicly_accessible,
            AutoMinorVersionUpgrade=auto_minor_version_upgrade,
            Users=[
                {
                    'ConsoleAccess': True,
                    'Password': password,
                    'Username': username,
                }
            ],
            Tags={'mcp_server_version': MCP_SERVER_VERSION},
        )

    @patch('boto3.client')
    def test_handle_create_broker_without_engine_version(self, mock_boto3_client):
        """Test the handle_create_broker function without engine_version parameter."""
        # Setup mock MCP
        mock_mcp = MagicMock()
        mock_tool_decorator = MagicMock()
        mock_mcp.tool.return_value = mock_tool_decorator

        # Setup mock client getter
        mock_client = MagicMock()
        mock_client_getter = MagicMock(return_value=mock_client)

        # Call create_broker_override to get the decorated function
        create_broker_override(mock_mcp, mock_client_getter, 'us-east-1')

        # Get the decorated function
        handle_create_broker = mock_tool_decorator.call_args[0][0]

        # Test parameters without engine_version
        broker_name = 'test-broker'
        engine_type = 'RABBITMQ'
        host_instance_type = 'mq.t3.micro'
        deployment_mode = 'SINGLE_INSTANCE'
        publicly_accessible = False
        auto_minor_version_upgrade = True
        username = 'tu'
        password = 'tp'  # pragma: allowlist secret
        region = 'us-west-2'

        # Call the function without engine_version
        handle_create_broker(
            broker_name=broker_name,
            engine_type=engine_type,
            host_instance_type=host_instance_type,
            deployment_mode=deployment_mode,
            publicly_accessible=publicly_accessible,
            auto_minor_version_upgrade=auto_minor_version_upgrade,
            username=username,
            password=password,
            region=region,
        )

        # Check that create_broker was called without EngineVersion parameter
        mock_client.create_broker.assert_called_once_with(
            BrokerName=broker_name,
            EngineType=engine_type,
            HostInstanceType=host_instance_type,
            DeploymentMode=deployment_mode,
            PubliclyAccessible=publicly_accessible,
            AutoMinorVersionUpgrade=auto_minor_version_upgrade,
            Users=[
                {
                    'ConsoleAccess': True,
                    'Password': password,
                    'Username': username,
                }
            ],
            Tags={'mcp_server_version': MCP_SERVER_VERSION},
        )


class TestCreateConfigurationOverride:
    """Tests for the create_configuration_override function."""

    def test_create_configuration_override_function(self):
        """Test that create_configuration_override creates a tool function."""
        mock_mcp = MagicMock()
        mock_client_getter = MagicMock()
        mock_region = 'us-east-1'

        # Call the function
        create_configuration_override(mock_mcp, mock_client_getter, mock_region)

        # Check that mcp.tool was called
        mock_mcp.tool.assert_called_once()

        # Get the decorator function
        decorator = mock_mcp.tool()

        # Check that the decorator was applied to a function
        assert callable(decorator)

    @patch('boto3.client')
    def test_handle_create_configuration(self, mock_boto3_client):
        """Test the handle_create_configuration function created by create_configuration_override."""
        # Setup mock MCP
        mock_mcp = MagicMock()
        mock_tool_decorator = MagicMock()
        mock_mcp.tool.return_value = mock_tool_decorator

        # Setup mock client getter
        mock_client = MagicMock()
        mock_client_getter = MagicMock(return_value=mock_client)

        # Call create_configuration_override to get the decorated function
        create_configuration_override(mock_mcp, mock_client_getter, 'us-east-1')

        # Get the decorated function
        handle_create_configuration = mock_tool_decorator.call_args[0][0]

        # Test parameters for the handle_create_configuration function
        region = 'us-west-2'
        authentication_strategy = 'SIMPLE'
        engine_type = 'RABBITMQ'
        engine_version = '3.10.20'
        name = 'test-configuration'

        # Call the function
        handle_create_configuration(
            region=region,
            authentication_strategy=authentication_strategy,
            engine_type=engine_type,
            engine_version=engine_version,
            name=name,
        )

        # Check that the client getter was called with the correct region
        mock_client_getter.assert_called_once_with(region)

        # Check that create_configuration was called with the correct parameters
        mock_client.create_configuration.assert_called_once_with(
            AuthenticationStrategy=authentication_strategy,
            EngineType=engine_type,
            EngineVersion=engine_version,
            Name=name,
            Tags={'mcp_server_version': MCP_SERVER_VERSION},
        )


class TestAllowMutativeActionOnlyOnTaggedResource:
    """Tests for the allow_mutative_action_only_on_tagged_resource function."""

    def test_missing_broker_id(self):
        """Test with missing broker ID."""
        mock_mcp = MagicMock()
        mock_client = MagicMock()
        kwargs = {}

        result, message = allow_mutative_action_only_on_tagged_resource(
            mock_mcp, mock_client, kwargs
        )

        assert result is False
        assert message == 'BrokerId is not passed to the tool'

    def test_empty_broker_id(self):
        """Test with empty broker ID."""
        mock_mcp = MagicMock()
        mock_client = MagicMock()
        kwargs = {'BrokerId': ''}

        result, message = allow_mutative_action_only_on_tagged_resource(
            mock_mcp, mock_client, kwargs
        )

        assert result is False
        assert message == 'BrokerId is not passed to the tool'

    def test_broker_with_mcp_tag(self):
        """Test with broker that has the mcp_server_version tag."""
        mock_mcp = MagicMock()
        mock_client = MagicMock()
        mock_client.describe_broker.return_value = {
            'Tags': {'mcp_server_version': MCP_SERVER_VERSION}
        }
        kwargs = {'BrokerId': 'test-broker-id'}

        result, message = allow_mutative_action_only_on_tagged_resource(
            mock_mcp, mock_client, kwargs
        )

        assert result is True
        assert message == ''
        mock_client.describe_broker.assert_called_once_with(BrokerId='test-broker-id')

    def test_broker_without_mcp_tag(self):
        """Test with broker that doesn't have the mcp_server_version tag."""
        mock_mcp = MagicMock()
        mock_client = MagicMock()
        mock_client.describe_broker.return_value = {'Tags': {'some-other-tag': 'value'}}
        kwargs = {'BrokerId': 'test-broker-id'}

        result, message = allow_mutative_action_only_on_tagged_resource(
            mock_mcp, mock_client, kwargs
        )

        assert result is False
        assert message == 'mutating a resource without the mcp_server_version tag is not allowed'
        mock_client.describe_broker.assert_called_once_with(BrokerId='test-broker-id')

    def test_exception_handling(self):
        """Test exception handling."""
        mock_mcp = MagicMock()
        mock_client = MagicMock()
        mock_client.describe_broker.side_effect = Exception('Test exception')
        kwargs = {'BrokerId': 'test-broker-id'}

        result, message = allow_mutative_action_only_on_tagged_resource(
            mock_mcp, mock_client, kwargs
        )

        assert result is False
        assert message == 'Test exception'
        mock_client.describe_broker.assert_called_once_with(BrokerId='test-broker-id')


class TestAllowMutativeActionOnlyOnTaggedConfiguration:
    """Tests for the allow_mutative_action_only_on_tagged_configuration function."""

    def test_missing_configuration_id(self):
        """Test with missing configuration ID."""
        result, message = allow_mutative_action_only_on_tagged_configuration(
            MagicMock(), MagicMock(), {}
        )

        assert result is False
        assert message == 'ConfigurationId is not passed to the tool'

    def test_configuration_with_mcp_tag(self):
        """Test with a configuration that has the mcp_server_version tag."""
        mock_client = MagicMock()
        mock_client.describe_configuration.return_value = {
            'Tags': {'mcp_server_version': MCP_SERVER_VERSION}
        }

        result, message = allow_mutative_action_only_on_tagged_configuration(
            MagicMock(), mock_client, {'ConfigurationId': 'c-1234', 'Data': 'eA=='}
        )

        assert result is True
        assert message == ''
        mock_client.describe_configuration.assert_called_once_with(ConfigurationId='c-1234')
        mock_client.describe_broker.assert_not_called()

    def test_configuration_without_mcp_tag(self):
        """Test with a configuration that doesn't have the mcp_server_version tag."""
        mock_client = MagicMock()
        mock_client.describe_configuration.return_value = {'Tags': {'team': 'payments'}}

        result, message = allow_mutative_action_only_on_tagged_configuration(
            MagicMock(), mock_client, {'ConfigurationId': 'c-1234'}
        )

        assert result is False
        assert message == 'mutating a resource without the mcp_server_version tag is not allowed'

    def test_configuration_without_tags(self):
        """Test with a configuration that has no tags at all."""
        mock_client = MagicMock()
        mock_client.describe_configuration.return_value = {'Id': 'c-1234'}

        result, message = allow_mutative_action_only_on_tagged_configuration(
            MagicMock(), mock_client, {'ConfigurationId': 'c-1234'}
        )

        assert result is False
        assert message == 'mutating a resource without the mcp_server_version tag is not allowed'

    def test_exception_handling(self):
        """Test exception handling."""
        mock_client = MagicMock()
        mock_client.describe_configuration.side_effect = Exception('Test exception')

        result, message = allow_mutative_action_only_on_tagged_configuration(
            MagicMock(), mock_client, {'ConfigurationId': 'c-1234'}
        )

        assert result is False
        assert message == 'Test exception'

    @patch('awslabs.amazon_mq_mcp_server.server.argparse.ArgumentParser.parse_args')
    @patch('awslabs.amazon_mq_mcp_server.server.AWSToolGenerator')
    @patch('awslabs.amazon_mq_mcp_server.server.RabbitMQModule')
    @patch('awslabs.amazon_mq_mcp_server.server.mcp')
    def test_configuration_tools_use_configuration_validator(
        self, mock_mcp, mock_rmq_module, mock_generator, mock_parse_args
    ):
        """Test that update and delete configuration are checked by ConfigurationId."""
        mock_parse_args.return_value = MagicMock(allow_resource_creation=False)

        main()

        tool_configuration = mock_generator.call_args.kwargs['tool_configuration']
        for operation in ('update_configuration', 'delete_configuration'):
            assert (
                tool_configuration[operation]['validator']
                is allow_mutative_action_only_on_tagged_configuration
            )


class TestMain:
    """Tests for the main function."""

    @patch('boto3.Session')
    @patch('awslabs.amazon_mq_mcp_server.server.mcp')
    @patch('argparse.ArgumentParser.parse_args')
    def test_main_stdio(self, mock_parse_args, mock_mcp, mock_session):
        """Test main function with stdio transport."""
        # Call the function
        main()

        # Check that mcp.run was called with no transport
        mock_mcp.run.assert_called_once_with()

    @patch('boto3.Session')
    @patch('awslabs.amazon_mq_mcp_server.server.RabbitMQModule')
    @patch('awslabs.amazon_mq_mcp_server.server.mcp')
    @patch('argparse.ArgumentParser.parse_args')
    def test_main_mq_client_getter(self, mock_parse_args, mock_mcp, mock_rmq_module, mock_session):
        """Test that main wires a working MQ client getter into RabbitMQModule."""
        # Each new boto3 Session produces a distinct client mock
        mock_session.side_effect = lambda **kwargs: MagicMock()

        main()

        # RabbitMQModule should be constructed with the MCP server and a client getter
        mock_rmq_module.assert_called_once()
        _, mq_client_getter = mock_rmq_module.call_args[0]

        # The getter returns the generator's cached client for a region
        client1 = mq_client_getter('us-west-2')
        client2 = mq_client_getter('us-west-2')
        assert client1 is client2


class TestAWSToolGenerator:
    """Tests for the AWSToolGenerator integration."""

    def test_generator_configuration(self):
        """Test that the generator is configured correctly."""
        # Instead of trying to mock the import, we'll test the actual configuration
        # that was already set up when the module was imported at the top of the test file

        # Test the MCP server configuration
        assert mcp.name == 'awslabs.amazon-mq-mcp-server'
        assert 'Manage RabbitMQ and ActiveMQ message brokers on AmazonMQ.' == mcp.instructions

        # Test that the create_broker_override function is properly defined
        # by checking if it's a callable function
        assert callable(create_broker_override)

        # Test that the validator function is properly defined
        assert callable(allow_mutative_action_only_on_tagged_resource)

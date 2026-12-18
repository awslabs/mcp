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
"""Input checks must match the whole value.

With re.match, a pattern ending in ``$`` still matches when the value has one
trailing newline, because ``$`` also matches just before a final newline. These
tests pass a valid value with a newline added and expect it to be rejected.
"""

import pytest
from awslabs.aws_serverless_mcp_server.templates.iam_policies import SecurePolicyGenerator
from awslabs.aws_serverless_mcp_server.tools.esm.esm_guidance import (
    EsmGuidanceTool as EsmTool,
)
from awslabs.aws_serverless_mcp_server.tools.poller.esm_guidance import (
    EsmGuidanceTool as PollerEsmTool,
)
from awslabs.aws_serverless_mcp_server.tools.webapps.utils.startup_script_generator import (
    validate_entry_point,
    validate_environment_variables,
)
from unittest.mock import AsyncMock, MagicMock


REGION = 'us-east-1'
ACCOUNT = '123456789012'
SG_ID = 'sg-12345678'


class TestStartupScriptChecks:
    """The startup script checks guard values written into a bash script."""

    def test_valid_values_pass(self):
        """Ordinary values are still accepted."""
        validate_entry_point('src/app.py')
        validate_environment_variables({'MY_VAR': 'value'})

    def test_entry_point_with_trailing_newline_rejected(self):
        """An entry point with a trailing newline is rejected."""
        with pytest.raises(ValueError):
            validate_entry_point('app.py\n')

    def test_env_key_with_trailing_newline_rejected(self):
        """The key is written unquoted as ``export KEY=...``.

        A newline at the end of the key would split that line in two and leave
        the quoted value on a line of its own, where bash runs it as a command.
        """
        with pytest.raises(ValueError):
            validate_environment_variables({'FOO\n': '/tmp/x'})


class TestSecurePolicyGeneratorChecks:
    """The policy generator checks values substituted into IAM policy templates."""

    def test_valid_values_pass(self):
        """Ordinary values are still accepted."""
        assert SecurePolicyGenerator.validate_aws_parameters(REGION, ACCOUNT) == []
        SecurePolicyGenerator.generate_sqs_esm_policy(REGION, ACCOUNT, 'my-queue', 'my-fn')

    @pytest.mark.parametrize(
        'region,account',
        [(REGION + '\n', ACCOUNT), (REGION, ACCOUNT + '\n')],
    )
    def test_region_or_account_with_trailing_newline_rejected(self, region, account):
        """Region and account ids with a trailing newline are rejected."""
        assert SecurePolicyGenerator.validate_aws_parameters(region, account)

    @pytest.mark.parametrize(
        'generate',
        [
            lambda: SecurePolicyGenerator.generate_kafka_esm_policy(
                REGION, ACCOUNT, 'my-cluster\n', '*', 'my-fn'
            ),
            lambda: SecurePolicyGenerator.generate_sqs_esm_policy(
                REGION, ACCOUNT, 'my-queue\n', 'my-fn'
            ),
            lambda: SecurePolicyGenerator.generate_kinesis_esm_policy(
                REGION, ACCOUNT, 'my-stream\n', 'my-fn'
            ),
            lambda: SecurePolicyGenerator.generate_dynamodb_esm_policy(
                REGION, ACCOUNT, 'my-table\n', 'my-fn'
            ),
        ],
        ids=['kafka cluster', 'sqs queue', 'kinesis stream', 'dynamodb table'],
    )
    def test_resource_name_with_trailing_newline_rejected(self, generate):
        """Resource names with a trailing newline are rejected."""
        with pytest.raises(ValueError):
            generate()


@pytest.mark.parametrize('tool_class', [EsmTool, PollerEsmTool], ids=['esm', 'poller'])
class TestEsmGuidanceChecks:
    """Both ESM guidance tools check values that end up in generated policies and templates."""

    @staticmethod
    def make(tool_class):
        """Build the tool with a mocked MCP server."""
        return tool_class(MagicMock())

    def test_valid_msk_values_pass(self, tool_class):
        """Ordinary values are still accepted."""
        tool = self.make(tool_class)
        assert tool._validate_aws_parameters(REGION, ACCOUNT, 'my-cluster', '*', 'aws') == {}

    @pytest.mark.parametrize(
        'field,args',
        [
            ('region', (REGION + '\n', ACCOUNT, 'my-cluster', '*')),
            ('account', (REGION, ACCOUNT + '\n', 'my-cluster', '*')),
            ('cluster_name', (REGION, ACCOUNT, 'my-cluster\n', '*')),
            ('cluster_uuid', (REGION, ACCOUNT, 'my-cluster', 'abc-123\n')),
        ],
    )
    def test_msk_value_with_trailing_newline_rejected(self, tool_class, field, args):
        """Each MSK policy value with a trailing newline is rejected."""
        tool = self.make(tool_class)
        assert field in tool._validate_aws_parameters(*args, 'aws')

    async def test_security_group_with_trailing_newline_rejected(self, tool_class):
        """A security group id with a trailing newline is rejected."""
        tool = self.make(tool_class)
        result = await tool.esm_msk_security_group_tool(
            AsyncMock(), security_group_id=SG_ID + '\n'
        )
        assert 'error' in result


class TestEsmPolicyToolChecks:
    """The SQS and self-managed Kafka policy tools return an error for bad values."""

    @pytest.fixture
    def tool(self):
        """Build the tool with a mocked MCP server."""
        return EsmTool(MagicMock())

    async def test_valid_sqs_values_pass(self, tool):
        """Ordinary values still produce a policy."""
        result = await tool.esm_sqs_policy_tool(
            AsyncMock(), region=REGION, account=ACCOUNT, queue_name='my-queue', partition='aws'
        )
        assert 'error' not in result

    @pytest.mark.parametrize(
        'field,region,account,queue_name',
        [
            ('region', REGION + '\n', ACCOUNT, 'my-queue'),
            ('account', REGION, ACCOUNT + '\n', 'my-queue'),
            ('queue_name', REGION, ACCOUNT, 'my-queue\n'),
        ],
    )
    async def test_sqs_value_with_trailing_newline_rejected(
        self, tool, field, region, account, queue_name
    ):
        """Each SQS policy value with a trailing newline is rejected."""
        result = await tool.esm_sqs_policy_tool(
            AsyncMock(), region=region, account=account, queue_name=queue_name, partition='aws'
        )
        assert field in result['details']

    @pytest.mark.parametrize(
        'field,region,account',
        [('region', REGION + '\n', ACCOUNT), ('account', REGION, ACCOUNT + '\n')],
    )
    async def test_kafka_value_with_trailing_newline_rejected(self, tool, field, region, account):
        """Each self-managed Kafka policy value with a trailing newline is rejected."""
        result = await tool.esm_self_managed_kafka_policy_tool(
            AsyncMock(), region=region, account=account, partition='aws'
        )
        assert field in result['details']

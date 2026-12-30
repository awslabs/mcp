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

"""The tool schemas the AI sees (PT-8, DA-9, DOC-6)."""

import pytest
from awslabs.postgres_mcp_server import server


@pytest.fixture(scope='module')
async def schemas():
    """Input schemas of the registered MCP tools, by tool name."""
    tools = await server.mcp.list_tools()
    return {tool.name: tool.input_schema for tool in tools}


@pytest.mark.parametrize('tool', ['connect_to_database', 'run_query', 'get_table_schema'])
async def test_db_endpoint_is_optional_and_says_to_leave_it_empty_for_rds_api(schemas, tool):
    """DA-9."""
    schema = schemas[tool]
    assert 'db_endpoint' not in schema['required']
    prop = schema['properties']['db_endpoint']
    assert prop['default'] == ''
    assert 'Leave empty for RDS_API' in prop['description']


async def test_connect_port_is_optional_and_must_be_omitted_for_rds_api(schemas):
    """PT-8."""
    schema = schemas['connect_to_database']
    assert 'port' not in schema['required']
    prop = schema['properties']['port']
    assert prop['default'] is None
    assert 'Must be omitted for RDS_API' in prop['description']


async def test_connect_rds_proxy_must_be_omitted_for_rds_api(schemas):
    """PT-2 as documented to the AI."""
    prop = schemas['connect_to_database']['properties']['rds_proxy']
    assert 'Must be omitted for RDS_API' in prop['description']


async def test_connect_has_no_secret_or_user_parameter(schemas):
    """The AI can never choose the credentials."""
    names = set(schemas['connect_to_database']['properties'])
    assert not {n for n in names if 'secret' in n or 'user' in n or 'password' in n}


async def test_is_database_connected_describes_the_empty_endpoint_rule(schemas):
    """DA-5a."""
    prop = schemas['is_database_connected']['properties']['db_endpoint']
    assert 'RDS_API' in prop['description']


def test_create_cluster_docstring_describes_the_new_results():
    """DOC-6."""
    doc = ' '.join((server.create_cluster.__doc__ or '').split())
    assert 'saves no connection' in doc
    assert 'master secret ARN' in doc
    assert '--secret_arn <cluster>=<arn>' in doc

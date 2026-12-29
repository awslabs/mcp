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


"""Every tool parameter must reach the MCP input schema with a description.

FastMCP from the MCP Python SDK does not read docstrings, so a parameter that is only
documented in its function's docstring shows up in tools/list with a name and a type
and nothing else.
"""

import pytest
from awslabs.aws_iot_sitewise_mcp_server.tools import (
    sitewise_access,
    sitewise_asset_models,
    sitewise_assets,
    sitewise_computation_models,
    sitewise_data,
    sitewise_executions,
    sitewise_gateways,
    sitewise_metadata_transfer,
    timestamp_tools,
)
from mcp.server.fastmcp.tools import Tool


MODULES = [
    sitewise_access,
    sitewise_asset_models,
    sitewise_assets,
    sitewise_computation_models,
    sitewise_data,
    sitewise_executions,
    sitewise_gateways,
    sitewise_metadata_transfer,
    timestamp_tools,
]

TOOLS = [value for module in MODULES for value in vars(module).values() if isinstance(value, Tool)]


def test_tools_are_found():
    """Guard against the list below being empty if the modules change shape."""
    assert len(TOOLS) > 50


@pytest.mark.parametrize('tool', TOOLS, ids=lambda tool: tool.name)
def test_every_parameter_has_a_description(tool):
    """Each property in the tool's input schema carries a non-empty description."""
    properties = tool.parameters.get('properties', {})
    missing = [
        name
        for name, schema in properties.items()
        if not str(schema.get('description', '')).strip()
    ]
    assert missing == [], f'{tool.name}: parameters without a description: {missing}'

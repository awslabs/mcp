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
"""Tests for strict tool-argument validation (issue awslabs/mcp#5364)."""

import pytest
from awslabs.aws_documentation_mcp_server.strict_args import StrictMCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field


@pytest.fixture
def server() -> StrictMCPServer:
    mcp = StrictMCPServer('strict-test-server')

    @mcp.tool()
    async def read_documentation(
        ctx: Context,
        url: str = Field(description='URL of the doc page'),
        max_length: int = Field(default=5000, gt=0),
        start_index: int = Field(default=0, ge=0),
    ) -> str:
        return f'{url}|{max_length}|{start_index}'

    @mcp.tool()
    async def search_documentation(
        ctx: Context,
        search_phrase: str = Field(description='Query'),
        limit: int = Field(default=10, gt=0),
    ) -> str:
        return f'{search_phrase}|{limit}'

    return mcp


def _get_tool(server: StrictMCPServer, name: str):
    tool = server._tool_manager.get_tool(name)
    assert tool is not None
    return tool


class TestUnknownArgumentsRejected:
    def test_misspelled_scalar_raises(self, server: StrictMCPServer) -> None:
        tool = _get_tool(server, 'search_documentation')
        with pytest.raises(Exception) as exc_info:
            tool.fn_metadata.validate_arguments({'search_phrase': 'q', 'limits': 2})
        msg = str(exc_info.value)
        assert "'limits'" in msg
        assert "'limit'" in msg  # suggestion
        assert 'search_phrase' in msg  # valid-names list

    def test_wrong_casing_raises(self, server: StrictMCPServer) -> None:
        tool = _get_tool(server, 'read_documentation')
        with pytest.raises(Exception) as exc_info:
            tool.fn_metadata.validate_arguments(
                {'url': 'https://docs.aws.amazon.com/x.html', 'maxLength': 300}
            )
        msg = str(exc_info.value)
        assert "'maxLength'" in msg
        assert "'max_length'" in msg

    def test_multiple_unknowns_all_reported(self, server: StrictMCPServer) -> None:
        tool = _get_tool(server, 'read_documentation')
        with pytest.raises(Exception) as exc_info:
            tool.fn_metadata.validate_arguments(
                {'url': 'https://docs.aws.amazon.com/x.html', 'foo': 1, 'bar': 2}
            )
        msg = str(exc_info.value)
        assert 'foo' in msg
        assert 'bar' in msg


class TestKnownArgumentsAccepted:
    def test_all_declared_args_pass(self, server: StrictMCPServer) -> None:
        tool = _get_tool(server, 'read_documentation')
        validated = tool.fn_metadata.validate_arguments(
            {'url': 'https://docs.aws.amazon.com/x.html', 'max_length': 300, 'start_index': 0}
        )
        assert validated['max_length'] == 300

    def test_defaults_apply_when_only_required_given(self, server: StrictMCPServer) -> None:
        tool = _get_tool(server, 'read_documentation')
        validated = tool.fn_metadata.validate_arguments(
            {'url': 'https://docs.aws.amazon.com/x.html'}
        )
        assert validated['max_length'] == 5000
        assert validated['start_index'] == 0


class TestEndToEndToolError:
    """Tool.run must surface unknown-arg rejections as ToolError, not UnexpectedToolError.

    This guards against a regression where our strict validator raises something
    the SDK would classify as a crash. The caller must see the validation
    message (so an agent can self-correct), not a generic ``Error executing
    tool`` with no detail.
    """

    @pytest.mark.asyncio
    async def test_misspelled_arg_surfaces_as_tool_error(self, server: StrictMCPServer) -> None:
        tool = _get_tool(server, 'search_documentation')

        with pytest.raises(ToolError) as exc_info:
            await tool.run(
                {'search_phrase': 'q', 'limits': 2},
                context=Context(),
            )
        msg = str(exc_info.value)
        assert 'search_documentation' in msg
        assert "'limits'" in msg
        assert "'limit'" in msg

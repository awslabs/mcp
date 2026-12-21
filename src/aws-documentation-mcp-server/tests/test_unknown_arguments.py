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
"""Tests for rejecting unrecognized tool argument names."""

import pytest
from awslabs.aws_documentation_mcp_server import server_aws, server_aws_cn
from awslabs.aws_documentation_mcp_server.models import SearchTableResponse
from mcp import Client
from unittest.mock import AsyncMock, MagicMock, patch


URL = 'https://docs.aws.amazon.com/lambda/latest/dg/welcome.html'


def _html_response(url: str, html: str) -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.url = url
    response.text = html
    response.headers = {'content-type': 'text/html'}
    return response


def _text(result) -> str:
    return ''.join(getattr(block, 'text', '') for block in result.content)


class TestRejectUnknownArguments:
    """Misspelled argument names must fail loudly instead of being silently dropped."""

    @pytest.mark.asyncio
    async def test_read_documentation_rejects_near_miss_max_length(self):
        """A `maxLength` typo must be reported, not ignored."""
        html = '<html><body><main><h1>Welcome</h1><p>' + 'x' * 1000 + '</p></main></body></html>'
        with patch('httpx.AsyncClient.get', new_callable=AsyncMock) as mock_get:
            mock_get.return_value = _html_response(URL, html)
            async with Client(server_aws.mcp) as client:
                result = await client.call_tool(
                    'read_documentation', {'url': URL, 'maxLength': 300}
                )

        assert result.is_error is True
        message = _text(result)
        assert 'maxLength' in message
        assert 'Valid arguments:' in message
        assert 'max_length' in message
        assert 'url' in message
        assert 'start_index' in message
        mock_get.assert_not_called()

    @pytest.mark.asyncio
    async def test_search_documentation_rejects_near_miss_limit(self):
        """A `limits` typo must be reported, not ignored."""
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            'queryId': 'q',
            'suggestions': [
                {
                    'textExcerptSuggestion': {
                        'title': 'Result 1',
                        'link': 'https://docs.aws.amazon.com/r1.html',
                        'summary': 'Summary',
                    }
                }
            ],
            'facets': {},
        }
        with patch('httpx.AsyncClient.post', new_callable=AsyncMock) as mock_post:
            mock_post.return_value = response
            async with Client(server_aws.mcp) as client:
                result = await client.call_tool(
                    'search_documentation', {'search_phrase': 'lambda', 'limits': 2}
                )

        assert result.is_error is True
        message = _text(result)
        assert 'limits' in message
        assert 'Valid arguments:' in message
        assert 'search_phrase' in message
        assert 'limit' in message
        mock_post.assert_not_called()

    @pytest.mark.asyncio
    async def test_valid_max_length_still_works(self):
        """Valid arguments keep their existing behavior."""
        html = '<html><body><main><h1>Welcome</h1><p>' + 'x' * 1000 + '</p></main></body></html>'
        with patch('httpx.AsyncClient.get', new_callable=AsyncMock) as mock_get:
            mock_get.return_value = _html_response(URL, html)
            async with Client(server_aws.mcp) as client:
                result = await client.call_tool(
                    'read_documentation', {'url': URL, 'max_length': 300}
                )

        assert result.is_error is not True
        text = _text(result)
        assert 'Welcome' in text
        assert len(text) < len(html)
        mock_get.assert_called_once()

    @pytest.mark.asyncio
    async def test_read_sections_rejects_unknown_argument(self):
        """read_sections rejects a near-miss argument before fetching."""
        with patch.object(
            server_aws, 'read_sections_impl', new=AsyncMock(return_value='ok')
        ) as mock_impl:
            async with Client(server_aws.mcp) as client:
                result = await client.call_tool(
                    'read_sections',
                    {'url': URL, 'section_titles': ['Overview'], 'title': 'Overview'},
                )

        assert result.is_error is True
        message = _text(result)
        assert 'title' in message
        assert 'section_titles' in message
        mock_impl.assert_not_called()

    @pytest.mark.asyncio
    async def test_search_table_rejects_unknown_argument(self):
        """search_table rejects a near-miss argument before fetching."""
        response = SearchTableResponse(
            url=URL,
            section_title='',
            query='q',
            tables_searched=0,
            tables_with_matches=0,
            results=[],
        )
        with patch.object(
            server_aws, 'search_table_impl', new=AsyncMock(return_value=response)
        ) as mock_impl:
            async with Client(server_aws.mcp) as client:
                result = await client.call_tool(
                    'search_table', {'url': URL, 'query': 'q', 'maxRows': 5}
                )

        assert result.is_error is True
        message = _text(result)
        assert 'maxRows' in message
        assert 'max_rows' in message
        assert 'query' in message
        mock_impl.assert_not_called()

    @pytest.mark.asyncio
    async def test_recommend_rejects_unknown_argument(self):
        """Recommend rejects a near-miss argument before fetching."""
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {}
        with patch('httpx.AsyncClient.get', new_callable=AsyncMock) as mock_get:
            mock_get.return_value = response
            async with Client(server_aws.mcp) as client:
                result = await client.call_tool('recommend', {'url': URL, 'maxLength': 300})

        assert result.is_error is True
        message = _text(result)
        assert 'maxLength' in message
        assert 'Valid arguments:' in message
        mock_get.assert_not_called()

    @pytest.mark.asyncio
    async def test_china_read_documentation_rejects_unknown_argument(self):
        """The AWS China partition rejects unknown arguments too."""
        cn_url = 'https://docs.amazonaws.cn/en_us/lambda/latest/dg/welcome.html'
        with patch.object(
            server_aws_cn, 'read_documentation_impl', new=AsyncMock(return_value='ok')
        ) as mock_impl:
            async with Client(server_aws_cn.mcp) as client:
                result = await client.call_tool(
                    'read_documentation', {'url': cn_url, 'maxLength': 300}
                )

        assert result.is_error is True
        message = _text(result)
        assert 'maxLength' in message
        assert 'max_length' in message
        mock_impl.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_available_services_rejects_unknown_argument(self):
        """A tool with no parameters rejects any argument."""
        page = _html_response(
            'https://docs.amazonaws.cn/en_us/aws/latest/userguide/services.html',
            '<html><body><main><p>Services</p></main></body></html>',
        )
        toc = MagicMock()
        toc.status_code = 200
        toc.json.return_value = {
            'contents': [
                {
                    'title': 'Documentation by Service',
                    'href': 'services.html',
                    'contents': [{'title': 'Amazon S3', 'href': 's3.html'}],
                }
            ]
        }
        with patch('httpx.AsyncClient.get', new_callable=AsyncMock) as mock_get:
            mock_get.side_effect = [page, toc]
            async with Client(server_aws_cn.mcp) as client:
                result = await client.call_tool('get_available_services', {'region': 'us-east-1'})

        assert result.is_error is True
        message = _text(result)
        assert 'region' in message
        assert 'Valid arguments: none' in message
        mock_get.assert_not_called()

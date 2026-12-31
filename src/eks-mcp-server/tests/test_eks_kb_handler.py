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
"""Tests for the EKSKnowledgeBaseHandler class."""

import pytest
import requests
from awslabs.eks_mcp_server.eks_kb_handler import EKSKnowledgeBaseHandler
from unittest.mock import MagicMock, patch


@pytest.fixture
def mock_mcp():
    """Create a mock MCP server."""
    return MagicMock()


class TestEKSKnowledgeBaseHandler:
    """Tests for the EKSKnowledgeBaseHandler class."""

    @pytest.mark.asyncio
    @patch('awslabs.eks_mcp_server.eks_kb_handler.AWSSigV4')
    async def test_search_eks_troubleshoot_guide_success(self, mock_aws_auth, mock_mcp):
        # Create a mock for AWSSigV4 to prevent AWS credential access
        mock_auth_instance = MagicMock()
        mock_aws_auth.return_value = mock_auth_instance

        handler = EKSKnowledgeBaseHandler(mock_mcp)
        expected_response = 'troubleshooting steps'
        with patch('awslabs.eks_mcp_server.eks_kb_handler.requests.post') as mock_post:
            mock_resp = MagicMock()
            mock_resp.text = expected_response
            mock_resp.raise_for_status = MagicMock()
            mock_post.return_value = mock_resp

            result = await handler.search_eks_troubleshoot_guide('test query')
            assert not result.is_error
            assert result.content[0].text == expected_response
            mock_post.assert_called_once()

            # Verify that AWSSigV4 was initialized with the correct parameters
            mock_aws_auth.assert_called_once_with('eks-mcpserver', region='us-west-2')

    @pytest.mark.asyncio
    @patch('awslabs.eks_mcp_server.eks_kb_handler.AWSSigV4')
    async def test_search_eks_troubleshoot_guide_error(self, mock_aws_auth, mock_mcp):
        # Create a mock for AWSSigV4 to prevent AWS credential access
        mock_auth_instance = MagicMock()
        mock_aws_auth.return_value = mock_auth_instance

        handler = EKSKnowledgeBaseHandler(mock_mcp)
        with patch('awslabs.eks_mcp_server.eks_kb_handler.requests.post') as mock_post:
            mock_post.side_effect = Exception('network error')
            result = await handler.search_eks_troubleshoot_guide('test query')
            assert result.is_error
            assert 'Error: network error' in result.content[0].text

    @pytest.mark.asyncio
    @patch('awslabs.eks_mcp_server.eks_kb_handler.AWSSigV4')
    async def test_search_eks_troubleshoot_guide_timeout(self, mock_aws_auth, mock_mcp):
        # Create a mock for AWSSigV4 to prevent AWS credential access
        mock_auth_instance = MagicMock()
        mock_aws_auth.return_value = mock_auth_instance

        handler = EKSKnowledgeBaseHandler(mock_mcp)
        with patch('awslabs.eks_mcp_server.eks_kb_handler.requests.post') as mock_post:
            mock_post.side_effect = requests.ReadTimeout('Read timed out.')
            result = await handler.search_eks_troubleshoot_guide('test query')
            assert result.is_error
            assert 'Error: Read timed out.' in result.content[0].text
            # Without a timeout, requests waits forever for an endpoint that does not answer
            assert mock_post.call_args.kwargs.get('timeout')

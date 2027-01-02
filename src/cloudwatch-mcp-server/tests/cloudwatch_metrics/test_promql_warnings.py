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
"""Exercise warning propagation through HTTP and MCP serialization."""

import json
import pytest
import requests
import threading
from awslabs.cloudwatch_mcp_server.cloudwatch_metrics.promql_client import PromQLClient
from awslabs.cloudwatch_mcp_server.cloudwatch_metrics.tools import CloudWatchMetricsTools
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from mcp.server.mcpserver import MCPServer
from urllib.parse import urlsplit


@pytest.mark.asyncio
async def test_warnings_through_mcp(monkeypatch):
    """Keep service warnings in each serialized tool result."""
    response = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(response).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    original_send = requests.Session.send

    def send_local(session, request, **kwargs):
        parsed = urlsplit(request.url)
        request.url = f'http://127.0.0.1:{server.server_port}{parsed.path}?{parsed.query}'
        return original_send(session, request, **kwargs)

    monkeypatch.setattr(requests.Session, 'send', send_local)
    monkeypatch.setenv('AWS_ACCESS_KEY_ID', 'test')
    monkeypatch.setenv('AWS_SECRET_ACCESS_KEY', 'test')
    monkeypatch.delenv('AWS_PROFILE', raising=False)
    mcp = MCPServer('test')
    CloudWatchMetricsTools().register(mcp)
    warnings = ['truncated', 'partial data']
    cases = [
        (
            'execute_promql_query',
            {'query': 'up'},
            {'resultType': 'vector', 'result': []},
            {'resultType': 'vector', 'result': []},
        ),
        (
            'execute_promql_range_query',
            {'query': 'up', 'start': '1', 'end': '2', 'step': '1'},
            {'resultType': 'matrix', 'result': []},
            {'resultType': 'matrix', 'result': []},
        ),
        ('get_promql_series', {'match': ['up']}, [{'job': 'api'}], {'series': [{'job': 'api'}]}),
        ('get_promql_labels', {}, ['z', 'a'], {'labels': ['a', 'z']}),
        ('get_promql_label_values', {'label_name': 'job'}, ['z', 'a'], {'values': ['a', 'z']}),
    ]
    try:
        for tool, arguments, data, expected in cases:
            response = {'status': 'success', 'data': data, 'warnings': warnings}
            result = await mcp.call_tool(tool, arguments)
            expected = {**expected, 'warnings': warnings}
            assert result.structured_content == expected, tool
            assert json.loads(result.content[0].text) == expected, tool

        response = {'status': 'success', 'data': ['z', 'a'], 'warnings': warnings}
        assert PromQLClient.make_request('label/job/values') == ['z', 'a']

        response = {'status': 'success', 'data': {'resultType': 'vector', 'result': []}}
        result = await mcp.call_tool('execute_promql_query', {'query': 'up'})
        assert result.structured_content == response['data']
        assert json.loads(result.content[0].text) == response['data']
    finally:
        server.shutdown()
        thread.join()
        server.server_close()

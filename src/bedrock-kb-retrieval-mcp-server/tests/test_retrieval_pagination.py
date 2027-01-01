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
"""Offline pagination tests using the Bedrock runtime service model."""

import boto3
import json
import pytest
from awslabs.bedrock_kb_retrieval_mcp_server.knowledgebases.retrieval import query_knowledge_base
from botocore.stub import Stubber
from unittest.mock import patch


def item(text):
    """Return a valid Retrieve result."""
    return {'content': {'type': 'TEXT', 'text': text}, 'score': 0.9}


@pytest.mark.parametrize(
    ('managed', 'pages', 'expected'),
    [
        (
            False,
            [([item('one')], 'a'), ([item('two'), item('three')], None)],
            ['one', 'two', 'three'],
        ),
        (
            True,
            [([item('one'), item('two')], 'a'), ([item('three')], None)],
            ['one', 'two', 'three'],
        ),
        (False, [([item('one')], 'a'), ([], 'b'), ([item('two')], None)], ['one', 'two']),
        (False, [([item('one'), item('two'), item('three')], 'unused')], ['one', 'two', 'three']),
        (
            False,
            [
                ([item('one'), {'content': {'type': 'IMAGE', 'byteContent': 'image'}}], 'a'),
                ([item('two'), item('extra')], 'unused'),
            ],
            ['one', 'two'],
        ),
    ],
    ids=['vector', 'managed', 'empty-intermediate', 'single-page-budget', 'images-and-overflow'],
)
async def test_retrieve_pages(managed, pages, expected):
    """Continue until exhaustion or the raw result budget, retaining request options."""
    client = boto3.client(
        'bedrock-agent-runtime',
        region_name='us-west-2',
        aws_access_key_id='test',
        aws_secret_access_key='test',  # pragma: allowlist secret
    )
    key = 'managedSearchConfiguration' if managed else 'vectorSearchConfiguration'
    config: dict = {'numberOfResults': 3}
    kwargs = {}
    if managed:
        config['filter'] = {'in': {'key': '_data_source_id', 'value': ['ds-1']}}
        config['rerankingConfiguration'] = {
            'type': 'BEDROCK_RERANKING_MODEL',
            'bedrockRerankingConfiguration': {
                'modelConfiguration': {
                    'modelArn': 'arn:aws:bedrock:us-west-2::foundation-model/amazon.rerank-v1:0'
                }
            },
        }
        kwargs = {'data_source_ids': ['ds-1'], 'user_id': 'user@example.com', 'reranking': True}
    request = {
        'knowledgeBaseId': 'ABCDEFGHIJ',
        'retrievalQuery': {'text': 'query'},
        'retrievalConfiguration': {key: config},
    }
    if managed:
        request['userContext'] = {'userId': 'user@example.com'}
    with (
        Stubber(client) as stubber,
        patch(
            'awslabs.bedrock_kb_retrieval_mcp_server.knowledgebases.retrieval.is_managed_knowledge_base',
            return_value=managed,
        ),
    ):
        token = None
        for results, next_token in pages:
            params = dict(request)
            if token:
                params['nextToken'] = token
            response = {'retrievalResults': results}
            if next_token:
                response['nextToken'] = next_token
            stubber.add_response('retrieve', response, params)
            token = next_token
        result = await query_knowledge_base(
            'query', 'ABCDEFGHIJ', client, number_of_results=3, **kwargs
        )
        stubber.assert_no_pending_responses()
    assert [json.loads(doc)['content']['text'] for doc in result.split('\n\n')] == expected


async def test_repeated_token_fails_without_extra_requests():
    """A token cycle must not cause unbounded requests or silent truncation."""
    client = boto3.client(
        'bedrock-agent-runtime',
        region_name='us-west-2',
        aws_access_key_id='test',
        aws_secret_access_key='test',  # pragma: allowlist secret
    )
    request = {
        'knowledgeBaseId': 'ABCDEFGHIJ',
        'retrievalQuery': {'text': 'query'},
        'retrievalConfiguration': {'vectorSearchConfiguration': {'numberOfResults': 3}},
    }
    with (
        Stubber(client) as stubber,
        patch(
            'awslabs.bedrock_kb_retrieval_mcp_server.knowledgebases.retrieval.is_managed_knowledge_base',
            return_value=False,
        ),
    ):
        stubber.add_response('retrieve', {'retrievalResults': [], 'nextToken': 'a'}, request)
        stubber.add_response(
            'retrieve', {'retrievalResults': [], 'nextToken': 'b'}, {**request, 'nextToken': 'a'}
        )
        stubber.add_response(
            'retrieve', {'retrievalResults': [], 'nextToken': 'a'}, {**request, 'nextToken': 'b'}
        )
        with pytest.raises(RuntimeError, match='repeated pagination token'):
            await query_knowledge_base('query', 'ABCDEFGHIJ', client, number_of_results=3)
        stubber.assert_no_pending_responses()


async def test_pages_after_unknown_type_retry():
    """Follow tokens using the configuration that succeeded after type discovery."""
    client = boto3.client(
        'bedrock-agent-runtime',
        region_name='us-west-2',
        aws_access_key_id='test',
        aws_secret_access_key='test',  # pragma: allowlist secret
    )
    request = {
        'knowledgeBaseId': 'ABCDEFGHIJ',
        'retrievalQuery': {'text': 'query'},
        'retrievalConfiguration': {'vectorSearchConfiguration': {'numberOfResults': 3}},
        'userContext': {'userId': 'user@example.com'},
    }
    managed_request = {
        **request,
        'retrievalConfiguration': {'managedSearchConfiguration': {'numberOfResults': 3}},
    }
    with (
        Stubber(client) as stubber,
        patch(
            'awslabs.bedrock_kb_retrieval_mcp_server.knowledgebases.retrieval.is_managed_knowledge_base',
            return_value=None,
        ),
        patch(
            'awslabs.bedrock_kb_retrieval_mcp_server.knowledgebases.retrieval.cache_knowledge_base_type'
        ),
    ):
        stubber.add_client_error(
            'retrieve',
            service_error_code='ValidationException',
            service_message='Use managedSearchConfiguration',
            expected_params=request,
        )
        stubber.add_response(
            'retrieve', {'retrievalResults': [item('one')], 'nextToken': 'a'}, managed_request
        )
        stubber.add_response(
            'retrieve',
            {'retrievalResults': [item('two')]},
            {**managed_request, 'nextToken': 'a'},
        )
        result = await query_knowledge_base(
            'query', 'ABCDEFGHIJ', client, number_of_results=3, user_id='user@example.com'
        )
        stubber.assert_no_pending_responses()
    assert [json.loads(doc)['content']['text'] for doc in result.split('\n\n')] == ['one', 'two']

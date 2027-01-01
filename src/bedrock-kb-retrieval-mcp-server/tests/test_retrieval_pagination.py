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
from awslabs.bedrock_kb_retrieval_mcp_server.knowledgebases import retrieval
from awslabs.bedrock_kb_retrieval_mcp_server.knowledgebases.retrieval import query_knowledge_base
from botocore.stub import Stubber


def item(text):
    """Return a valid Retrieve result."""
    return {'content': {'type': 'TEXT', 'text': text}, 'score': 0.9}


@pytest.fixture
def runtime():
    """Create a real runtime client with an offline response queue."""
    client = boto3.client(
        'bedrock-agent-runtime',
        region_name='us-west-2',
        aws_access_key_id='test',
        aws_secret_access_key='test',  # pragma: allowlist secret
    )
    with Stubber(client) as stubber:
        yield client, stubber
        stubber.assert_no_pending_responses()


@pytest.fixture
def retrieve_params():
    """Return the base Retrieve request."""
    return {
        'knowledgeBaseId': 'ABCDEFGHIJ',
        'retrievalQuery': {'text': 'query'},
        'retrievalConfiguration': {'vectorSearchConfiguration': {'numberOfResults': 3}},
    }


@pytest.mark.parametrize(
    ('managed', 'pages', 'expected'),
    [
        (
            False,
            [([item('one')], 'a'), ([], 'b'), ([item('two'), item('three')], None)],
            ['one', 'two', 'three'],
        ),
        (
            True,
            [([item('one'), item('two')], 'a'), ([item('three')], None)],
            ['one', 'two', 'three'],
        ),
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
    ids=['vector-empty-page', 'managed', 'single-page-budget', 'images-and-overflow'],
)
async def test_retrieve_pages(runtime, retrieve_params, monkeypatch, managed, pages, expected):
    """Continue until exhaustion or the raw result budget, retaining request options."""
    client, stubber = runtime
    monkeypatch.setattr(retrieval, 'is_managed_knowledge_base', lambda *_: managed)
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
    retrieve_params['retrievalConfiguration'] = {key: config}
    if managed:
        retrieve_params['userContext'] = {'userId': 'user@example.com'}
    token = None
    for results, next_token in pages:
        params = dict(retrieve_params)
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
    assert [json.loads(doc)['content']['text'] for doc in result.split('\n\n')] == expected


async def test_repeated_token_fails_without_extra_requests(runtime, retrieve_params, monkeypatch):
    """A token cycle must not cause unbounded requests or silent truncation."""
    client, stubber = runtime
    monkeypatch.setattr(retrieval, 'is_managed_knowledge_base', lambda *_: False)
    stubber.add_response('retrieve', {'retrievalResults': [], 'nextToken': 'a'}, retrieve_params)
    stubber.add_response(
        'retrieve',
        {'retrievalResults': [], 'nextToken': 'b'},
        {**retrieve_params, 'nextToken': 'a'},
    )
    stubber.add_response(
        'retrieve',
        {'retrievalResults': [], 'nextToken': 'a'},
        {**retrieve_params, 'nextToken': 'b'},
    )
    with pytest.raises(RuntimeError, match='repeated pagination token'):
        await query_knowledge_base('query', 'ABCDEFGHIJ', client, number_of_results=3)


async def test_pages_after_unknown_type_retry(runtime, retrieve_params, monkeypatch):
    """Follow tokens using the configuration that succeeded after type discovery."""
    client, stubber = runtime
    monkeypatch.setattr(retrieval, 'is_managed_knowledge_base', lambda *_: None)
    monkeypatch.setattr(retrieval, 'cache_knowledge_base_type', lambda *_: None)
    retrieve_params['userContext'] = {'userId': 'user@example.com'}
    managed_request = {
        **retrieve_params,
        'retrievalConfiguration': {'managedSearchConfiguration': {'numberOfResults': 3}},
    }
    stubber.add_client_error(
        'retrieve',
        service_error_code='ValidationException',
        service_message='Use managedSearchConfiguration',
        expected_params=retrieve_params,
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
    assert [json.loads(doc)['content']['text'] for doc in result.split('\n\n')] == ['one', 'two']

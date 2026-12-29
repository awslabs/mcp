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

"""Tests for how the index recommenders read query text and existing index policies."""

import json
import pytest
import time
from awslabs.cloudwatch_mcp_server.cloudwatch_logs.index_recommender import (
    recommend_indexes_account,
    recommend_indexes_loggroup,
)
from unittest.mock import AsyncMock, MagicMock, patch


@pytest.fixture
def logs_client():
    """Logs client mock with no index policies."""
    client = MagicMock()
    client.describe_account_policies.return_value = {'accountPolicies': []}
    client.describe_index_policies.return_value = {'indexPolicies': []}
    client.describe_log_groups.return_value = {'logGroups': []}
    client.start_query.return_value = {'queryId': 'q'}
    client.get_query_results.return_value = {'status': 'Complete', 'results': []}
    with patch('awslabs.cloudwatch_mcp_server.aws_common.Session') as session:
        session.return_value.client.return_value = client
        yield client


def _history(client, query, log_groups=('lg',)):
    client.describe_queries.return_value = {
        'queries': [
            {'queryString': query, 'logGroupName': name, 'createTime': int(time.time() * 1000)}
            for name in log_groups
        ]
    }


def _account_policy(fields, criteria=None, key='Fields'):
    document = {key: fields if key == 'Fields' else {f: {'type': 'FIELD_INDEX'} for f in fields}}
    policy = {'policyName': 'p', 'policyDocument': json.dumps(document)}
    if criteria:
        policy['selectionCriteria'] = criteria
    return policy


async def _equality_counts(client, query):
    """Return {recommended field: equality filter count} for a one-query history."""
    _history(client, query)
    result = await recommend_indexes_account(AsyncMock())
    return {
        r.field_name: r.filter_equality_count
        for group in result.log_group_results
        for r in group.recommendations
    }


@pytest.mark.parametrize(
    'query,expected',
    [
        # aliases
        (
            'filter level = "E" | stats count(*) as errorCount by svc | sort errorCount desc',
            {'level': 1, 'svc': 0},
        ),
        ('parse @message "user=*, st=*" as usr, st | filter usr = "bob"', {}),
        (
            'filter @message like /x/ | stats count(*) as total by bin(1h) | sort total desc',
            {},
        ),
        ('filter status = 5 | stats count(*) as status by svc', {'status': 1, 'svc': 0}),
        (
            'SELECT status AS status, COUNT(*) AS n FROM `lg` WHERE status = 5 '
            'GROUP BY status ORDER BY n',
            {'status': 1},
        ),
        ('SOURCE `lg` | where a = 1 | stats count() as n by svc | sort n', {'a': 1, 'svc': 0}),
        # compound filters and literals
        ('filter (orderId = "abc" or userId = "bob")', {'orderId': 1, 'userId': 1}),
        ('filter level = "E" and orderId in ["a","b"]', {'level': 1, 'orderId': 1}),
        ('filter msg = "ticket #42" and orderId = "abc"', {'msg': 1, 'orderId': 1}),
        (
            'filter path = "/prod" and orderId = "abc" and dest = "/x"',
            {'path': 1, 'orderId': 1, 'dest': 1},
        ),
        (
            "SELECT msg FROM `lg` WHERE path = '/x' AND orderId = 'a--b' AND dest = '/y'",
            {'msg': 0, 'path': 1, 'orderId': 1, 'dest': 1},
        ),
        ('filter status>=500', {'status': 0}),
        (
            'fields latency/1000 | filter url = "/x" and orderId = "1"',
            {'latency': 0, 'url': 1, 'orderId': 1},
        ),
        ('filter a="x" and latency>5', {'a': 1, 'latency': 0}),
        ('SOURCE `lg` | where (a = 1 or b in [2]) and c!=3', {'a': 1, 'b': 1, 'c': 0}),
        # clauses followed by a new line
        (
            'fields @timestamp, userId, requestId2\n| sort @timestamp desc',
            {'userId': 0, 'requestId2': 0},
        ),
        ('stats count(*) by serviceName\n| limit 5', {'serviceName': 0}),
        ('fields userId,\n  orderId\n| limit 5', {'userId': 0, 'orderId': 0}),
        ('SELECT a FROM `lg` GROUP BY a,\n b', {'a': 0, 'b': 0}),
        # regex operator
        ('filter path =~ /api/', {'path': 0}),
        ('filter a = 1 and path =~ /api/', {'a': 1, 'path': 0}),
    ],
)
async def test_fields_read_from_query(logs_client, query, expected):
    """Only log fields are recommended, with their equality filters counted."""
    assert await _equality_counts(logs_client, query) == expected


class TestAccountPolicies:
    """Account index policies apply to the log groups they select."""

    async def test_prefix_scoped_policy(self, logs_client):
        """A LogGroupNamePrefix policy does not index fields of other log groups."""
        _history(logs_client, 'filter orderId = "a"', ('/app/orders', '/other/orders'))
        logs_client.describe_account_policies.return_value = {
            'accountPolicies': [_account_policy(['orderId'], 'LogGroupNamePrefix="/app/"')]
        }

        result = await recommend_indexes_account(AsyncMock())

        by_name = {r.log_group: r for r in result.log_group_results}
        assert [f.field_name for f in by_name['/app/orders'].already_indexed] == ['orderId']
        assert [r.field_name for r in by_name['/other/orders'].recommendations] == ['orderId']
        assert result.warnings == []

    async def test_data_source_policy_is_not_assumed(self, logs_client):
        """A data source scope cannot be matched to a log group, so it is reported."""
        _history(logs_client, 'filter orderId = "a"')
        logs_client.describe_account_policies.return_value = {
            'accountPolicies': [
                _account_policy(
                    ['orderId'], 'DataSourceName="amazon_vpc" AND DataSourceType="flow"'
                )
            ]
        }

        result = await recommend_indexes_account(AsyncMock())

        assert [r.field_name for r in result.log_group_results[0].recommendations] == ['orderId']
        assert 'DataSourceName' in result.warnings[0]

    async def test_all_pages_are_read(self, logs_client):
        """Policies on a later page count as well."""
        _history(logs_client, 'filter a = 1 and b = 2')
        logs_client.describe_account_policies.side_effect = [
            {'accountPolicies': [_account_policy(['a'])], 'nextToken': 't'},
            {'accountPolicies': [_account_policy(['b'])]},
        ]

        result = await recommend_indexes_account(AsyncMock())

        assert result.log_group_results[0].recommendations == []
        assert logs_client.describe_account_policies.call_args.kwargs['nextToken'] == 't'

    async def test_fields_v2(self, logs_client):
        """Fields declared under FieldsV2 are indexed."""
        _history(logs_client, 'filter orderId = "a"')
        logs_client.describe_account_policies.return_value = {
            'accountPolicies': [_account_policy(['orderId'], key='FieldsV2')]
        }

        result = await recommend_indexes_account(AsyncMock())

        assert [f.field_name for f in result.log_group_results[0].already_indexed] == ['orderId']


async def test_log_group_fields_v2(logs_client):
    """The single log group tool reads FieldsV2 too."""
    _history(logs_client, 'filter orderId = "a"')
    logs_client.describe_index_policies.return_value = {
        'indexPolicies': [
            {
                'source': 'LOG_GROUP',
                'policyDocument': json.dumps({'FieldsV2': {'orderId': {'type': 'FIELD_INDEX'}}}),
            }
        ]
    }

    result = await recommend_indexes_loggroup(AsyncMock(), log_group_identifier='lg')

    assert [f.field_name for f in result.already_indexed] == ['orderId']
    assert result.recommendations == []

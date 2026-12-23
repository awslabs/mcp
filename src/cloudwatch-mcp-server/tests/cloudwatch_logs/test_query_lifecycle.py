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

"""Tests for query cancellation, log group ARNs and timestamp parsing."""

import asyncio
import datetime
import pytest
from awslabs.cloudwatch_mcp_server.cloudwatch_logs import cwl_insights_batch
from awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch import (
    execute_cwl_insights_batch,
)
from awslabs.cloudwatch_mcp_server.cloudwatch_logs.tools import CloudWatchLogsTools
from botocore.exceptions import ClientError
from unittest.mock import AsyncMock, MagicMock, patch


ARN = 'arn:aws:logs:us-east-1:123456789012:log-group:/aws/ecs/svc'
UTC = datetime.timezone.utc


@pytest.fixture
def logs_client():
    """Logs client mock serving both the query tools and the batch tool."""
    client = MagicMock()
    client.start_query.side_effect = [{'queryId': f'q{i}'} for i in range(1, 5)]
    client.get_query_results.return_value = {'status': 'Complete', 'results': []}
    cwl_insights_batch._region_contexts.clear()
    with (
        patch('awslabs.cloudwatch_mcp_server.aws_common.Session') as session,
        patch.object(cwl_insights_batch, '_POLL_INTERVAL', 0),
        patch.object(cwl_insights_batch, '_START_QUERY_INTERVAL', 0),
        patch.object(cwl_insights_batch, 'RETRY_BACKOFF_BASE', 0),
    ):
        session.return_value.client.return_value = client
        yield client


async def _query(start_time, end_time):
    return await CloudWatchLogsTools().execute_log_insights_query(
        AsyncMock(),
        log_group_names=['g'],
        log_group_identifiers=None,
        start_time=start_time,
        end_time=end_time,
        query_string='fields @message',
        limit=5,
        max_timeout=30,
    )


async def _batch(log_groups, start_time, end_time):
    return await execute_cwl_insights_batch(
        AsyncMock(),
        log_group_names=log_groups,
        regions=['us-east-1'],
        start_time=start_time,
        end_time=end_time,
        query_string='fields @message',
        max_timeout=5,
    )


async def _analyze(start_time, end_time):
    return await CloudWatchLogsTools().analyze_log_group(
        AsyncMock(), log_group_arn=ARN, start_time=start_time, end_time=end_time
    )


async def _cancel_while_polling(client, call, queries):
    client.get_query_results.return_value = {'status': 'Running'}
    task = asyncio.create_task(call)
    while client.get_query_results.call_count < queries:
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


class TestStopQuery:
    """A started query is stopped when nothing will read its results."""

    async def test_cancelled_query_is_stopped(self, logs_client):
        """Cancelling execute_log_insights_query stops the query."""
        await _cancel_while_polling(
            logs_client, _query('2025-01-01T00:00:00+00:00', '2025-01-01T01:00:00+00:00'), 1
        )

        logs_client.stop_query.assert_called_once_with(queryId='q1')

    async def test_failed_stop_keeps_the_cancellation(self, logs_client):
        """A StopQuery error does not replace the cancellation."""
        logs_client.stop_query.side_effect = RuntimeError('not running')

        await _cancel_while_polling(
            logs_client, _query('2025-01-01T00:00:00+00:00', '2025-01-01T01:00:00+00:00'), 1
        )

    async def test_cancelled_analysis_stops_both_queries(self, logs_client):
        """Cancelling analyze_log_group stops its two pattern queries."""
        logs_client.get_paginator.return_value.paginate.return_value = [{}]

        await _cancel_while_polling(
            logs_client, _analyze('2025-01-01T00:00:00+00:00', '2025-01-01T01:00:00+00:00'), 2
        )

        stopped = sorted(c.kwargs['queryId'] for c in logs_client.stop_query.call_args_list)
        assert stopped == ['q1', 'q2']

    async def test_batch_stops_query_before_retrying(self, logs_client):
        """A GetQueryResults error stops the first query before a second one starts."""
        throttled = ClientError(
            {'Error': {'Code': 'ThrottlingException', 'Message': 'slow down'}}, 'GetQueryResults'
        )
        logs_client.get_query_results.side_effect = [
            throttled,
            {'status': 'Complete', 'results': []},
        ]

        result = await _batch(['g'], '2025-01-01T00:00:00+00:00', '2025-01-01T01:00:00+00:00')

        assert result.summary.successful_chunks == 1
        logs_client.stop_query.assert_called_once_with(queryId='q1')


class TestBatchLogGroupArns:
    """ARNs do not match the logGroupNames pattern."""

    async def test_arns_are_sent_as_identifiers(self, logs_client):
        """ARNs, mixed with names, go to logGroupIdentifiers without a trailing asterisk."""
        await _batch(
            [f'{ARN}:*', 'plain-name'], '2025-01-01T00:00:00+00:00', '2025-01-01T01:00:00+00:00'
        )

        kwargs = logs_client.start_query.call_args.kwargs
        assert kwargs['logGroupIdentifiers'] == [ARN, 'plain-name']
        assert 'logGroupNames' not in kwargs

    async def test_names_are_still_sent_as_names(self, logs_client):
        """A list of plain names is unchanged."""
        await _batch(['a', 'b'], '2025-01-01T00:00:00+00:00', '2025-01-01T01:00:00+00:00')

        kwargs = logs_client.start_query.call_args.kwargs
        assert kwargs['logGroupNames'] == ['a', 'b']
        assert 'logGroupIdentifiers' not in kwargs


@pytest.mark.parametrize(
    'start_time,end_time',
    [
        ('2025-01-01T00:00:00', '2025-01-01T01:00:00'),
        ('2025-01-01T00:00:00Z', '2025-01-01T01:00:00Z'),
        ('2024-12-31T18:00:00-06:00', '2024-12-31T19:00:00-06:00'),
    ],
)
class TestTimestamps:
    """A missing offset means UTC, and 'Z' is accepted on every supported Python."""

    start_epoch = int(datetime.datetime(2025, 1, 1, tzinfo=UTC).timestamp())

    def _assert_window(self, logs_client):
        kwargs = logs_client.start_query.call_args.kwargs
        assert (kwargs['startTime'], kwargs['endTime']) == (
            self.start_epoch,
            self.start_epoch + 3600,
        )

    async def test_query(self, logs_client, start_time, end_time):
        """execute_log_insights_query queries the UTC window."""
        result = await _query(start_time, end_time)

        assert result['status'] == 'Complete'
        self._assert_window(logs_client)

    async def test_batch(self, logs_client, start_time, end_time):
        """execute_cwl_insights_batch queries the UTC window."""
        await _batch(['g'], start_time, end_time)

        self._assert_window(logs_client)

    async def test_analyze_log_group_with_anomaly(self, logs_client, start_time, end_time):
        """Anomaly times carry an offset, so the requested window must too."""
        first_seen = (self.start_epoch + 60) * 1000
        anomaly = {
            'anomalyDetectorArn': 'detector',
            'logGroupArnList': [ARN],
            'firstSeen': first_seen,
            'lastSeen': first_seen,
            'description': 'd',
            'priority': 'HIGH',
            'patternRegex': 'r',
            'patternString': 's',
            'logSamples': [],
            'histogram': {},
        }
        detector = {
            'anomalyDetectorArn': 'detector',
            'detectorName': 'n',
            'anomalyDetectorStatus': 'ANALYZING',
        }
        logs_client.get_paginator.return_value.paginate.side_effect = [
            [{'anomalyDetectors': [detector]}],
            [{'anomalies': [anomaly]}],
        ]

        result = await _analyze(start_time, end_time)

        assert len(result.log_anomaly_results.anomalies) == 1

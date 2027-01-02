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

"""Tests for the times quoted in alarm investigation suggestions."""

from awslabs.cloudwatch_mcp_server.cloudwatch_alarms.models import AlarmHistoryResponse
from awslabs.cloudwatch_mcp_server.cloudwatch_alarms.tools import CloudWatchAlarmsTools
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch


async def test_reason_times_are_utc():
    """Boto3 can return local-zone timestamps, and the reason text says UTC."""
    local = timezone(timedelta(hours=-5))
    history = [
        {
            'AlarmName': 'a',
            'AlarmType': 'MetricAlarm',
            'Timestamp': datetime(2025, 6, 18, 7, minute, tzinfo=local),
            'HistoryItemType': 'StateUpdate',
            'HistorySummary': 's',
            'HistoryData': '{"newState": {"stateValue": "ALARM"}}',
        }
        for minute in (0, 10)
    ]
    with patch('awslabs.cloudwatch_mcp_server.aws_common.Session') as session:
        client = session.return_value.client.return_value
        client.get_paginator.return_value.paginate.return_value = [{'AlarmHistoryItems': history}]
        client.describe_alarms.return_value = {'MetricAlarms': [{'AlarmName': 'a'}]}

        result = await CloudWatchAlarmsTools().get_alarm_history(ctx=AsyncMock(), alarm_name='a')

    assert isinstance(result, AlarmHistoryResponse)
    reasons = [s.reason for s in result.time_range_suggestions]
    assert 'state at 2025-06-18 12:00:00 UTC' in reasons[0]
    assert 'state at 2025-06-18 12:10:00 UTC' in reasons[1]
    assert 'between 2025-06-18 12:00:00 UTC and 2025-06-18 12:10:00 UTC' in reasons[2]

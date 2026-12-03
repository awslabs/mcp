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

"""Tests for the multi-region Logs Insights query tool."""

import asyncio
import pytest
import time
from awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch import (
    _CONCURRENCY_PER_REGION,
    MAX_CONCURRENCY_PER_REGION,
    MAX_POLL_INTERVAL,
    MAX_RECHUNK_DEPTH,
    MAX_START_QUERY_INTERVAL,
    MultiRegionQueryResult,
    _annotate_rows,
    _chunk_list,
    _convert_time,
    _get_region_context,
    _hit_output_limit,
    _is_splittable_failure,
    _region_contexts,
    _RegionContext,
    execute_cwl_insights_batch,
)
from awslabs.cloudwatch_mcp_server.cloudwatch_logs.tools import CloudWatchLogsTools
from botocore.exceptions import ClientError
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from unittest.mock import AsyncMock, MagicMock, patch


@pytest.fixture
def ctx():
    """Mock MCP context."""
    mock = AsyncMock()
    mock.info = AsyncMock()
    mock.warning = AsyncMock()
    mock.error = AsyncMock()
    return mock


@pytest.fixture(autouse=True)
def _fast_timers():
    """Zero out poll/start intervals so tests don't sleep."""
    with (
        patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch._POLL_INTERVAL',
            0,
        ),
        patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch._START_QUERY_INTERVAL',
            0,
        ),
    ):
        yield


def _make_logs_client(results=None, status='Complete'):
    """Build a mock logs client that returns *results* on get_query_results."""
    client = MagicMock()
    client.start_query.return_value = {'queryId': 'qid-1'}
    client.get_query_results.return_value = {
        'status': status,
        'results': [
            [
                {'field': '@timestamp', 'value': '2025-01-01T00:00:00Z'},
                {'field': '@message', 'value': msg},
            ]
            for msg in (results or ['hello'])
        ],
        'statistics': {'recordsMatched': 1.0, 'recordsScanned': 100.0},
    }
    client.stop_query.return_value = {}
    return client


class TestChunkList:
    """Tests for _chunk_list helper."""

    def test_exact_split(self):
        """Even split produces equal-sized chunks."""
        assert _chunk_list([1, 2, 3, 4], 2) == [[1, 2], [3, 4]]

    def test_remainder(self):
        """Uneven split produces a smaller trailing chunk."""
        assert _chunk_list([1, 2, 3], 2) == [[1, 2], [3]]

    def test_single_chunk(self):
        """List smaller than chunk size stays in one chunk."""
        assert _chunk_list([1], 50) == [[1]]

    def test_empty(self):
        """Empty list produces no chunks."""
        assert _chunk_list([], 50) == []


@pytest.mark.asyncio
class TestRegionContext:
    """Tests for _RegionContext rate-limiting."""

    async def test_default_concurrency_limit_enforced(self):
        """Default _RegionContext should cap simultaneous slot holders at _CONCURRENCY_PER_REGION."""
        rc = _RegionContext()
        assert rc.current_concurrency_limit() == _CONCURRENCY_PER_REGION

        hold = asyncio.Event()
        entered = 0
        extra_entered = asyncio.Event()

        async def hold_slot():
            nonlocal entered
            async with rc.acquire_slot():
                entered += 1
                await hold.wait()

        holders = [asyncio.create_task(hold_slot()) for _ in range(_CONCURRENCY_PER_REGION)]
        while entered < _CONCURRENCY_PER_REGION:
            await asyncio.sleep(0)

        async def extra_slot():
            async with rc.acquire_slot():
                extra_entered.set()

        extra = asyncio.create_task(extra_slot())
        await asyncio.sleep(0.02)
        assert not extra_entered.is_set()

        hold.set()
        await asyncio.gather(*holders, extra)
        assert extra_entered.is_set()

    async def test_custom_concurrency_limit_enforced(self):
        """_RegionContext should enforce custom concurrency limits without separate limiters."""
        rc = _RegionContext(concurrency_limit=2)
        assert rc.current_concurrency_limit() == 2

        hold = asyncio.Event()
        entered = 0
        third_entered = asyncio.Event()

        async def hold_slot():
            nonlocal entered
            async with rc.acquire_slot():
                entered += 1
                await hold.wait()

        holders = [asyncio.create_task(hold_slot()) for _ in range(2)]
        while entered < 2:
            await asyncio.sleep(0)

        async def third_slot():
            async with rc.acquire_slot():
                third_entered.set()

        third = asyncio.create_task(third_slot())
        await asyncio.sleep(0.02)
        assert not third_entered.is_set()

        hold.set()
        await asyncio.gather(*holders, third)
        assert third_entered.is_set()

    @pytest.mark.parametrize('bad_limit', [1.5, True, 0, MAX_CONCURRENCY_PER_REGION + 1])
    async def test_invalid_concurrency_limit_rejected(self, bad_limit):
        """Fractional, boolean, or out-of-range limits must fail before acquiring slots."""
        with pytest.raises(ValueError, match='concurrency_per_region must be an integer'):
            _RegionContext(concurrency_limit=bad_limit)  # type: ignore[arg-type]

        rc = _RegionContext()
        with pytest.raises(ValueError, match='concurrency_per_region must be an integer'):
            async with rc.acquire_slot(bad_limit):  # type: ignore[arg-type]
                pass

    async def test_pace_start_query_enforces_interval(self):
        """Successive pace_start_query calls should be spaced apart."""
        # Use a real (short) interval to verify pacing works.
        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch._START_QUERY_INTERVAL',
            0.2,
        ):
            rc = _RegionContext()
            await rc.pace_start_query()
            t0 = asyncio.get_running_loop().time()
            await rc.pace_start_query()
            t1 = asyncio.get_running_loop().time()
            assert t1 - t0 >= 0.1

    async def test_pace_start_query_custom_interval(self):
        """Custom start_query_interval should override _START_QUERY_INTERVAL."""
        rc = _RegionContext()
        await rc.pace_start_query(start_query_interval=0.15)
        t0 = asyncio.get_running_loop().time()
        await rc.pace_start_query(start_query_interval=0.15)
        t1 = asyncio.get_running_loop().time()
        assert t1 - t0 >= 0.1


@pytest.mark.asyncio
class TestMultiRegionQuery:
    """Tests for execute_cwl_insights_batch."""

    async def test_single_region_single_chunk(self, ctx):
        """Basic happy path: 1 region, <50 log groups."""
        client = _make_logs_client(['msg1', 'msg2'])
        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/aws/test/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @timestamp, @message | limit 10',
            )

        assert isinstance(result, MultiRegionQueryResult)
        assert result.summary.total_regions == 1
        assert result.summary.total_chunks == 1
        assert result.summary.successful_chunks == 1
        assert result.summary.failed_chunks == 0
        assert len(result.results) == 2
        assert all(r['_region'] == 'us-east-1' for r in result.results)

    async def test_multi_region(self, ctx):
        """Query dispatched to two regions."""
        client = _make_logs_client(['msg'])
        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/aws/test/g1'],
                regions=['us-east-1', 'eu-west-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @timestamp, @message | limit 10',
            )

        assert result.summary.total_regions == 2
        assert result.summary.total_chunks == 2
        assert result.summary.successful_chunks == 2
        regions_in_results = {r['_region'] for r in result.results}
        assert regions_in_results == {'us-east-1', 'eu-west-1'}

    async def test_chunking_over_50_log_groups(self, ctx):
        """More than 50 log groups should produce multiple chunks."""
        groups = [f'/aws/test/g{i}' for i in range(75)]
        client = _make_logs_client(['msg'])
        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=groups,
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @timestamp, @message | limit 10',
            )

        assert result.summary.total_log_groups == 75
        assert result.summary.total_chunks == 2
        assert result.summary.successful_chunks == 2

    async def test_account_label_annotation(self, ctx):
        """account_label should appear in _account field."""
        client = _make_logs_client(['msg'])
        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/aws/test/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @timestamp, @message',
                account_label='prod-123456789012',
            )

        assert all(r['_account'] == 'prod-123456789012' for r in result.results)

    async def test_no_account_label_omits_field(self, ctx):
        """When account_label is None, _account should not appear in results."""
        client = _make_logs_client(['msg'])
        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/aws/test/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
            )

        assert all('_account' not in r for r in result.results)

    async def test_retry_on_transient_failure(self, ctx):
        """First call raises, second succeeds → retried_chunks incremented."""
        client = MagicMock()
        call_count = 0

        def start_query_side_effect(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise Exception('Throttling')
            return {'queryId': 'qid-retry'}

        client.start_query.side_effect = start_query_side_effect
        client.get_query_results.return_value = {
            'status': 'Complete',
            'results': [[{'field': '@message', 'value': 'ok'}]],
            'statistics': {},
        }

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/aws/test/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=5,
            )

        assert result.summary.retried_chunks == 1
        assert result.summary.successful_chunks == 1
        assert len(result.results) == 1

    async def test_failure_after_retries(self, ctx):
        """All attempts fail → failed_chunks incremented, warning added."""
        client = MagicMock()
        client.start_query.side_effect = Exception('Permanent failure')

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/aws/test/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=5,
            )

        assert result.summary.failed_chunks == 1
        assert result.summary.successful_chunks == 0
        assert len(result.summary.warnings) > 0
        assert result.results == []

    async def test_rechunk_on_output_limit(self, ctx):
        """When results hit 10k records, the chunk should split the time range."""
        client = MagicMock()
        client.start_query.return_value = {'queryId': 'qid-big'}
        client.stop_query.return_value = {}

        call_count = 0

        def get_results_side_effect(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return {
                    'status': 'Complete',
                    'results': [
                        [{'field': '@message', 'value': f'row{i}'}] for i in range(10_000)
                    ],
                    'statistics': {},
                }
            return {
                'status': 'Complete',
                'results': [[{'field': '@message', 'value': 'sub-row'}]],
                'statistics': {},
            }

        client.get_query_results.side_effect = get_results_side_effect

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/aws/test/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=10,
            )

        assert result.summary.re_chunked >= 1
        assert len(result.summary.warnings) > 0

    async def test_rechunk_on_timeout(self, ctx):
        """When a chunk times out, it should split the time range."""
        client = MagicMock()
        client.start_query.return_value = {'queryId': 'qid-timeout'}
        client.stop_query.return_value = {}

        call_count = 0

        def get_results_side_effect(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return {'status': 'Timeout', 'results': [], 'statistics': {}}
            return {
                'status': 'Complete',
                'results': [[{'field': '@message', 'value': 'ok'}]],
                'statistics': {},
            }

        client.get_query_results.side_effect = get_results_side_effect

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/aws/test/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=10,
            )

        assert result.summary.re_chunked >= 1

    async def test_failed_status_does_not_rechunk(self, ctx):
        """A 'Failed' query (e.g. bad syntax) should NOT trigger re-chunking."""
        client = MagicMock()
        client.start_query.return_value = {'queryId': 'qid-fail'}
        client.stop_query.return_value = {}
        client.get_query_results.return_value = {
            'status': 'Failed',
            'results': [],
            'statistics': {},
        }

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await asyncio.wait_for(
                execute_cwl_insights_batch(
                    ctx,
                    log_group_names=['/aws/test/g1'],
                    regions=['us-east-1'],
                    start_time='2025-01-01T00:00:00+00:00',
                    end_time='2025-01-01T01:00:00+00:00',
                    query_string='BAD QUERY SYNTAX',
                    max_timeout=5,
                ),
                timeout=10,
            )

        assert result.summary.re_chunked == 0
        assert result.summary.failed_chunks == 1
        assert any('query error' in w for w in result.summary.warnings)

    async def test_rechunk_depth_cap(self, ctx):
        """Re-chunking should stop at MAX_RECHUNK_DEPTH even if limits keep being hit."""
        client = MagicMock()
        client.start_query.return_value = {'queryId': 'qid-deep'}
        client.stop_query.return_value = {}
        client.get_query_results.return_value = {
            'status': 'Timeout',
            'results': [],
            'statistics': {},
        }

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await asyncio.wait_for(
                execute_cwl_insights_batch(
                    ctx,
                    log_group_names=['/aws/test/g1'],
                    regions=['us-east-1'],
                    start_time='2025-01-01T00:00:00+00:00',
                    end_time='2025-01-01T01:00:00+00:00',
                    query_string='fields @message',
                    max_timeout=5,
                ),
                timeout=60,
            )

        assert result.summary.re_chunked <= 2**MAX_RECHUNK_DEPTH
        assert any(
            'max re-chunk depth' in w or 'cannot be split' in w.lower()
            for w in result.summary.warnings
        )

    async def test_summary_warnings_on_failure(self, ctx):
        """ctx.warning should be called when there are failed chunks."""
        client = MagicMock()
        client.start_query.side_effect = Exception('boom')

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/aws/test/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=5,
            )

        ctx.warning.assert_called()

    async def test_multiple_log_groups_annotation(self, ctx):
        """When chunk has >1 log group, _logGroups should show count."""
        client = _make_logs_client(['msg'])
        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=[f'/aws/test/g{i}' for i in range(5)],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
            )

        assert all(r['_logGroups'] == '5 log groups' for r in result.results)

    async def test_empty_log_groups(self, ctx):
        """Empty log_group_names should raise ValueError."""
        with pytest.raises(ValueError, match='log_group_names cannot be empty'):
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=[],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
            )

    async def test_empty_regions(self, ctx):
        """Empty regions list should raise ValueError."""
        with pytest.raises(ValueError, match='regions cannot be empty'):
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/aws/test/g1'],
                regions=[],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
            )

    async def test_concurrency_bounded_per_region(self, ctx):
        """Verify that at most _CONCURRENCY_PER_REGION queries run concurrently per region."""
        max_concurrent = 0
        current_concurrent = 0

        original_start_query = MagicMock()
        original_start_query.return_value = {'queryId': 'q1'}

        client = MagicMock()
        client.stop_query.return_value = {}

        call_idx = 0

        def mock_start(**kwargs):
            nonlocal current_concurrent, max_concurrent, call_idx
            call_idx += 1
            current_concurrent += 1
            max_concurrent = max(max_concurrent, current_concurrent)
            return {'queryId': f'q-{call_idx}'}

        def mock_get_results(**kwargs):
            nonlocal current_concurrent
            current_concurrent -= 1
            return {
                'status': 'Complete',
                'results': [[{'field': '@m', 'value': 'ok'}]],
                'statistics': {},
            }

        client.start_query.side_effect = mock_start
        client.get_query_results.side_effect = mock_get_results

        # 15 log groups = 15 chunks of 1 (we set chunk size to 1 via patching MAX)
        groups = [f'/g{i}' for i in range(15)]

        with (
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
                return_value=client,
            ),
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.MAX_LOG_GROUPS_PER_QUERY',
                1,
            ),
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=groups,
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @m',
                max_timeout=10,
            )

        assert max_concurrent <= _CONCURRENCY_PER_REGION
        assert result.summary.successful_chunks == 15

    async def test_custom_concurrency_per_region_override(self, ctx):
        """Custom concurrency_per_region should scale cleanly using one shared coordinator."""
        _region_contexts.clear()

        max_concurrent = 0
        current_concurrent = 0
        client = MagicMock()
        client.stop_query.return_value = {}
        call_idx = 0

        def mock_start(**kwargs):
            nonlocal current_concurrent, max_concurrent, call_idx
            call_idx += 1
            current_concurrent += 1
            max_concurrent = max(max_concurrent, current_concurrent)
            time.sleep(0.03)
            return {'queryId': f'q-{call_idx}'}

        def mock_get_results(**kwargs):
            nonlocal current_concurrent
            current_concurrent -= 1
            return {
                'status': 'Complete',
                'results': [[{'field': '@m', 'value': 'ok'}]],
                'statistics': {},
            }

        client.start_query.side_effect = mock_start
        client.get_query_results.side_effect = mock_get_results

        groups = [f'/g{i}' for i in range(15)]

        with (
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
                return_value=client,
            ),
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.MAX_LOG_GROUPS_PER_QUERY',
                1,
            ),
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=groups,
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @m',
                max_timeout=10,
                concurrency_per_region=2,
            )

        assert max_concurrent <= 2
        assert result.summary.successful_chunks == 15
        first_ctx = _region_contexts['us-east-1']

        # Raise concurrency above default _CONCURRENCY_PER_REGION (7) on the same coordinator
        max_concurrent = 0
        current_concurrent = 0
        with (
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
                return_value=client,
            ),
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.MAX_LOG_GROUPS_PER_QUERY',
                1,
            ),
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=groups,
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @m',
                max_timeout=10,
                concurrency_per_region=12,
            )

        assert _CONCURRENCY_PER_REGION < max_concurrent <= 12
        assert result.summary.successful_chunks == 15
        assert _region_contexts['us-east-1'] is first_ctx
        _region_contexts.clear()

    async def test_overlapping_calls_with_different_limits_share_regional_budget(self, ctx):
        """Overlapping calls requesting limits 1 then 2 must respect the single regional budget."""
        _region_contexts.clear()
        import threading

        call1_entered = threading.Event()
        release_call1 = threading.Event()
        current_active = 0
        peak_while_call1_active = 0
        peak_overall = 0
        call2_peak_after_release = 0
        call1_done = False
        counter_lock = threading.Lock()
        call_idx = 0

        def mock_start(logGroupNames, **kwargs):
            nonlocal \
                current_active, \
                peak_while_call1_active, \
                peak_overall, \
                call2_peak_after_release, \
                call_idx
            with counter_lock:
                call_idx += 1
                qid = f'q-{call_idx}'
                current_active += 1
                peak_overall = max(peak_overall, current_active)
                if not call1_done:
                    peak_while_call1_active = max(peak_while_call1_active, current_active)
                else:
                    call2_peak_after_release = max(call2_peak_after_release, current_active)
            if logGroupNames == ['/call1-group']:
                call1_entered.set()
                release_call1.wait(timeout=5)
            else:
                time.sleep(0.03)
            return {'queryId': qid}

        def mock_get_results(**kwargs):
            nonlocal current_active
            with counter_lock:
                current_active -= 1
            return {
                'status': 'Complete',
                'results': [[{'field': '@m', 'value': 'ok'}]],
                'statistics': {},
            }

        client = MagicMock()
        client.start_query.side_effect = mock_start
        client.get_query_results.side_effect = mock_get_results
        client.stop_query.return_value = {}

        with (
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
                return_value=client,
            ),
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.MAX_LOG_GROUPS_PER_QUERY',
                1,
            ),
        ):
            task1 = asyncio.create_task(
                execute_cwl_insights_batch(
                    ctx,
                    log_group_names=['/call1-group'],
                    regions=['us-east-1'],
                    start_time='2025-01-01T00:00:00+00:00',
                    end_time='2025-01-01T01:00:00+00:00',
                    query_string='fields @m',
                    concurrency_per_region=1,
                )
            )
            while not call1_entered.is_set():
                await asyncio.sleep(0.01)

            coord_before = _region_contexts['us-east-1']

            task2 = asyncio.create_task(
                execute_cwl_insights_batch(
                    ctx,
                    log_group_names=[f'/call2-{i}' for i in range(4)],
                    regions=['us-east-1'],
                    start_time='2025-01-01T00:00:00+00:00',
                    end_time='2025-01-01T01:00:00+00:00',
                    query_string='fields @m',
                    concurrency_per_region=2,
                )
            )
            await asyncio.sleep(0.05)

            # Call 2 must NOT bypass Call 1's active limit of 1 (no 1 + 2 = 3 overshoot)
            assert peak_while_call1_active == 1
            assert _region_contexts['us-east-1'] is coord_before

            release_call1.set()
            res1 = await task1
            call1_done = True
            res2 = await task2

        assert res1.summary.successful_chunks == 1
        assert res2.summary.successful_chunks == 4
        assert peak_overall <= 2
        assert call2_peak_after_release == 2
        assert _region_contexts['us-east-1'] is coord_before
        assert coord_before._active_queries == 0
        assert coord_before._active_call_limits == []
        _region_contexts.clear()

    async def test_overlapping_calls_lower_limit_arriving_second_no_overshoot(self, ctx):
        """A lower-limit overlapping call must not add a slot on top of a higher-limit caller."""
        _region_contexts.clear()
        import threading

        both_running = threading.Event()
        release_call1 = threading.Event()
        current_active = 0
        peak_active = 0
        call1_started = 0
        counter_lock = threading.Lock()
        call_idx = 0

        def mock_start(logGroupNames, **kwargs):
            nonlocal current_active, peak_active, call1_started, call_idx
            with counter_lock:
                call_idx += 1
                qid = f'q-{call_idx}'
                current_active += 1
                peak_active = max(peak_active, current_active)
                if logGroupNames[0].startswith('/c1-'):
                    call1_started += 1
                    if call1_started == 2:
                        both_running.set()
            if logGroupNames[0].startswith('/c1-'):
                release_call1.wait(timeout=5)
            return {'queryId': qid}

        def mock_get_results(**kwargs):
            nonlocal current_active
            with counter_lock:
                current_active -= 1
            return {
                'status': 'Complete',
                'results': [[{'field': '@m', 'value': 'ok'}]],
                'statistics': {},
            }

        client = MagicMock()
        client.start_query.side_effect = mock_start
        client.get_query_results.side_effect = mock_get_results
        client.stop_query.return_value = {}

        with (
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
                return_value=client,
            ),
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.MAX_LOG_GROUPS_PER_QUERY',
                1,
            ),
        ):
            task1 = asyncio.create_task(
                execute_cwl_insights_batch(
                    ctx,
                    log_group_names=['/c1-a', '/c1-b'],
                    regions=['us-east-1'],
                    start_time='2025-01-01T00:00:00+00:00',
                    end_time='2025-01-01T01:00:00+00:00',
                    query_string='fields @m',
                    concurrency_per_region=2,
                )
            )
            while not both_running.is_set():
                await asyncio.sleep(0.01)

            task2 = asyncio.create_task(
                execute_cwl_insights_batch(
                    ctx,
                    log_group_names=['/c2-only'],
                    regions=['us-east-1'],
                    start_time='2025-01-01T00:00:00+00:00',
                    end_time='2025-01-01T01:00:00+00:00',
                    query_string='fields @m',
                    concurrency_per_region=1,
                )
            )
            await asyncio.sleep(0.05)
            # While Call 1 holds 2 queries, Call 2 (limit=1) waits rather than opening a 3rd slot
            assert peak_active == 2

            release_call1.set()
            res1, res2 = await asyncio.gather(task1, task2)

        assert res1.summary.successful_chunks == 2
        assert res2.summary.successful_chunks == 1
        assert peak_active == 2
        assert _region_contexts['us-east-1']._active_queries == 0
        assert _region_contexts['us-east-1']._active_call_limits == []
        _region_contexts.clear()

    async def test_custom_poll_and_start_intervals_enforced(self, ctx):
        """Multi-chunk queries should enforce nonzero start_query_interval and poll_interval."""
        _region_contexts.clear()
        start_timestamps = []
        poll_sleeps = []
        real_sleep = asyncio.sleep
        call_idx = 0

        def mock_start(**kwargs):
            nonlocal call_idx
            call_idx += 1
            start_timestamps.append(time.monotonic())
            return {'queryId': f'q-{call_idx}'}

        client = MagicMock()
        client.start_query.side_effect = mock_start
        client.get_query_results.return_value = {
            'status': 'Complete',
            'results': [[{'field': '@m', 'value': 'ok'}]],
            'statistics': {},
        }
        client.stop_query.return_value = {}

        async def track_sleep(delay, *args, **kwargs):
            if pytest.approx(0.04, abs=1e-6) == delay:
                poll_sleeps.append(delay)
            await real_sleep(delay)

        with (
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
                return_value=client,
            ),
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.MAX_LOG_GROUPS_PER_QUERY',
                1,
            ),
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.asyncio.sleep',
                side_effect=track_sleep,
            ),
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g0', '/g1', '/g2'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @m',
                concurrency_per_region=3,
                poll_interval=0.04,
                start_query_interval=0.12,
            )

        assert result.summary.successful_chunks == 3
        assert len(start_timestamps) == 3
        assert len(poll_sleeps) == 3
        assert start_timestamps[1] - start_timestamps[0] >= 0.09
        assert start_timestamps[2] - start_timestamps[1] >= 0.09
        _region_contexts.clear()

    async def test_custom_params_forwarded_through_recursive_splits(self, ctx):
        """poll_interval, start_query_interval, and concurrency must forward into recursive splits."""
        _region_contexts.clear()
        start_timestamps = []
        poll_sleeps = []
        real_sleep = asyncio.sleep
        qid_counter = 0

        def mock_start(**kwargs):
            nonlocal qid_counter
            qid_counter += 1
            start_timestamps.append(time.monotonic())
            return {'queryId': f'q-{qid_counter}'}

        def mock_get_results(queryId, **kwargs):
            if queryId == 'q-1':
                return {'status': 'Timeout', 'results': [], 'statistics': {}}
            return {
                'status': 'Complete',
                'results': [[{'field': '@m', 'value': f'ok-{queryId}'}]],
                'statistics': {},
            }

        client = MagicMock()
        client.start_query.side_effect = mock_start
        client.get_query_results.side_effect = mock_get_results
        client.stop_query.return_value = {}

        async def track_sleep(delay, *args, **kwargs):
            if pytest.approx(0.04, abs=1e-6) == delay:
                poll_sleeps.append(delay)
            await real_sleep(delay)

        with (
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
                return_value=client,
            ),
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.asyncio.sleep',
                side_effect=track_sleep,
            ),
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T02:00:00+00:00',
                query_string='fields @m',
                concurrency_per_region=4,
                poll_interval=0.04,
                start_query_interval=0.12,
            )

        assert result.summary.re_chunked == 1
        assert result.summary.successful_chunks == 2
        assert len(start_timestamps) == 3  # parent q-1 + 2 split halves q-2, q-3
        assert len(poll_sleeps) == 3
        assert start_timestamps[1] - start_timestamps[0] >= 0.09
        assert start_timestamps[2] - start_timestamps[1] >= 0.09
        _region_contexts.clear()


class TestConvertTime:
    """Tests for _convert_time helper."""

    def test_valid_iso(self):
        """Valid ISO 8601 string converts correctly."""
        assert _convert_time('2025-01-01T00:00:00+00:00') == 1735689600

    def test_invalid_string(self):
        """Invalid string raises ValueError."""
        with pytest.raises(ValueError, match='Invalid ISO 8601'):
            _convert_time('not-a-date')

    def test_none_input(self):
        """None input raises ValueError."""
        with pytest.raises(ValueError):
            _convert_time(None)  # type: ignore[arg-type]


class TestHitOutputLimit:
    """Tests for _hit_output_limit helper."""

    def test_below_limit(self):
        """Below limit returns False."""
        assert _hit_output_limit({'statistics': {'recordsMatched': 100}, 'results': []}) is False

    def test_at_limit_via_stats(self):
        """At limit via stats returns True."""
        assert _hit_output_limit({'statistics': {'recordsMatched': 10_000}, 'results': []}) is True

    def test_at_limit_via_results_fallback(self):
        """At limit via results fallback returns True."""
        rows = [{'m': 'x'}] * 10_000
        assert _hit_output_limit({'statistics': {}, 'results': rows}) is True

    def test_empty(self):
        """Empty results returns False."""
        assert _hit_output_limit({'results': []}) is False


class TestIsSplittableFailure:
    """Tests for _is_splittable_failure helper."""

    def test_timeout(self):
        """Timeout status is splittable."""
        assert _is_splittable_failure({'status': 'Timeout'}) is True

    def test_polling_timeout(self):
        """PollingTimeout status is splittable."""
        assert _is_splittable_failure({'status': 'PollingTimeout'}) is True

    def test_failed_not_splittable(self):
        """Failed status is not splittable."""
        assert _is_splittable_failure({'status': 'Failed'}) is False

    def test_complete_not_splittable(self):
        """Complete status is not splittable."""
        assert _is_splittable_failure({'status': 'Complete'}) is False


class TestAnnotateRows:
    """Tests for _annotate_rows helper."""

    def test_single_log_group(self):
        """Single log group uses name directly."""
        rows = [{'@message': 'hi'}]
        _annotate_rows(rows, 'us-east-1', 'acct-1', ['/aws/lg1'])
        assert rows[0]['_region'] == 'us-east-1'
        assert rows[0]['_account'] == 'acct-1'
        assert rows[0]['_logGroups'] == '/aws/lg1'

    def test_multiple_log_groups(self):
        """Multiple log groups shows count."""
        rows = [{'@message': 'hi'}]
        _annotate_rows(rows, 'eu-west-1', None, ['/lg1', '/lg2', '/lg3'])
        assert rows[0]['_logGroups'] == '3 log groups'
        assert '_account' not in rows[0]


@pytest.mark.asyncio
class TestValidation:
    """Tests for input validation in execute_cwl_insights_batch."""

    async def test_invalid_start_time(self, ctx):
        """Invalid start_time raises ValueError."""
        with pytest.raises(ValueError, match='Invalid time parameter'):
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='bad',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
            )

    async def test_start_after_end(self, ctx):
        """start_time after end_time raises ValueError."""
        with pytest.raises(ValueError, match='start_time must be before end_time'):
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-02T00:00:00+00:00',
                end_time='2025-01-01T00:00:00+00:00',
                query_string='fields @message',
            )

    async def test_negative_max_timeout(self, ctx):
        """Negative max_timeout raises ValueError."""
        with pytest.raises(ValueError, match='max_timeout must be positive'):
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=-1,
            )

    async def test_negative_limit(self, ctx):
        """Negative limit raises ValueError."""
        with pytest.raises(ValueError, match='limit must be positive'):
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                limit=-5,
            )

    @pytest.mark.parametrize(
        'bad_concurrency',
        [0, -1, MAX_CONCURRENCY_PER_REGION + 1, 1.5, 2.0, True, False, '2'],
    )
    async def test_invalid_concurrency_per_region(self, ctx, bad_concurrency):
        """Fractional, boolean, string, or out-of-range concurrency_per_region raises ValueError."""
        with pytest.raises(ValueError, match='concurrency_per_region must be an integer'):
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                concurrency_per_region=bad_concurrency,
            )

    @pytest.mark.parametrize(
        'bad_poll',
        [0, 0.0, -0.5, MAX_POLL_INTERVAL + 0.1, float('nan'), float('inf'), True, False, '1.0'],
    )
    async def test_invalid_poll_interval(self, ctx, bad_poll):
        """Out-of-range, non-finite, string, or boolean poll_interval raises ValueError."""
        with pytest.raises(ValueError, match='poll_interval must be > 0 and <='):
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                poll_interval=bad_poll,
            )

    @pytest.mark.parametrize(
        'bad_start_interval',
        [
            -0.1,
            MAX_START_QUERY_INTERVAL + 1.0,
            float('nan'),
            float('inf'),
            True,
            False,
            '0.5',
        ],
    )
    async def test_invalid_start_query_interval(self, ctx, bad_start_interval):
        """Negative, out-of-range, non-finite, string, or boolean start_query_interval raises ValueError."""
        with pytest.raises(ValueError, match='start_query_interval must be between 0 and'):
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                start_query_interval=bad_start_interval,
            )

    async def test_non_retryable_client_error(self, ctx):
        """AccessDeniedException should fail fast without retry."""
        client = MagicMock()
        error_response = {'Error': {'Code': 'AccessDeniedException', 'Message': 'denied'}}
        client.start_query.side_effect = ClientError(error_response, 'StartQuery')

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=5,
            )

        assert result.summary.failed_chunks == 1
        assert result.summary.retried_chunks == 0
        assert any('AccessDeniedException' in w for w in result.summary.warnings)
        assert any('not retryable' in w.lower() for w in result.summary.warnings)

    async def test_profile_name_passed(self, ctx):
        """profile_name should be forwarded to get_aws_client."""
        client = _make_logs_client(['msg'])
        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ) as mock_get:
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                profile_name='my-profile',
            )

        mock_get.assert_called_with('logs', 'us-east-1', 'my-profile')

    async def test_retryable_client_error_exhausted(self, ctx):
        """Retryable ClientError that exhausts all retries."""
        client = MagicMock()
        error_response = {'Error': {'Code': 'ThrottlingException', 'Message': 'slow down'}}
        client.start_query.side_effect = ClientError(error_response, 'StartQuery')

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=5,
            )

        assert result.summary.failed_chunks == 1
        assert result.summary.retried_chunks == 1
        assert any('retries' in w for w in result.summary.warnings)

    async def test_polling_timeout_triggers_rechunk(self, ctx):
        """PollingTimeout from _start_and_poll should trigger time-range split."""
        client = MagicMock()
        client.start_query.return_value = {'queryId': 'qid-pt'}
        client.stop_query.return_value = {}

        call_count = 0

        def get_results(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count <= 1:
                return {'status': 'Running', 'results': [], 'statistics': {}}
            return {
                'status': 'Complete',
                'results': [[{'field': '@message', 'value': 'ok'}]],
                'statistics': {},
            }

        client.get_query_results.side_effect = get_results

        with (
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
                return_value=client,
            ),
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch._POLL_INTERVAL',
                0,
            ),
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=1,
            )

        assert result.summary.total_chunks == 1

    async def test_cancelled_status_retries(self, ctx):
        """Cancelled query status should be retried."""
        client = MagicMock()
        client.start_query.return_value = {'queryId': 'qid-cancel'}
        client.stop_query.return_value = {}

        call_count = 0

        def get_results(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return {'status': 'Cancelled', 'results': [], 'statistics': {}}
            return {
                'status': 'Complete',
                'results': [[{'field': '@message', 'value': 'ok'}]],
                'statistics': {},
            }

        client.get_query_results.side_effect = get_results

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=5,
            )

        assert result.summary.retried_chunks >= 1
        assert result.summary.successful_chunks == 1

    async def test_large_result_warning(self, ctx):
        """Results exceeding LARGE_RESULT_WARNING_THRESHOLD should trigger warning."""
        client = MagicMock()
        client.start_query.return_value = {'queryId': 'qid-big'}
        client.stop_query.return_value = {}
        client.get_query_results.return_value = {
            'status': 'Complete',
            'results': [[{'field': '@message', 'value': f'row{i}'}] for i in range(500)],
            'statistics': {'recordsMatched': 500.0},
        }

        with (
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
                return_value=client,
            ),
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.LARGE_RESULT_WARNING_THRESHOLD',
                100,
            ),
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=5,
            )

        assert any('Large result set' in w for w in result.summary.warnings)

    async def test_limit_param_forwarded(self, ctx):
        """Limit parameter should be passed to start_query."""
        client = _make_logs_client(['msg'])
        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            await execute_cwl_insights_batch(
                ctx,
                log_group_names=['/g1'],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                limit=50,
                max_timeout=5,
            )

        call_kwargs = client.start_query.call_args
        assert call_kwargs is not None
        # limit should appear in the kwargs
        assert 50 in (call_kwargs.kwargs.get('limit'), call_kwargs[1].get('limit', None)) or any(
            v == 50 for v in (call_kwargs.kwargs.values() if call_kwargs.kwargs else [])
        )

    async def test_rechunk_with_partial_results(self, ctx):
        """Rechunk at max depth with partial results should count as successful."""
        client = MagicMock()
        client.start_query.return_value = {'queryId': 'qid-partial'}
        client.stop_query.return_value = {}
        client.get_query_results.return_value = {
            'status': 'Timeout',
            'results': [[{'field': '@message', 'value': 'partial'}]],
            'statistics': {},
        }

        with (
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
                return_value=client,
            ),
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.MAX_RECHUNK_DEPTH',
                0,
            ),
        ):
            result = await asyncio.wait_for(
                execute_cwl_insights_batch(
                    ctx,
                    log_group_names=['/g1'],
                    regions=['us-east-1'],
                    start_time='2025-01-01T00:00:00+00:00',
                    end_time='2025-01-01T01:00:00+00:00',
                    query_string='fields @message',
                    max_timeout=5,
                ),
                timeout=10,
            )

        assert result.summary.successful_chunks == 1
        assert len(result.results) == 1

    async def test_log_group_preview_truncation(self, ctx):
        """Warning messages should truncate log group lists > 3."""
        client = MagicMock()
        client.start_query.side_effect = Exception('boom')

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            result = await execute_cwl_insights_batch(
                ctx,
                log_group_names=[f'/g{i}' for i in range(5)],
                regions=['us-east-1'],
                start_time='2025-01-01T00:00:00+00:00',
                end_time='2025-01-01T01:00:00+00:00',
                query_string='fields @message',
                max_timeout=5,
            )

        assert any('...' in w for w in result.summary.warnings)


@pytest.mark.asyncio
class TestGetRegionContext:
    """Tests for module-level _get_region_context sharing."""

    async def test_returns_same_context_for_same_region(self):
        """Same region should return the same _RegionContext instance."""
        _region_contexts.clear()
        ctx1 = await _get_region_context('us-east-1')
        ctx2 = await _get_region_context('us-east-1')
        assert ctx1 is ctx2
        _region_contexts.clear()

    async def test_returns_different_context_for_different_regions(self):
        """Different regions should return different _RegionContext instances."""
        _region_contexts.clear()
        ctx1 = await _get_region_context('us-east-1')
        ctx2 = await _get_region_context('eu-west-1')
        assert ctx1 is not ctx2
        _region_contexts.clear()

    async def test_preserves_single_context_across_different_concurrency_calls(self):
        """_get_region_context should return one persistent coordinator per region."""
        _region_contexts.clear()
        rc1 = await _get_region_context('us-east-1')
        async with rc1.call_budget(15):
            assert rc1.current_concurrency_limit(15) == 15
            rc2 = await _get_region_context('us-east-1')
            assert rc2 is rc1
            assert rc2.current_concurrency_limit(15) == 15
            # Concurrent default caller (limit 7) tightens active ceiling while overlapping
            assert rc2.current_concurrency_limit() == _CONCURRENCY_PER_REGION
        assert rc1.current_concurrency_limit() == _CONCURRENCY_PER_REGION
        _region_contexts.clear()

    async def test_shared_across_concurrent_calls(self, ctx):
        """Concurrent execute_cwl_insights_batch calls should share region contexts."""
        _region_contexts.clear()
        client = _make_logs_client(['msg'])
        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            await asyncio.gather(
                execute_cwl_insights_batch(
                    ctx,
                    log_group_names=['/g1'],
                    regions=['us-east-1'],
                    start_time='2025-01-01T00:00:00+00:00',
                    end_time='2025-01-01T01:00:00+00:00',
                    query_string='fields @message',
                ),
                execute_cwl_insights_batch(
                    ctx,
                    log_group_names=['/g2'],
                    regions=['us-east-1'],
                    start_time='2025-01-01T00:00:00+00:00',
                    end_time='2025-01-01T01:00:00+00:00',
                    query_string='fields @message',
                ),
            )
        # Only one context should exist for us-east-1
        assert 'us-east-1' in _region_contexts
        _region_contexts.clear()


@pytest.mark.asyncio
class TestCancellationCleanup:
    """Tests for CancelledError handling in _start_and_poll."""

    async def test_stop_query_called_on_cancellation(self, ctx):
        """When a task is cancelled, stop_query should be called for in-flight queries."""
        client = MagicMock()
        client.start_query.return_value = {'queryId': 'qid-cancel-cleanup'}
        client.stop_query.return_value = {}
        # get_query_results will keep returning Running, so the poll loop continues
        # until we cancel
        client.get_query_results.return_value = {
            'status': 'Running',
            'results': [],
            'statistics': {},
        }

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            task = asyncio.create_task(
                execute_cwl_insights_batch(
                    ctx,
                    log_group_names=['/g1'],
                    regions=['us-east-1'],
                    start_time='2025-01-01T00:00:00+00:00',
                    end_time='2025-01-01T01:00:00+00:00',
                    query_string='fields @message',
                    max_timeout=300,
                )
            )
            # Let the query start and enter the polling loop
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        client.stop_query.assert_called_with(queryId='qid-cancel-cleanup')

    async def test_cancellation_tolerates_stop_query_failure(self, ctx):
        """Cancellation should propagate even if stop_query raises."""
        client = MagicMock()
        client.start_query.return_value = {'queryId': 'qid-cancel-fail'}
        client.stop_query.side_effect = Exception('stop failed')
        client.get_query_results.return_value = {
            'status': 'Running',
            'results': [],
            'statistics': {},
        }

        with patch(
            'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
            return_value=client,
        ):
            task = asyncio.create_task(
                execute_cwl_insights_batch(
                    ctx,
                    log_group_names=['/g1'],
                    regions=['us-east-1'],
                    start_time='2025-01-01T00:00:00+00:00',
                    end_time='2025-01-01T01:00:00+00:00',
                    query_string='fields @message',
                    max_timeout=300,
                )
            )
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        # stop_query was attempted even though it failed
        client.stop_query.assert_called()


@pytest.mark.asyncio
class TestMcpToolBoundary:
    """Tests exercising execute_cwl_insights_batch through MCPServer registration and validation."""

    async def test_registered_tool_schema_and_strict_validation(self):
        """Registered MCP tool should expose schema bounds and reject bool/fractional/string coercion."""
        _region_contexts.clear()
        mcp = MCPServer('cloudwatch-test')
        CloudWatchLogsTools().register(mcp)

        tools = await mcp.list_tools()
        batch_tool = next(t for t in tools if t.name == 'execute_cwl_insights_batch')
        props = batch_tool.input_schema['properties']

        assert props['concurrency_per_region']['anyOf'][0] == {
            'maximum': MAX_CONCURRENCY_PER_REGION,
            'minimum': 1,
            'type': 'integer',
        }
        assert props['poll_interval']['anyOf'][0] == {
            'exclusiveMinimum': 0,
            'maximum': MAX_POLL_INTERVAL,
            'type': 'number',
        }
        assert props['start_query_interval']['anyOf'][0] == {
            'maximum': MAX_START_QUERY_INTERVAL,
            'minimum': 0,
            'type': 'number',
        }

        base_args = {
            'log_group_names': ['/g1'],
            'regions': ['us-east-1'],
            'start_time': '2025-01-01T00:00:00+00:00',
            'end_time': '2025-01-01T01:00:00+00:00',
            'query_string': 'fields @message',
        }

        invalid_overrides = [
            {'concurrency_per_region': True},
            {'concurrency_per_region': False},
            {'concurrency_per_region': 1.5},
            {'concurrency_per_region': 2.0},
            {'concurrency_per_region': '2'},
            {'concurrency_per_region': 0},
            {'concurrency_per_region': MAX_CONCURRENCY_PER_REGION + 1},
            {'poll_interval': True},
            {'poll_interval': False},
            {'poll_interval': 0},
            {'poll_interval': '1.0'},
            {'poll_interval': MAX_POLL_INTERVAL + 1.0},
            {'start_query_interval': True},
            {'start_query_interval': False},
            {'start_query_interval': -0.1},
            {'start_query_interval': '0.5'},
            {'start_query_interval': MAX_START_QUERY_INTERVAL + 1.0},
        ]

        client = _make_logs_client(['ok'])
        with (
            patch(
                'awslabs.cloudwatch_mcp_server.cloudwatch_logs.cwl_insights_batch.get_aws_client',
                return_value=client,
            ),
            patch.object(Context, 'info', new_callable=AsyncMock),
            patch.object(Context, 'warning', new_callable=AsyncMock),
        ):
            for bad in invalid_overrides:
                with pytest.raises(ToolError):
                    await mcp.call_tool('execute_cwl_insights_batch', {**base_args, **bad})

            result = await mcp.call_tool(
                'execute_cwl_insights_batch',
                {
                    **base_args,
                    'concurrency_per_region': 2,
                    'poll_interval': 1,
                    'start_query_interval': 0,
                },
            )

        assert result.result_type == 'complete'
        assert result.is_error is False
        _region_contexts.clear()

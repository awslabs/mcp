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

"""Multi-region, multi-log-group CloudWatch Logs Insights query tool."""

import asyncio
import datetime
import math
from awslabs.cloudwatch_mcp_server.aws_common import get_aws_client
from awslabs.cloudwatch_mcp_server.common import remove_null_values
from botocore.exceptions import ClientError
from contextlib import AsyncExitStack, asynccontextmanager
from loguru import logger
from mcp.server.mcpserver import Context
from pydantic import BaseModel, Field, StrictFloat, StrictInt
from timeit import default_timer as timer
from typing import Annotated, Dict, List, Optional


# ---------------------------------------------------------------------------
# Constants – CloudWatch Logs Insights service limits
# ---------------------------------------------------------------------------
MAX_LOG_GROUPS_PER_QUERY = 50
MAX_OUTPUT_RECORDS = 10_000
MAX_RETRIES = 2
MAX_RECHUNK_DEPTH = 4  # cap recursive time-range splits
RETRY_BACKOFF_BASE = 2  # exponential backoff: 2s, 4s for attempts 1, 2
LARGE_RESULT_WARNING_THRESHOLD = 100_000  # warn when result set exceeds this

# ---------------------------------------------------------------------------
# Throttle defaults – consume ≤ 25 % of the account/region hard limits so
# the customer's other workloads are not starved.
#
# Account/region hard limits (see per-region values at
# https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/cloudwatch_limits_cwl.html):
#   - 30 concurrent Insights queries (default)
#   - 6 TPS for StartQuery (default)
#   - 6 TPS for GetQueryResults (default)
#
# 25 % defaults (override per call when your account has raised quotas):
#   concurrent queries : 30 × 0.25 = 7.5  → 7
#   StartQuery TPS     :  6 × 0.25 = 1.5  → pace ≥ 0.67 s  (we use 0.7 s → 1.4/s)
#   GetQueryResults TPS:  6 × 0.25 = 1.5  → 7 queries / 5 s poll = 1.4/s
# ---------------------------------------------------------------------------
_CONCURRENCY_PER_REGION = 7
_POLL_INTERVAL = 5  # seconds between GetQueryResults calls per query
_START_QUERY_INTERVAL = 0.7  # seconds between StartQuery calls per region

# Supported parameter bounds for caller-supplied quota overrides
MAX_CONCURRENCY_PER_REGION = 100
MAX_POLL_INTERVAL = 60.0
MAX_START_QUERY_INTERVAL = 60.0


def _validate_concurrency_per_region(value: int) -> int:
    """Validate that concurrency_per_region is a non-boolean int within supported bounds."""
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= MAX_CONCURRENCY_PER_REGION
    ):
        raise ValueError(
            f'concurrency_per_region must be an integer between 1 and '
            f'{MAX_CONCURRENCY_PER_REGION}, got {value!r}'
        )
    return value


def _validate_interval(value: float, name: str, *, allow_zero: bool, maximum: float) -> float:
    """Validate a finite numeric interval parameter without coercing booleans or strings."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        comparator = 'between 0 and' if allow_zero else '> 0 and <='
        raise ValueError(f'{name} must be {comparator} {maximum}, got {value!r}')
    in_bounds = (0 <= value <= maximum) if allow_zero else (0 < value <= maximum)
    if not in_bounds:
        comparator = 'between 0 and' if allow_zero else '> 0 and <='
        raise ValueError(f'{name} must be {comparator} {maximum}, got {value!r}')
    return float(value)


# ---------------------------------------------------------------------------
# Result models
# ---------------------------------------------------------------------------
class MultiRegionQuerySummary(BaseModel):
    """Summary of actions taken during a multi-region Logs Insights query."""

    total_log_groups: int = Field(..., description='Total log groups requested')
    total_regions: int = Field(..., description='Total regions queried')
    total_chunks: int = Field(..., description='Total query chunks dispatched')
    successful_chunks: int = Field(default=0, description='Chunks that completed successfully')
    retried_chunks: int = Field(default=0, description='Chunks that required retry')
    re_chunked: int = Field(default=0, description='Chunks that were split further due to limits')
    failed_chunks: int = Field(default=0, description='Chunks that failed after retries')
    total_records_returned: int = Field(default=0, description='Total merged result records')
    warnings: List[str] = Field(default_factory=list, description='Warnings encountered')


class MultiRegionQueryResult(BaseModel):
    """Result of a multi-region Logs Insights query."""

    summary: MultiRegionQuerySummary = Field(..., description='Execution summary')
    results: List[Dict] = Field(default_factory=list, description='Merged result records')


# ---------------------------------------------------------------------------
# Per-region rate-limiting context
# ---------------------------------------------------------------------------
class _RegionContext:
    """Coordinates shared query concurrency and StartQuery pacing for one region."""

    def __init__(self, concurrency_limit: Optional[int] = None):
        if concurrency_limit is not None:
            _validate_concurrency_per_region(concurrency_limit)
        self._default_concurrency = concurrency_limit
        self._active_queries = 0
        self._active_call_limits: List[int] = []
        self._condition = asyncio.Condition()
        self._last_start: Optional[float] = None
        self._lock = asyncio.Lock()

    def _resolve_concurrency_limit(self, requested: Optional[int]) -> int:
        if requested is not None:
            return _validate_concurrency_per_region(requested)
        if self._default_concurrency is not None:
            return self._default_concurrency
        return _CONCURRENCY_PER_REGION

    def current_concurrency_limit(self, requested: Optional[int] = None) -> int:
        """Return the effective regional limit accounting for all overlapping active calls.

        When overlapping invocations in the same region request different limits,
        the coordinator enforces the strictest (minimum) active limit so a higher
        per-call override cannot violate another concurrent caller's budget.
        """
        resolved = self._resolve_concurrency_limit(requested)
        if self._active_call_limits:
            return min(resolved, min(self._active_call_limits))
        return resolved

    @asynccontextmanager
    async def call_budget(self, concurrency_per_region: Optional[int] = None):
        """Register an invocation's concurrency ceiling for the duration of the batch."""
        limit = self._resolve_concurrency_limit(concurrency_per_region)
        async with self._condition:
            self._active_call_limits.append(limit)
            self._condition.notify_all()
        try:
            yield limit
        finally:
            async with self._condition:
                self._active_call_limits.remove(limit)
                self._condition.notify_all()

    @asynccontextmanager
    async def acquire_slot(self, concurrency_per_region: Optional[int] = None):
        """Acquire one query execution slot under the shared regional coordinator."""
        async with self._condition:
            while self._active_queries >= self.current_concurrency_limit(concurrency_per_region):
                await self._condition.wait()
            self._active_queries += 1
        try:
            yield
        finally:
            async with self._condition:
                self._active_queries -= 1
                self._condition.notify_all()

    async def pace_start_query(self, start_query_interval: Optional[float] = None) -> None:
        """Ensure at least *start_query_interval* seconds between StartQuery calls."""
        interval = _START_QUERY_INTERVAL if start_query_interval is None else start_query_interval
        async with self._lock:
            now = asyncio.get_running_loop().time()
            if self._last_start is not None:
                wait = self._last_start + interval - now
                if wait > 0:
                    await asyncio.sleep(wait)
            self._last_start = asyncio.get_running_loop().time()


# Module-level region contexts – shared across concurrent tool calls so that
# the per-region concurrency budget and dispatch clock are enforced globally.
_region_contexts: Dict[str, _RegionContext] = {}
_region_contexts_lock = asyncio.Lock()


async def _get_region_context(region: str) -> _RegionContext:
    """Return the single shared _RegionContext for *region*, creating one if needed."""
    async with _region_contexts_lock:
        if region not in _region_contexts:
            _region_contexts[region] = _RegionContext()
        return _region_contexts[region]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _chunk_list(lst: List, size: int) -> List[List]:
    """Split *lst* into sub-lists of at most *size* elements."""
    return [lst[i : i + size] for i in range(0, len(lst), size)]


def _convert_time(time_str: str) -> int:
    """ISO 8601 string → Unix epoch seconds.

    Note: This is a standalone function separate from CloudWatchLogsTools._convert_time_to_timestamp
    because it includes enhanced error handling with actionable error messages for the batch tool.

    Raises:
        ValueError: If time_str is not a valid ISO 8601 timestamp.
    """
    try:
        return int(datetime.datetime.fromisoformat(time_str).timestamp())
    except (ValueError, AttributeError, TypeError) as e:
        raise ValueError(
            f"Invalid ISO 8601 timestamp '{time_str}'. "
            f"Expected format: '2025-04-19T20:00:00+00:00'. Error: {e}"
        ) from e


async def _start_and_poll(
    region_ctx: _RegionContext,
    logs_client,
    log_groups: List[str],
    start_ts: int,
    end_ts: int,
    query_string: str,
    limit: Optional[int],
    max_timeout: int,
    concurrency_per_region: Optional[int] = None,
    poll_interval: Optional[float] = None,
    start_query_interval: Optional[float] = None,
) -> Dict:
    """Start a single Insights query and poll until terminal state.

    Acquires a slot on the shared region coordinator for the full lifetime of the query
    (start → poll → complete) so that in-flight queries never exceed the active
    regional ceiling.  This keeps both concurrent-query count and GetQueryResults TPS
    within limits.

    Returns a dict with keys: status, results, statistics, query_id.
    """
    effective_poll_interval = _POLL_INTERVAL if poll_interval is None else poll_interval
    async with region_ctx.acquire_slot(concurrency_per_region):
        await region_ctx.pace_start_query(start_query_interval)

        kwargs = remove_null_values(
            {
                'logGroupNames': log_groups,
                'startTime': start_ts,
                'endTime': end_ts,
                'queryString': query_string,
                'limit': limit,
            }
        )
        loop = asyncio.get_running_loop()
        resp = await loop.run_in_executor(None, lambda: logs_client.start_query(**kwargs))
        query_id = resp['queryId']
        logger.debug(f'Started query {query_id} for {len(log_groups)} log groups')

        try:
            poll_start = timer()
            while timer() - poll_start < max_timeout:
                await asyncio.sleep(effective_poll_interval)
                resp = await loop.run_in_executor(
                    None, lambda: logs_client.get_query_results(queryId=query_id)
                )
                status = resp['status']
                if status in ('Complete', 'Failed', 'Cancelled', 'Timeout'):
                    return {
                        'query_id': query_id,
                        'status': status,
                        'results': [
                            {f['field']: f['value'] for f in row}
                            for row in resp.get('results', [])
                        ],
                        'statistics': resp.get('statistics', {}),
                    }
        except asyncio.CancelledError:
            try:
                await loop.run_in_executor(None, lambda: logs_client.stop_query(queryId=query_id))
                logger.info(f'Cancelled and stopped query {query_id}')
            except Exception as e:
                logger.warning(f'Failed to stop query {query_id} on cancellation: {e}')
            raise

        # Polling timed out on our side – cancel to avoid cost
        try:
            await loop.run_in_executor(None, lambda: logs_client.stop_query(queryId=query_id))
        except Exception as e:
            logger.warning(f'Failed to stop query {query_id} after polling timeout: {e}')
        return {
            'query_id': query_id,
            'status': 'PollingTimeout',
            'results': [],
            'statistics': {},
        }


def _hit_output_limit(result: Dict) -> bool:
    """Return True if the query likely hit the 10 000-record output cap.

    Uses recordsMatched from statistics when available, falls back to result count.
    """
    stats = result.get('statistics', {})
    records_matched = stats.get('recordsMatched', 0)

    # If statistics available, use recordsMatched
    if records_matched > 0:
        return records_matched >= MAX_OUTPUT_RECORDS

    # Fallback to result count
    return len(result.get('results', [])) >= MAX_OUTPUT_RECORDS


def _is_splittable_failure(result: Dict) -> bool:
    """Return True if the failure is likely due to time/volume and splitting may help.

    Only Timeout and PollingTimeout are candidates for time-range splitting.
    A generic 'Failed' status usually indicates a query-syntax or permissions error
    that would just fail again in both halves, so we do NOT split on it.
    """
    return result.get('status') in ('Timeout', 'PollingTimeout')


def _annotate_rows(
    rows: List[Dict], region: str, account: Optional[str], log_groups: List[str]
) -> None:
    """Add _region, _account, _logGroups metadata to each row in-place."""
    log_group_label = log_groups[0] if len(log_groups) == 1 else f'{len(log_groups)} log groups'
    for row in rows:
        row['_region'] = region
        if account:
            row['_account'] = account
        row['_logGroups'] = log_group_label


# ---------------------------------------------------------------------------
# Core execution
# ---------------------------------------------------------------------------
async def _run_chunk(
    region_ctx: _RegionContext,
    logs_client,
    log_groups: List[str],
    start_ts: int,
    end_ts: int,
    query_string: str,
    limit: Optional[int],
    max_timeout: int,
    summary: MultiRegionQuerySummary,
    region: str,
    account: Optional[str],
    rechunk_depth: int = 0,
    concurrency_per_region: Optional[int] = None,
    poll_interval: Optional[float] = None,
    start_query_interval: Optional[float] = None,
) -> List[Dict]:
    """Execute one chunk with retry and adaptive re-chunking.

    Returns annotated result rows.
    """
    result: Dict = {'status': 'NotStarted', 'results': []}

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            result = await _start_and_poll(
                region_ctx,
                logs_client,
                log_groups,
                start_ts,
                end_ts,
                query_string,
                limit,
                max_timeout,
                concurrency_per_region=concurrency_per_region,
                poll_interval=poll_interval,
                start_query_interval=start_query_interval,
            )
        except ClientError as exc:
            error_code = exc.response.get('Error', {}).get('Code', 'Unknown')
            # Non-retryable errors: fail fast without retry
            if error_code in (
                'AccessDeniedException',
                'InvalidParameterException',
                'ResourceNotFoundException',
            ):
                logger.exception(f'Non-retryable error in {region}: {error_code}')
                summary.failed_chunks += 1
                log_group_preview = log_groups[:3] + (['...'] if len(log_groups) > 3 else [])
                time_range = f'{datetime.datetime.fromtimestamp(start_ts).isoformat()} to {datetime.datetime.fromtimestamp(end_ts).isoformat()}'
                summary.warnings.append(
                    f'Query failed in {region} with {error_code}. '
                    f'Log groups: {log_group_preview}. Time range: {time_range}. '
                    f'Error: {exc}. This error is not retryable.'
                )
                return []
            # Retryable errors: continue with retry logic
            logger.exception(f'Chunk attempt {attempt} error in {region}: {exc}')
            if attempt < MAX_RETRIES:
                summary.retried_chunks += 1
                await asyncio.sleep(RETRY_BACKOFF_BASE**attempt)
                continue
            summary.failed_chunks += 1
            log_group_preview = log_groups[:3] + (['...'] if len(log_groups) > 3 else [])
            time_range = f'{datetime.datetime.fromtimestamp(start_ts).isoformat()} to {datetime.datetime.fromtimestamp(end_ts).isoformat()}'
            summary.warnings.append(
                f'Query failed in {region} after {MAX_RETRIES} retries. '
                f'Log groups: {log_group_preview}. Time range: {time_range}. '
                f'Error: {exc}. Suggestion: Try reducing time range or number of log groups.'
            )
            return []
        except Exception as exc:
            logger.exception(f'Chunk attempt {attempt} error in {region}: {exc}')
            if attempt < MAX_RETRIES:
                summary.retried_chunks += 1
                await asyncio.sleep(RETRY_BACKOFF_BASE**attempt)
                continue
            summary.failed_chunks += 1
            # Provide actionable error context
            log_group_preview = log_groups[:3] + (['...'] if len(log_groups) > 3 else [])
            time_range = f'{datetime.datetime.fromtimestamp(start_ts).isoformat()} to {datetime.datetime.fromtimestamp(end_ts).isoformat()}'
            summary.warnings.append(
                f'Query failed in {region} after {MAX_RETRIES} retries. '
                f'Log groups: {log_group_preview}. Time range: {time_range}. '
                f'Error: {exc}. Suggestion: Try reducing time range or number of log groups.'
            )
            return []

        # ---- adaptive re-chunking on splittable limit hits ----
        needs_split = _hit_output_limit(result) or _is_splittable_failure(result)
        if needs_split:
            reason = 'output record limit' if _hit_output_limit(result) else 'timeout'
            mid_ts = (start_ts + end_ts) // 2

            if mid_ts == start_ts or rechunk_depth >= MAX_RECHUNK_DEPTH:
                cap_reason = (
                    'time range cannot be split further'
                    if mid_ts == start_ts
                    else f'max re-chunk depth ({MAX_RECHUNK_DEPTH}) reached'
                )
                summary.warnings.append(
                    f'Chunk in {region} hit {reason} but {cap_reason}; returning partial results'
                )
                if result.get('results'):
                    summary.successful_chunks += 1
                else:
                    summary.failed_chunks += 1
                break

            logger.info(f'Chunk hit {reason} – splitting time range (depth {rechunk_depth + 1})')
            summary.re_chunked += 1
            summary.warnings.append(
                f'Chunk in {region} hit {reason}; splitting time range into halves'
            )
            # Run halves sequentially within this chunk's "slot" to avoid
            # exponential fan-out that would blow past the concurrent query limit.
            first_half = await _run_chunk(
                region_ctx,
                logs_client,
                log_groups,
                start_ts,
                mid_ts,
                query_string,
                limit,
                max_timeout,
                summary,
                region,
                account,
                rechunk_depth + 1,
                concurrency_per_region=concurrency_per_region,
                poll_interval=poll_interval,
                start_query_interval=start_query_interval,
            )
            second_half = await _run_chunk(
                region_ctx,
                logs_client,
                log_groups,
                mid_ts,
                end_ts,
                query_string,
                limit,
                max_timeout,
                summary,
                region,
                account,
                rechunk_depth + 1,
                concurrency_per_region=concurrency_per_region,
                poll_interval=poll_interval,
                start_query_interval=start_query_interval,
            )
            return first_half + second_half

        # ---- non-splittable failure (e.g. bad query syntax, permissions) ----
        if result['status'] == 'Failed':
            summary.failed_chunks += 1
            summary.warnings.append(
                f'Query failed in {region} (likely query error, not timeout): '
                f'status={result["status"]}'
            )
            return []

        if result['status'] == 'Complete':
            summary.successful_chunks += 1
            break

        # Retryable non-complete status (Cancelled, etc.)
        if attempt < MAX_RETRIES:
            summary.retried_chunks += 1
            await asyncio.sleep(RETRY_BACKOFF_BASE**attempt)
        else:
            summary.failed_chunks += 1
            summary.warnings.append(f'Chunk ended with status {result["status"]} in {region}')

    # Annotate rows
    rows = result.get('results', [])
    _annotate_rows(rows, region, account, log_groups)
    return rows


async def execute_cwl_insights_batch(
    ctx: Context,
    log_group_names: Annotated[
        List[str],
        Field(
            description=(
                'List of CloudWatch log group names or ARNs to query. '
                'Use ARN format (arn:aws:logs:region:account-id:log-group:name) for cross-account/cross-region queries. '
                'These will be automatically chunked into batches of 50 per StartQuery call.'
            ),
        ),
    ],
    regions: Annotated[
        List[str],
        Field(
            description=(
                'List of AWS regions to query (e.g. ["us-east-1", "eu-west-1"]). '
                'The same query and log group names are executed in every region.'
            ),
        ),
    ],
    start_time: str = Field(
        ...,
        description='ISO 8601 start time (e.g. "2025-04-19T20:00:00+00:00").',
    ),
    end_time: str = Field(
        ...,
        description='ISO 8601 end time (e.g. "2025-04-19T21:00:00+00:00").',
    ),
    query_string: str = Field(
        ...,
        description=(
            'CloudWatch Logs Insights query string. '
            'See https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/CWL_QuerySyntax.html'
        ),
    ),
    limit: Annotated[
        int | None,
        Field(
            description=(
                'Max log events per chunk. Use this or a `| limit N` clause in the query '
                'to avoid overwhelming the agent context window.'
            ),
        ),
    ] = None,
    max_timeout: Annotated[
        int,
        Field(
            description='Max seconds to poll each chunk before giving up (default 120).',
        ),
    ] = 120,
    account_label: Annotated[
        str | None,
        Field(
            description=(
                'Optional account identifier to annotate results with '
                '(e.g., "prod-123456789012"). Useful for cross-account queries '
                'from a monitoring account to label which source account the data came from.'
            ),
        ),
    ] = None,
    profile_name: Annotated[
        str | None,
        Field(
            description=(
                'AWS CLI profile name (e.g., "prod-readonly", "default"). '
                'Falls back to AWS_PROFILE env var or default credential chain.'
            ),
        ),
    ] = None,
    concurrency_per_region: Annotated[
        StrictInt | None,
        Field(
            ge=1,
            le=MAX_CONCURRENCY_PER_REGION,
            description=(
                'Max concurrent Logs Insights queries per region (1–100). '
                'Defaults to 7 (25% of the default 30 concurrent-query limit). '
                'Increase only if your account has a raised CloudWatch Logs Insights concurrency quota.'
            ),
        ),
    ] = None,
    poll_interval: Annotated[
        StrictFloat | None,
        Field(
            gt=0,
            le=MAX_POLL_INTERVAL,
            allow_inf_nan=False,
            description=(
                'Seconds to wait between GetQueryResults polling calls (> 0 and <= 60). '
                'Defaults to 5 seconds.'
            ),
        ),
    ] = None,
    start_query_interval: Annotated[
        StrictFloat | None,
        Field(
            ge=0,
            le=MAX_START_QUERY_INTERVAL,
            allow_inf_nan=False,
            description=(
                'Minimum seconds between StartQuery calls per region (0–60). '
                'Defaults to 0.7 seconds (25% of the default 6 TPS StartQuery limit).'
            ),
        ),
    ] = None,
) -> MultiRegionQueryResult:
    """Run a CloudWatch Logs Insights query across multiple log groups, accounts, and regions.

    Automatically chunks log groups (max 50 per StartQuery), throttles concurrency
    per region (default 7, tunable for raised quotas), retries transient failures, and
    splits time ranges on 10k-record or timeout hits (up to 4 levels). Results are annotated
    with _region, _logGroups, and optionally _account metadata.

    For simple single-region queries on a few log groups, use execute_log_insights_query instead.

    Raises:
        ValueError: If input parameters are invalid (e.g. start_time >= end_time).
    """
    # Validate inputs
    if not log_group_names:
        raise ValueError('log_group_names cannot be empty')

    if not regions:
        raise ValueError('regions cannot be empty')

    if max_timeout <= 0:
        raise ValueError(f'max_timeout must be positive, got {max_timeout}')

    if limit is not None and limit <= 0:
        raise ValueError(f'limit must be positive, got {limit}')

    if concurrency_per_region is not None:
        _validate_concurrency_per_region(concurrency_per_region)

    if poll_interval is not None:
        _validate_interval(
            poll_interval, 'poll_interval', allow_zero=False, maximum=MAX_POLL_INTERVAL
        )

    if start_query_interval is not None:
        _validate_interval(
            start_query_interval,
            'start_query_interval',
            allow_zero=True,
            maximum=MAX_START_QUERY_INTERVAL,
        )

    # Convert and validate time range
    try:
        start_ts = _convert_time(start_time)
        end_ts = _convert_time(end_time)
    except ValueError as e:
        raise ValueError(f'Invalid time parameter: {e}') from e

    if start_ts >= end_ts:
        raise ValueError(
            f'start_time must be before end_time. Got start_time={start_time}, end_time={end_time}'
        )

    chunks_per_region = _chunk_list(log_group_names, MAX_LOG_GROUPS_PER_QUERY)
    total_chunks = len(chunks_per_region) * len(regions)

    summary = MultiRegionQuerySummary(
        total_log_groups=len(log_group_names),
        total_regions=len(regions),
        total_chunks=total_chunks,
    )

    await ctx.info(
        f'Dispatching {total_chunks} query chunks across {len(regions)} region(s) '
        f'for {len(log_group_names)} log group(s)…'
    )

    region_contexts: Dict[str, _RegionContext] = {}
    async with AsyncExitStack() as stack:
        for region in dict.fromkeys(regions):
            region_ctx = await _get_region_context(region)
            await stack.enter_async_context(region_ctx.call_budget(concurrency_per_region))
            region_contexts[region] = region_ctx

        tasks = []
        for region in regions:
            region_ctx = region_contexts[region]
            logs_client = get_aws_client('logs', region, profile_name)
            for chunk in chunks_per_region:
                tasks.append(
                    _run_chunk(
                        region_ctx,
                        logs_client,
                        chunk,
                        start_ts,
                        end_ts,
                        query_string,
                        limit,
                        max_timeout,
                        summary,
                        region,
                        account_label,
                        concurrency_per_region=concurrency_per_region,
                        poll_interval=poll_interval,
                        start_query_interval=start_query_interval,
                    )
                )

        all_rows_nested = await asyncio.gather(*tasks)
    merged = [row for rows in all_rows_nested for row in rows]
    summary.total_records_returned = len(merged)

    # Warn about large result sets
    if len(merged) >= LARGE_RESULT_WARNING_THRESHOLD:
        warning_msg = (
            f'Large result set: {len(merged)} records returned. '
            f'This may consume significant memory. Consider using the limit parameter '
            f'or adding "| limit N" to your query to reduce result size.'
        )
        summary.warnings.append(warning_msg)
        await ctx.warning(warning_msg)

    if summary.failed_chunks:
        await ctx.warning(
            f'{summary.failed_chunks} chunk(s) failed. See summary.warnings for details.'
        )

    return MultiRegionQueryResult(summary=summary, results=merged)

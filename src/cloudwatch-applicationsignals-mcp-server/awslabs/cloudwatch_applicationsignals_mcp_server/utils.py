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

"""CloudWatch Application Signals MCP Server - Utility functions."""

import os
import stat
from datetime import datetime, timedelta, timezone
from loguru import logger
from typing import Any, Dict, List, Optional, Tuple


# =============================================================================
# Health Monitoring Thresholds
# =============================================================================
# Default thresholds for service health assessment used across group-level tools.
# These values determine when services are categorized as WARNING or CRITICAL.

# Fault rate thresholds (percentage of requests with 5xx errors)
FAULT_THRESHOLD_WARNING = 1.0  # Fault rate >= 1% triggers WARNING
FAULT_THRESHOLD_CRITICAL = 5.0  # Fault rate >= 5% triggers CRITICAL

# Error rate thresholds (percentage of requests with 4xx errors)
ERROR_THRESHOLD_WARNING = 1.0  # Error rate >= 1% triggers WARNING
ERROR_THRESHOLD_CRITICAL = 5.0  # Error rate >= 5% triggers CRITICAL

# Latency thresholds (P99 latency in milliseconds)
LATENCY_P99_THRESHOLD_WARNING = 1000.0  # P99 >= 1000ms (1s) triggers WARNING
LATENCY_P99_THRESHOLD_CRITICAL = 5000.0  # P99 >= 5000ms (5s) triggers CRITICAL


def open_owner_only(path: str, flags: int) -> int:
    """Open a log file with owner-only permissions, for use as the `opener` of `open`.

    On POSIX systems a file of the current user gets mode 0600, also when an earlier version left
    it with wider permissions. The default log directory is shared with other users, so a symlink
    at the path is not followed, and a file of another user is refused where everybody can create
    files. Elsewhere such a file was prepared by an administrator, and it keeps its mode. On
    Windows the file inherits the ACL of its directory.

    Args:
        path: The file to open
        flags: The os.open flags; O_NOFOLLOW is added where the platform has it

    Returns:
        The open file descriptor
    """
    fd = os.open(path, flags | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    if hasattr(os, 'geteuid'):
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid():
                # Only the owner or root can change the mode, and the owner can always read the file
                if os.stat(os.path.dirname(path) or '.').st_mode & stat.S_IWOTH:
                    raise PermissionError(f'{path} belongs to another user')
            elif not stat.S_ISCHR(info.st_mode):
                # Not for a device: AUDITOR_LOG_PATH=/dev/null must not change its mode
                os.fchmod(fd, 0o600)
        except OSError:
            os.close(fd)
            raise
    return fd


def remove_null_values(data: dict) -> dict:
    """Remove keys with None values from a dictionary.

    Args:
        data: Dictionary to clean

    Returns:
        Dictionary with None values removed
    """
    return {k: v for k, v in data.items() if v is not None}


def parse_timestamp(timestamp_str: str, default_hours: int = 24) -> datetime:
    """Parse timestamp string into datetime object.

    Args:
        timestamp_str: Timestamp in unix seconds or 'YYYY-MM-DD HH:MM:SS' format
        default_hours: Default hours to subtract from now if parsing fails

    Returns:
        datetime object in UTC timezone
    """
    try:
        # Ensure we have a string
        if not isinstance(timestamp_str, str):
            timestamp_str = str(timestamp_str)

        # Try parsing as unix timestamp first
        if timestamp_str.isdigit():
            return datetime.fromtimestamp(int(timestamp_str), tz=timezone.utc)

        # Try parsing as ISO format
        if 'T' in timestamp_str:
            return datetime.fromisoformat(timestamp_str.replace('Z', '+00:00'))

        # Try parsing as 'YYYY-MM-DD HH:MM:SS' format
        return datetime.strptime(timestamp_str, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        # Fallback to default
        return datetime.now(timezone.utc) - timedelta(hours=default_hours)


def calculate_name_similarity(
    target_name: str, candidate_name: str, name_type: str = 'service'
) -> int:
    """Calculate similarity score between target name and candidate name.

    Args:
        target_name: The name the user is looking for
        candidate_name: A candidate name from the API
        name_type: Type of name being matched ("service" or "slo")

    Returns:
        Similarity score (0-100, higher is better match)
    """
    target_lower = target_name.lower().strip()
    candidate_lower = candidate_name.lower().strip()

    # Handle empty strings
    if not target_lower or not candidate_lower:
        return 0

    # Exact match (case insensitive)
    if target_lower == candidate_lower:
        return 100

    # Normalize for special characters (treat -, _, . as equivalent)
    target_normalized = target_lower.replace('_', '-').replace('.', '-')
    candidate_normalized = candidate_lower.replace('_', '-').replace('.', '-')

    if target_normalized == candidate_normalized:
        return 95

    score = 0

    # Word-based matching (most important for fuzzy matching)
    target_words = set(target_normalized.split())
    candidate_words = set(candidate_normalized.split())

    if target_words and candidate_words:
        common_words = target_words.intersection(candidate_words)
        if common_words:
            # Calculate word match ratio
            word_match_ratio = len(common_words) / len(target_words.union(candidate_words))
            score += int(word_match_ratio * 60)  # Up to 60 points for word matches

            # Bonus for high word overlap
            target_coverage = len(common_words) / len(target_words)

            if target_coverage >= 0.8:  # 80% of target words found
                score += 20
            elif target_coverage >= 0.6:  # 60% of target words found
                score += 10

    # Substring matching (secondary)
    if target_normalized in candidate_normalized:
        # Target is contained in candidate
        containment_ratio = len(target_normalized) / len(candidate_normalized)
        score += int(containment_ratio * 30)  # Up to 30 points
    elif candidate_normalized in target_normalized:
        # Candidate is contained in target
        containment_ratio = len(candidate_normalized) / len(target_normalized)
        score += int(containment_ratio * 25)  # Up to 25 points

    # Check for key domain terms that should boost relevance
    if name_type == 'slo':
        key_terms = [
            'availability',
            'latency',
            'error',
            'fault',
            'search',
            'owner',
            'response',
            'time',
            'success',
            'failure',
            'request',
            'operation',
        ]
    else:  # service
        key_terms = [
            'service',
            'api',
            'web',
            'app',
            'backend',
            'frontend',
            'database',
            'cache',
            'queue',
            'worker',
            'lambda',
            'function',
            'microservice',
        ]

    common_key_terms = 0
    for term in key_terms:
        if term in target_normalized and term in candidate_normalized:
            common_key_terms += 1

    if common_key_terms > 0:
        score += common_key_terms * 8  # Up to 8 points per key term

    # Penalize very different lengths (likely different concepts)
    length_diff = abs(len(target_normalized) - len(candidate_normalized))
    if length_diff > 20:
        score = max(0, score - 15)
    elif length_diff > 10:
        score = max(0, score - 5)

    return min(100, score)


# =============================================================================
# COMMON UTILITIES FOR GROUP AND SERVICE TOOLS
# =============================================================================


def parse_time_range(
    start_time: Optional[str],
    end_time: Optional[str],
    default_hours: int = 3,
) -> Tuple[datetime, datetime]:
    """Parse time range parameters with defaults.

    Args:
        start_time: Start time string or None for default
        end_time: End time string or None for default
        default_hours: Default lookback hours when start_time is None (default: 3)

    Returns:
        Tuple of (start_datetime, end_datetime)
    """
    now = datetime.now(timezone.utc)
    start_dt = (
        parse_timestamp(start_time) if start_time else (now - timedelta(hours=default_hours))
    )
    end_dt = parse_timestamp(end_time, default_hours=0) if end_time else now
    return start_dt, end_dt


def fetch_metric_stats(
    cloudwatch_client: Any,
    namespace: str,
    metric_name: str,
    dimensions: list,
    start_dt: datetime,
    end_dt: datetime,
    period: int,
    extended_statistics: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch CloudWatch metric statistics.

    Args:
        cloudwatch_client: Boto3 CloudWatch client
        namespace: CloudWatch namespace
        metric_name: Metric name
        dimensions: List of metric dimensions
        start_dt: Start datetime
        end_dt: End datetime
        period: Period in seconds
        extended_statistics: Optional list of extended statistics (e.g., ['p99'])

    Returns:
        Dict with 'average' and optional 'extended' keys, or None if no data
    """
    try:
        params = {
            'Namespace': namespace,
            'MetricName': metric_name,
            'Dimensions': dimensions,
            'StartTime': start_dt,
            'EndTime': end_dt,
            'Period': period,
            'Statistics': ['Average'],
        }
        if extended_statistics:
            params['ExtendedStatistics'] = extended_statistics
        response = cloudwatch_client.get_metric_statistics(**params)
        datapoints = response.get('Datapoints', [])
        if not datapoints:
            logger.debug(f'No datapoints found for {namespace}/{metric_name}')
            return None
        result = {'average': sum(dp.get('Average', 0) for dp in datapoints) / len(datapoints)}
        if extended_statistics:
            result['extended'] = datapoints
        return result

    except Exception as e:
        logger.error(f'Error fetching metric stats for {namespace}/{metric_name}: {e}')
        return None


def list_services_paginated(
    applicationsignals_client: Any,
    start_time: datetime,
    end_time: datetime,
    max_results: int = 100,
) -> List[Dict[str, Any]]:
    """List all services with pagination handling.

    Args:s
        applicationsignals_client: Boto3 Application Signals client
        start_time: Start datetime
        end_time: End datetime
        max_results: Maximum results per page (default: 100)

    Returns:
        List of all service summaries

    Raises:
        Exception: If API call fails
    """
    all_services = []
    next_token = None
    page_count = 0

    try:
        while True:
            page_count += 1
            list_params = {
                'StartTime': start_time,
                'EndTime': end_time,
                'MaxResults': max_results,
            }
            if next_token:
                list_params['NextToken'] = next_token

            response = applicationsignals_client.list_services(**list_params)
            services_batch = response.get('ServiceSummaries', [])
            all_services.extend(services_batch)

            next_token = response.get('NextToken')
            if not next_token:
                break

        logger.info(
            f'Completed service listing: {len(all_services)} total services across {page_count} pages'
        )
        return all_services

    except Exception as e:
        logger.error(f'Error listing services (page {page_count}): {e}')
        raise

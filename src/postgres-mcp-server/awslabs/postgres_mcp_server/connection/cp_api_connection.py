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

import boto3
import json
import threading
import time
from awslabs.postgres_mcp_server import __user_agent__
from awslabs.postgres_mcp_server.connection.db_connection_map import ConnectionMethod
from botocore.config import Config
from botocore.exceptions import ClientError
from loguru import logger
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_POSTGRES_PORT = 5432


def internal_create_rds_client(region: str):
    """Create an RDS client with custom user agent configuration."""
    return boto3.client('rds', region_name=region, config=Config(user_agent_extra=__user_agent__))


def internal_get_cluster_valid_endpoints(
    cluster_properties: Dict[str, Any], region: str
) -> List[Tuple[str, int]]:
    """Return the list of valid (host, port) connection endpoints for a cluster.

    A caller-supplied db_endpoint/port is considered legitimate only if it
    matches one of the endpoints returned here. This is used to prevent
    connection strings from pointing at arbitrary hosts (e.g. an
    attacker-controlled FQDN / IP) that could capture DB credentials or
    IAM auth tokens.

    The returned list includes, where present:
      - Writer endpoint (cluster.Endpoint)
      - Reader endpoint (cluster.ReaderEndpoint)
      - Custom endpoints (cluster.CustomEndpoints)
      - Each member instance endpoint (from describe_db_instances)

    Host comparison should be case-insensitive (DNS is case-insensitive);
    this function returns hosts as reported by AWS without normalization.

    Args:
        cluster_properties: Cluster properties previously fetched via
            internal_get_cluster_properties.
        region: AWS region (used to fetch member instance endpoints).

    Returns:
        Non-empty list of (host, port) tuples.

    Raises:
        ValueError: If no valid endpoints could be resolved. A real Aurora
            cluster always has at least a writer endpoint with a port, so
            an empty result indicates malformed cluster properties or a
            transient API state; we treat it as an error rather than
            silently accepting any caller-supplied endpoint.
    """
    endpoints: List[Tuple[str, int]] = []

    cluster_port_raw = cluster_properties.get('Port')
    try:
        cluster_port = int(cluster_port_raw) if cluster_port_raw is not None else 0
    except (TypeError, ValueError):
        cluster_port = DEFAULT_POSTGRES_PORT

    writer_endpoint = cluster_properties.get('Endpoint')
    if writer_endpoint and cluster_port:
        endpoints.append((writer_endpoint, cluster_port))

    reader_endpoint = cluster_properties.get('ReaderEndpoint')
    if reader_endpoint and cluster_port:
        endpoints.append((reader_endpoint, cluster_port))

    for custom_endpoint in cluster_properties.get('CustomEndpoints', []) or []:
        if custom_endpoint and cluster_port:
            endpoints.append((custom_endpoint, cluster_port))

    members = cluster_properties.get('DBClusterMembers', []) or []
    instance_ids = [
        m.get('DBInstanceIdentifier') for m in members if m.get('DBInstanceIdentifier')
    ]
    if instance_ids:
        rds_client = internal_create_rds_client(region=region)
        for instance_id in instance_ids:
            try:
                response = rds_client.describe_db_instances(DBInstanceIdentifier=instance_id)
                for instance in response.get('DBInstances', []):
                    instance_endpoint = instance.get('Endpoint', {})
                    host = instance_endpoint.get('Address')
                    port_raw = instance_endpoint.get('Port')
                    try:
                        port = int(port_raw) if port_raw is not None else 0
                    except (TypeError, ValueError):
                        port = 0
                    if host and port:
                        endpoints.append((host, port))
            except ClientError as e:
                # Don't fail the whole validation if a single instance lookup
                # fails; log and continue. The caller still has to match one of
                # the endpoints we successfully resolved.
                logger.warning(
                    f"Failed to fetch endpoint for member instance '{instance_id}': "
                    f'{e.response["Error"]["Code"]} - {e.response["Error"]["Message"]}'
                )

    if not endpoints:
        # A real Aurora cluster always advertises at least a writer endpoint
        # with a valid port. An empty result here means either the cluster
        # properties dict was malformed (missing/invalid Port, missing
        # Endpoint) or every describe_db_instances call failed. Treat as an
        # error so the caller doesn't build a connection string from caller
        # input.
        raise ValueError(
            f'Cluster has no valid connection endpoints. '
            f'Endpoint={cluster_properties.get("Endpoint")!r}, '
            f'ReaderEndpoint={cluster_properties.get("ReaderEndpoint")!r}, '
            f'Port={cluster_properties.get("Port")!r}'
        )

    return endpoints


# Error codes that mean "this caller will never be allowed to list proxy targets".
# Retrying per-proxy just multiplies the failure, so the lookup stops on sight.
_ACCESS_DENIED_CODES = frozenset(
    {'AccessDenied', 'AccessDeniedException', 'UnauthorizedOperation'}
)

# RDS Proxy for PostgreSQL always listens on the engine default port. The DBProxy
# API object carries no port field to read it from, so the proxy path uses this
# rather than the instance's port -- see connect_port in server.py. (DBProxyTarget
# does have a Port, but that is the *target's* port, not the proxy's listener.)
PROXY_LISTEN_PORT = DEFAULT_POSTGRES_PORT

# A healthy, usable proxy target. A proxy can be 'available' while its target is
# UNAVAILABLE (AUTH_FAILURE, "no registered credentials"), REGISTERING, or UNUSED;
# routing to any of those produces a connection failure, so only AVAILABLE counts.
_TARGET_STATE_AVAILABLE = 'AVAILABLE'
_TARGET_TYPE_RDS_INSTANCE = 'RDS_INSTANCE'
# Aurora registers the cluster, not its instances, so the proxy reports a
# TRACKED_CLUSTER entry alongside one RDS_INSTANCE entry per member. Observed
# shape for a healthy Aurora proxy:
#
#   {RdsResourceId: 'my-cluster', Type: 'TRACKED_CLUSTER', Port: 5432}
#   {RdsResourceId: 'my-cluster-instance-1', Type: 'RDS_INSTANCE',
#    TrackedClusterId: 'my-cluster', Role: 'READ_WRITE',
#    TargetHealth: {State: 'AVAILABLE'}}
#   ... one more with Role 'READ_ONLY' for each reader
#
# Note the cluster entry carries NO TargetHealth and NO Role at all -- not even
# when every member is healthy. Health therefore has to come from the member
# entries; demanding it on the cluster entry would reject Aurora unconditionally.
_TARGET_TYPE_TRACKED_CLUSTER = 'TRACKED_CLUSTER'
_TARGET_ROLE_READ_WRITE = 'READ_WRITE'
_TARGET_ROLE_READ_ONLY = 'READ_ONLY'

# Proxy topology changes on the order of minutes at worst, while this lookup sits
# on the connect path and costs 1 + N describe calls. A short TTL keeps repeated
# connects cheap without pinning a stale answer for long. The value is
# (expiry_monotonic, proxy_dict_or_None) so a negative
# result is cached too -- the no-proxy case is the common one. See the key type
# below for what actually distinguishes one lookup from another.
_PROXY_LOOKUP_TTL_SECONDS = 60.0
# Key: (region, target_id, is_cluster, want_read_only). The last two are part of
# the key because the answer genuinely differs by them -- an instance and a
# cluster can share a name, and the same cluster can have a usable proxy for
# writes but none for reads.
_ProxyCacheKey = Tuple[str, str, bool, bool]
_proxy_lookup_cache: Dict[_ProxyCacheKey, Tuple[float, Optional[Dict[str, Any]]]] = {}
_proxy_lookup_cache_lock = threading.Lock()


def clear_proxy_lookup_cache() -> None:
    """Drop every cached proxy lookup. Intended for tests and for --rds_proxy flips."""
    with _proxy_lookup_cache_lock:
        _proxy_lookup_cache.clear()


def _target_is_healthy(target: Dict[str, Any]) -> bool:
    """Return True when a proxy target reports itself usable right now.

    A proxy can be 'available' while a target is UNAVAILABLE (AUTH_FAILURE, "no
    registered credentials"), REGISTERING, or UNUSED; routing to any of those
    produces a connection failure.
    """
    return (target.get('TargetHealth') or {}).get('State') == _TARGET_STATE_AVAILABLE


def _target_matches_instance(target: Dict[str, Any], db_instance_id: str) -> bool:
    """Return True when a target is a healthy RDS instance target for this instance.

    ``Type`` matters: it excludes TRACKED_CLUSTER and RDS_SERVERLESS_ENDPOINT
    entries, whose RdsResourceId is a cluster identifier that could collide with
    an instance name.

    Deliberately also excludes an Aurora *member* instance. Members appear as
    RDS_INSTANCE targets, but a proxy fronting a cluster cannot be asked for one
    specific member -- it chooses the backend -- so matching one would promise
    something the proxy does not honor. Aurora is matched on the cluster entry
    instead; see _cluster_target_matches.
    """
    return (
        target.get('Type') == _TARGET_TYPE_RDS_INSTANCE
        and not target.get('TrackedClusterId')
        and target.get('RdsResourceId') == db_instance_id
        and _target_is_healthy(target)
    )


def _cluster_target_matches(target: Dict[str, Any], cluster_identifier: str) -> bool:
    """Return True when a target is the TRACKED_CLUSTER entry for this cluster.

    Health is NOT checked here, because the cluster entry carries no TargetHealth
    field at all -- see the comment on _TARGET_TYPE_TRACKED_CLUSTER. Usability is
    established from the member entries by ``_cluster_has_healthy_member``.
    """
    return target.get('Type') == _TARGET_TYPE_TRACKED_CLUSTER and (
        target.get('RdsResourceId') == cluster_identifier
        or target.get('TrackedClusterId') == cluster_identifier
    )


def _cluster_has_healthy_member(targets: List[Dict[str, Any]], want_read_only: bool) -> bool:
    """Return True when the cluster has a healthy member able to serve this role.

    Routing a read-only connection to a proxy whose only healthy member is the
    writer would silently serve reads from the primary, so the role the caller
    asked for has to actually be backed by something healthy.
    """
    wanted = _TARGET_ROLE_READ_ONLY if want_read_only else _TARGET_ROLE_READ_WRITE
    return any(
        target.get('Type') == _TARGET_TYPE_RDS_INSTANCE
        and target.get('Role') == wanted
        and _target_is_healthy(target)
        for target in targets
    )


def find_proxy_for_instance(db_instance_id: str, region: str) -> Optional[Dict[str, Any]]:
    """Find an available RDS Proxy with a healthy target for a standalone DB instance.

    See ``_find_proxy`` for the shared semantics. Aurora clusters use
    ``find_proxy_for_cluster`` instead, because a proxy fronts the cluster rather
    than any individual instance.

    Args:
        db_instance_id: The RDS DB instance identifier to look up.
        region: AWS region (e.g., 'us-east-1').

    Returns:
        The matching DBProxy dict, or None if no usable proxy fronts the instance.
    """
    return _find_proxy(db_instance_id, region, is_cluster=False, want_read_only=False)


def find_proxy_for_cluster(
    cluster_identifier: str, region: str, want_read_only: bool
) -> Optional[Dict[str, Any]]:
    """Find an available RDS Proxy fronting an Aurora cluster, able to serve a role.

    ``want_read_only`` describes what the caller asked for -- it is derived from
    which cluster endpoint they supplied, not from anything the LLM chose freely.
    A proxy only counts as a match when it has a healthy member able to serve that
    role, so a read-only request is never satisfied by a proxy whose only healthy
    member is the writer.

    Args:
        cluster_identifier: The Aurora DB cluster identifier.
        region: AWS region (e.g., 'us-east-1').
        want_read_only: True when the caller asked for the cluster reader endpoint.

    Returns:
        The matching DBProxy dict, or None if no usable proxy fronts the cluster.
    """
    return _find_proxy(cluster_identifier, region, is_cluster=True, want_read_only=want_read_only)


def _find_proxy(
    target_id: str, region: str, is_cluster: bool, want_read_only: bool
) -> Optional[Dict[str, Any]]:
    """Look up a usable proxy, memoized per (region, target, shape, role).

    Returns the whole ``DBProxy`` object rather than just an endpoint so the caller
    can check its ``Auth`` configuration against the connection method in use -- a
    proxy that fronts the target is not necessarily one this server can
    authenticate to. See ``proxy_supports_connection``.

    Best-effort by design: any API or permission failure logs and returns None so
    the caller falls back to a direct connection rather than failing.

    The role is part of the cache key because the answer genuinely differs: the
    same cluster can have a usable proxy for writes and none for reads.
    """
    cache_key = (region, target_id, is_cluster, want_read_only)
    now = time.monotonic()
    with _proxy_lookup_cache_lock:
        cached = _proxy_lookup_cache.get(cache_key)
        if cached and cached[0] > now:
            logger.debug(f"Using cached RDS Proxy lookup for '{target_id}' in '{region}'")
            return cached[1]

    result = _find_proxy_uncached(target_id, region, is_cluster, want_read_only)

    with _proxy_lookup_cache_lock:
        _proxy_lookup_cache[cache_key] = (time.monotonic() + _PROXY_LOOKUP_TTL_SECONDS, result)
    return result


def _find_proxy_uncached(
    target_id: str, region: str, is_cluster: bool, want_read_only: bool
) -> Optional[Dict[str, Any]]:
    """Do the actual proxy search. See _find_proxy for semantics."""
    kind = 'cluster' if is_cluster else 'instance'
    logger.info(f"Looking for RDS Proxy fronting {kind} '{target_id}' in region '{region}'")

    matches: List[Dict[str, Any]] = []
    try:
        rds_client = internal_create_rds_client(region=region)

        proxy_paginator = rds_client.get_paginator('describe_db_proxies')
        for proxy_page in proxy_paginator.paginate():
            for proxy in proxy_page.get('DBProxies', []):
                proxy_name = proxy.get('DBProxyName', '')
                proxy_status = proxy.get('Status', '')

                if proxy_status != 'available':
                    logger.debug(f"Skipping proxy '{proxy_name}' with status '{proxy_status}'")
                    continue

                try:
                    # Collected rather than streamed: the cluster case needs to
                    # see the member entries to establish health, because the
                    # TRACKED_CLUSTER entry carries none.
                    targets: List[Dict[str, Any]] = []
                    targets_paginator = rds_client.get_paginator('describe_db_proxy_targets')
                    for targets_page in targets_paginator.paginate(DBProxyName=proxy_name):
                        targets.extend(targets_page.get('Targets', []))
                except ClientError as e:
                    code = e.response['Error']['Code']
                    message = e.response['Error']['Message']
                    if code in _ACCESS_DENIED_CODES:
                        # Not a per-proxy problem: the caller lacks the permission
                        # outright, so every remaining proxy would fail the same
                        # way. Warn once and fall back.
                        logger.warning(
                            f'Not authorized to describe RDS Proxy targets in '
                            f"region '{region}': {code} - {message}. Add "
                            f'rds:DescribeDBProxyTargets to enable proxy '
                            f'detection. Falling back to a direct connection.'
                        )
                        return None
                    logger.warning(
                        f"Failed to describe targets for proxy '{proxy_name}': {code} - {message}"
                    )
                    continue

                if is_cluster:
                    if not any(_cluster_target_matches(t, target_id) for t in targets):
                        continue
                    if not _cluster_has_healthy_member(targets, want_read_only):
                        role = 'read-only' if want_read_only else 'read/write'
                        logger.info(
                            f"Proxy '{proxy_name}' fronts cluster '{target_id}' but has no "
                            f'healthy {role} member; treating as no proxy.'
                        )
                        continue
                    matches.append(proxy)
                elif any(_target_matches_instance(t, target_id) for t in targets):
                    matches.append(proxy)

    except ClientError as e:
        logger.warning(
            f"Failed to look up RDS Proxies in region '{region}': "
            f'{e.response["Error"]["Code"]} - {e.response["Error"]["Message"]}. '
            f'Falling back to a direct connection.'
        )
        return None
    except Exception as e:
        logger.warning(
            f"Unexpected error during RDS Proxy lookup in region '{region}': "
            f'{type(e).__name__}: {e}. Falling back to a direct connection.'
        )
        return None

    if not matches:
        logger.info(f"No RDS Proxy found for {kind} '{target_id}' in region '{region}'")
        return None

    # Deterministic choice: the API returns proxies in no guaranteed order, and
    # silently depending on that order would make behavior vary between calls.
    matches.sort(key=lambda p: p.get('DBProxyName', ''))
    chosen = matches[0]
    if len(matches) > 1:
        logger.warning(
            f"{len(matches)} RDS Proxies front {kind} '{target_id}': "
            f'{[p.get("DBProxyName", "") for p in matches]}. '
            f"Using '{chosen.get('DBProxyName', '')}' (first by name). Set "
            f'--rds_proxy off and supply the intended proxy endpoint directly if '
            f'this is not the one you want.'
        )

    logger.info(
        f"Found RDS Proxy '{chosen.get('DBProxyName', '')}' "
        f'(endpoint: {chosen.get("Endpoint", "")}) '
        f"fronting {kind} '{target_id}'"
    )
    return chosen


def select_proxy_endpoint(
    proxy: Dict[str, Any], region: str, want_read_only: bool
) -> Tuple[Optional[str], str]:
    """Pick the proxy endpoint that serves the role the caller asked for.

    A proxy's default endpoint is READ_WRITE and routes to the current writer.
    Read-only traffic needs a separate ``DBProxyEndpoint`` with
    ``TargetRole=READ_ONLY``, which balances across the Aurora replicas. Using the
    default for a read-only request would silently serve reads from the primary,
    defeating the reason the caller asked for the reader endpoint, so this returns
    None instead and the caller connects directly.

    Args:
        proxy: A DBProxy dict as returned by the find_proxy_for_* functions.
        region: AWS region (e.g., 'us-east-1').
        want_read_only: True when the caller asked for a read-only endpoint.

    Returns:
        ``(endpoint, reason)``; endpoint is None when no suitable one exists. The
        reason is for logging either way.
    """
    proxy_name = proxy.get('DBProxyName', '')

    if not want_read_only:
        # The default endpoint is read/write and follows failover; no extra call.
        default_endpoint = proxy.get('Endpoint', '') or None
        if not default_endpoint:
            return (None, f"proxy '{proxy_name}' reports no default endpoint")
        return (default_endpoint, f"default read/write endpoint of proxy '{proxy_name}'")

    try:
        rds_client = internal_create_rds_client(region=region)
        paginator = rds_client.get_paginator('describe_db_proxy_endpoints')
        read_only: List[Dict[str, Any]] = []
        for page in paginator.paginate(DBProxyName=proxy_name):
            for endpoint in page.get('DBProxyEndpoints', []):
                if (
                    endpoint.get('TargetRole') == _TARGET_ROLE_READ_ONLY
                    and endpoint.get('Status') == 'available'
                ):
                    read_only.append(endpoint)
    except ClientError as e:
        return (
            None,
            f"could not list endpoints for proxy '{proxy_name}': "
            f'{e.response["Error"]["Code"]} - {e.response["Error"]["Message"]}',
        )
    except Exception as e:
        return (
            None,
            f"could not list endpoints for proxy '{proxy_name}': {type(e).__name__}: {e}",
        )

    if not read_only:
        return (
            None,
            f"proxy '{proxy_name}' has no available READ_ONLY endpoint, so it cannot "
            f'serve a read-only connection without silently using the writer',
        )

    read_only.sort(key=lambda e: e.get('DBProxyEndpointName', ''))
    chosen = read_only[0]
    return (
        chosen.get('Endpoint', '') or None,
        f"READ_ONLY endpoint '{chosen.get('DBProxyEndpointName', '')}' of proxy '{proxy_name}'",
    )


def proxy_supports_connection(
    proxy: Dict[str, Any],
    connection_method: str,
    secret_arn: str,
) -> Tuple[bool, str]:
    """Check whether a proxy will accept the connection this server is about to make.

    A proxy that fronts the instance is not necessarily one we can authenticate to.
    RDS Proxy only accepts users whose secrets are registered in its ``Auth`` list,
    and each entry independently decides whether IAM auth is disallowed, permitted,
    or mandatory. Routing to an incompatible proxy turns a working direct
    connection into an authentication failure, which is exactly the regression that
    makes proxy routing opt-in.

    Matching rules, per ``UserAuthConfigInfo`` entry:

    - ``IAMAuth=REQUIRED`` accepts only PG_WIRE_IAM_PROTOCOL; a password connection
      is rejected by the proxy.
    - ``IAMAuth=DISABLED`` accepts only password auth; an IAM token is rejected.
    - ``IAMAuth=ENABLED`` accepts either.
    - For password auth the entry's ``SecretArn`` must be the secret we will
      actually authenticate with, otherwise the proxy has no credentials for us.

    Args:
        proxy: A DBProxy dict as returned by find_proxy_for_instance or
            find_proxy_for_cluster.
        connection_method: The ConnectionMethod value in use.
        secret_arn: The Secrets Manager ARN this connection will authenticate with,
            or '' when none is resolved (valid on the IAM path).

    Returns:
        ``(True, reason)`` when the proxy should accept the connection, else
        ``(False, reason)``. The reason is for logging in both cases.
    """
    proxy_name = proxy.get('DBProxyName', '')

    if connection_method == ConnectionMethod.RDS_API:
        # The Data API talks HTTPS to the cluster, never the Postgres wire
        # protocol, so a proxy is not on its path at all.
        return (False, f"connection method '{connection_method}' does not use an RDS Proxy")

    auth_entries = proxy.get('Auth') or []
    if not auth_entries:
        return (False, f"proxy '{proxy_name}' has no Auth entries configured")

    is_iam = connection_method == ConnectionMethod.PG_WIRE_IAM_PROTOCOL
    rejections: List[str] = []

    for entry in auth_entries:
        iam_auth = (entry.get('IAMAuth') or 'DISABLED').upper()
        entry_secret = entry.get('SecretArn') or ''
        described = entry.get('UserName') or entry_secret or '<unnamed>'

        if is_iam:
            if iam_auth in ('REQUIRED', 'ENABLED'):
                return (
                    True,
                    f"proxy '{proxy_name}' entry '{described}' permits IAM auth "
                    f'(IAMAuth={iam_auth})',
                )
            rejections.append(f"'{described}' has IAMAuth={iam_auth}")
            continue

        # Password auth.
        if iam_auth == 'REQUIRED':
            rejections.append(f"'{described}' requires IAM auth (IAMAuth=REQUIRED)")
            continue
        if not secret_arn:
            rejections.append(f"'{described}' needs a secret but none is configured")
            continue
        if entry_secret != secret_arn:
            rejections.append(f"'{described}' registers a different secret")
            continue
        return (
            True,
            f"proxy '{proxy_name}' entry '{described}' registers the secret in use "
            f'(IAMAuth={iam_auth})',
        )

    return (
        False,
        f"no Auth entry on proxy '{proxy_name}' accepts connection method "
        f"'{connection_method}': {'; '.join(rejections)}",
    )


def internal_get_instance_properties(target_endpoint: str, region: str) -> Dict[str, Any]:
    """Retrieve RDS instance properties from AWS.

    The endpoint is matched case-insensitively (DNS hostnames are) against the
    ``Endpoint.Address`` AWS reports. Callers must take the host from the
    returned record, never from ``target_endpoint``.
    """
    wanted = (target_endpoint or '').strip().lower()
    rds_client = internal_create_rds_client(region=region)
    paginator = rds_client.get_paginator('describe_db_instances')

    # Iterate through all instances
    try:
        for page in paginator.paginate():
            for instance in page['DBInstances']:
                endpoint = (instance.get('Endpoint') or {}).get('Address') or ''
                if wanted and endpoint.lower() == wanted:
                    return instance
    except ClientError as e:
        error_code = e.response['Error']['Code']
        logger.exception(
            f'AWS error fetching all instances in region:{region} '
            f'{error_code} - {e.response["Error"]["Message"]}'
        )
        raise
    except Exception as e:
        logger.exception(
            f'Error fetching all instances in region:{region}.  Error: {type(e).__name__}: {e}'
        )
        raise

    not_found_error = f"Instance with endpoint '{target_endpoint}' in region:{region} not found when getting its properties"
    logger.error(not_found_error)
    raise ValueError(not_found_error)


def internal_get_cluster_properties(cluster_identifier: str, region: str) -> Dict[str, Any]:
    """Retrieve RDS cluster properties from AWS.

    Args:
        cluster_identifier: RDS cluster identifier
        region: AWS region (e.g., 'us-east-1')

    Returns:
        Dict[str, Any]: Cluster properties from AWS RDS API

    Raises:
        ValueError: If cluster_identifier or region is empty
        ClientError: If AWS API call fails (cluster not found, access denied, etc.)
        NoCredentialsError: If AWS credentials not configured

    Example:
        >>> props = internal_get_cluster_properties('my-cluster', 'us-east-1')
        >>> print(props['Status'])
    """
    # Input validation
    if not cluster_identifier or not region:
        raise ValueError('cluster_identifier and region are required')

    logger.debug(f"Fetching properties for cluster '{cluster_identifier}' in '{region}' ")

    try:
        rds_client = internal_create_rds_client(region)
        response = rds_client.describe_db_clusters(DBClusterIdentifier=cluster_identifier)

        # Safely extract cluster properties
        clusters = response.get('DBClusters', [])
        if not clusters:
            raise ValueError(f"Cluster '{cluster_identifier}' not found in region '{region}'")

        cluster_properties = clusters[0]

        # Log summary only
        logger.debug(
            f"Retrieved cluster '{cluster_identifier}': "
            f'Status={cluster_properties.get("Status")}, '
            f'Engine={cluster_properties.get("Engine")}'
        )

        # Full properties at debug level
        logger.debug(
            f'Cluster properties: {json.dumps(cluster_properties, indent=2, default=str)}'
        )

        return cluster_properties

    except ClientError as e:
        error_code = e.response['Error']['Code']
        logger.exception(
            f"AWS error fetching cluster '{cluster_identifier}': "
            f'{error_code} - {e.response["Error"]["Message"]}'
        )
        raise
    except Exception as e:
        logger.exception(f'Error fetching cluster properties: {type(e).__name__}: {e}')
        raise


def internal_create_express_cluster(cluster_identifier: str, region: str) -> Dict[str, Any]:
    """Create an Aurora PostgreSQL Express cluster.

    Args:
        cluster_identifier: Unique name for the cluster
        region: AWS region where the cluster is located

    Returns:
        Dict[str, Any]: Cluster properties

    Raises:
        ValueError: If cluster_identifier is invalid
        ClientError: If AWS API call fails
    """
    rds_client = internal_create_rds_client(region)

    # Add default tags
    tags = []
    tags.append({'Key': 'CreatedBy', 'Value': 'MCP'})

    logger.info(f'Creating Aurora Postgres Express cluster: {cluster_identifier}')

    try:
        cluster_create_start_time = time.time()
        rds_client.create_db_cluster(
            DBClusterIdentifier=cluster_identifier,
            Engine='aurora-postgresql',
            WithExpressConfiguration=True,
            Tags=tags,
        )

        logger.info('Waiting for cluster to become available...')
        waiter = rds_client.get_waiter('db_cluster_available')
        waiter.wait(
            DBClusterIdentifier=cluster_identifier, WaiterConfig={'Delay': 5, 'MaxAttempts': 120}
        )

        result = rds_client.describe_db_clusters(DBClusterIdentifier=cluster_identifier)[
            'DBClusters'
        ][0]

        cluster_create_stop_time = time.time()
        elapsed_time = cluster_create_stop_time - cluster_create_start_time
        logger.info(
            f'Express Cluster {cluster_identifier} created successfully and took {elapsed_time:.2f} seconds'
        )
        return result

    except ClientError as e:
        logger.exception(
            f"AWS error creating express cluster '{cluster_identifier}': "
            f'{e.response["Error"]["Code"]} - {e.response["Error"]["Message"]}'
        )
        raise
    except Exception as e:
        logger.exception(
            f"Error creating express cluster '{cluster_identifier}': {type(e).__name__}: {e}"
        )
        raise


def internal_create_serverless_cluster(
    region: str,
    cluster_identifier: str,
    engine_version: str,
    database_name: str,
    master_username: str = 'postgres',
    min_capacity: float = 0.5,
    max_capacity: float = 4,
    enable_cloudwatch_logs: bool = True,
    publicly_accessible: bool = False,
    vpc_security_group_ids: Optional[List[str]] = None,
    enable_iam_auth: bool = False,
) -> Dict[str, Any]:
    """Create an Aurora PostgreSQL cluster with a single writer instance.

    Credentials are automatically managed by AWS Secrets Manager.

    Args:
        region: region of the cluster
        cluster_identifier: Name of the Aurora cluster
        engine_version: PostgreSQL engine version (e.g., '15.3', '14.7')
        database_name: Name of the default database
        master_username: Master username for the database
        min_capacity: minimum ACU capacity
        max_capacity: maximum ACU capacity
        enable_cloudwatch_logs: Enable CloudWatch logs export
        publicly_accessible: Whether the writer instance gets a public
            DNS name. Test-only path — never exposed via the MCP
            create_cluster tool. Default False keeps production behaviour
            unchanged.
        vpc_security_group_ids: Optional list of pre-existing VPC SGs to
            attach to the cluster. Test-only path. Default None lets RDS
            apply the VPC's default SG.
        enable_iam_auth: Enable IAM database authentication on the cluster
            (``EnableIAMDatabaseAuthentication``). Default False. This only
            *permits* IAM token auth in addition to password auth; it does not
            disable password auth, and it is a capability toggle — a DB role
            still needs ``GRANT rds_iam`` plus an ``rds-db:connect`` IAM policy
            to actually connect via IAM.

    Returns:
        Dictionary containing cluster information and secret ARN
    """
    if not region:
        raise ValueError('region is required')
    if not cluster_identifier:
        raise ValueError('cluster_identifier is required')
    if not engine_version:
        raise ValueError('engine_version is required')
    if not database_name:
        raise ValueError('database_name is required')

    rds_client = internal_create_rds_client(region=region)

    # Add default tags
    tags = []
    tags.append({'Key': 'CreatedBy', 'Value': 'MCP'})

    # Prepare CloudWatch logs
    enable_cloudwatch_logs_exports = []
    if enable_cloudwatch_logs:
        enable_cloudwatch_logs_exports = ['postgresql']

    try:
        # Create the Aurora cluster
        logger.info(
            f'Creating Aurora PostgreSQL cluster:{cluster_identifier} '
            f'region:{region} engine_version:{engine_version} database_name:{database_name} '
            f'master_username:{master_username}'
        )

        cluster_params = {
            'DBClusterIdentifier': cluster_identifier,
            'Engine': 'aurora-postgresql',
            'EngineVersion': engine_version,
            'MasterUsername': master_username,
            'DatabaseName': database_name,
            'ManageMasterUserPassword': True,  # Enable Secrets Manager integration
            'Tags': tags,
            'DeletionProtection': False,  # Set to True for production
            'CopyTagsToSnapshot': True,
            'EnableHttpEndpoint': True,  # Enable for Data API if needed
            'EnableCloudwatchLogsExports': enable_cloudwatch_logs_exports,
        }

        if vpc_security_group_ids:
            cluster_params['VpcSecurityGroupIds'] = list(vpc_security_group_ids)

        if enable_iam_auth:
            cluster_params['EnableIAMDatabaseAuthentication'] = True

        cluster_params['ServerlessV2ScalingConfiguration'] = {
            'MinCapacity': min_capacity,
            'MaxCapacity': max_capacity,
        }

        # Create the cluster
        cluster_create_start_time = time.time()
        cluster_response = rds_client.create_db_cluster(**cluster_params)

        cluster_info = cluster_response['DBCluster']
        logger.info(
            f'Cluster {cluster_identifier} creation call started successfully. Status: {cluster_info["Status"]}'
        )

        # Wait for cluster to be available
        logger.info('Waiting for cluster to become available...')
        waiter = rds_client.get_waiter('db_cluster_available')
        waiter.wait(
            DBClusterIdentifier=cluster_identifier, WaiterConfig={'Delay': 5, 'MaxAttempts': 120}
        )

        logger.info(f'Cluster {cluster_identifier} is now available')
        cluster_create_stop_time = time.time()
        elapsed_time = cluster_create_stop_time - cluster_create_start_time
        logger.info(f'Cluster creation {cluster_identifier} took {elapsed_time:.2f} seconds')

        # Create the writer instance
        instance_identifier = f'{cluster_identifier}-instance-1'
        logger.info(f'Creating writer instance: {instance_identifier}')

        instance_params = {
            'DBInstanceIdentifier': instance_identifier,
            'DBInstanceClass': 'db.serverless',
            'Engine': 'aurora-postgresql',
            'DBClusterIdentifier': cluster_identifier,
            'PubliclyAccessible': publicly_accessible,
            'Tags': tags,
            'CopyTagsToSnapshot': True,
        }

        instance_create_start_time = time.time()
        rds_client.create_db_instance(**instance_params)

        logger.info(f'Writer instance {instance_identifier} created successfully')

        # Wait for instance to be available
        logger.info(f'Waiting for instance {instance_identifier} to become available...')
        instance_waiter = rds_client.get_waiter('db_instance_available')
        instance_waiter.wait(
            DBInstanceIdentifier=instance_identifier,
            WaiterConfig={
                'Delay': 1,  # check every  seconds
                'MaxAttempts': 1800,  # Try up to 1800 time = 30 mins
            },
        )

        logger.info(f'Instance {instance_identifier} is now available')
        instance_create_stop_time = time.time()
        elapsed_time = instance_create_stop_time - instance_create_start_time
        logger.info(f'Instance creation {instance_identifier} took {elapsed_time:.2f} seconds')

        # Get the final cluster details including the secret ARN
        final_cluster = rds_client.describe_db_clusters(DBClusterIdentifier=cluster_identifier)[
            'DBClusters'
        ][0]

        return final_cluster

    except ClientError as e:
        logger.exception(
            f"AWS error creating serverless cluster '{cluster_identifier}': "
            f'{e.response["Error"]["Code"]} - {e.response["Error"]["Message"]}'
        )
        raise
    except Exception as e:
        logger.exception(
            f"Error creating serverless cluster '{cluster_identifier}': {type(e).__name__}: {e}"
        )
        raise


def setup_aurora_iam_policy_for_current_user(
    db_user: str, cluster_resource_id: str, cluster_region: str
) -> Optional[str]:
    """Create or update IAM policy for Aurora access.

    Maintains one policy per user, adding new clusters as they're created.

    ⚠️  If running as assumed role, this will attempt to attach the policy to
        the BASE ROLE (not the session). This requires iam:AttachRolePolicy permission.

    Args:
        db_user: PostgreSQL username (must have rds_iam role granted in database)
        cluster_resource_id: The DBI resource ID (e.g., 'cluster-ABCD123XYZ')
        cluster_region: AWS region where the Aurora cluster is located

    Returns:
        Policy ARN if successful, None otherwise

    Raises:
        ValueError: If running as federated user, root, or invalid identity
        boto3 exceptions: For AWS API errors (except AccessDenied on attach)
    """
    # Validate inputs
    if not db_user or not isinstance(db_user, str):
        raise ValueError('db_user must be a non-empty string')
    if not cluster_resource_id or not isinstance(cluster_resource_id, str):
        raise ValueError('cluster_resource_id must be a non-empty string')
    if not cluster_region or not isinstance(cluster_region, str):
        raise ValueError('cluster_region must be a non-empty string')

    # Initialize clients
    sts = boto3.client('sts', config=Config(user_agent_extra=__user_agent__))
    iam = boto3.client('iam', config=Config(user_agent_extra=__user_agent__))

    # 1. Get current IAM identity
    try:
        identity = sts.get_caller_identity()
        account_id = identity['Account']
        arn = identity['Arn']
        user_id = identity['UserId']

        logger.debug('Current Identity:')
        logger.debug(f'  ARN: {arn}')
        logger.debug(f'  Account: {account_id}')
        logger.debug(f'  UserID: {user_id}')

    except Exception as e:
        logger.exception(f'❌ Error getting caller identity: {e}')
        raise

    # ============================================================================
    # 🔵 MODIFIED: Extract base role from assumed role session
    # ============================================================================
    # 2. Extract username/role from ARN and determine identity type
    current_user = None
    current_role = None
    identity_type = None

    if ':user/' in arn:
        # Standard IAM user: arn:aws:iam::123456789012:user/username
        current_user = arn.split(':user/')[-1].split('/')[-1]
        identity_type = 'user'
        logger.debug('  Type: IAM User')
        logger.debug(f'  Username: {current_user}')

    elif ':assumed-role/' in arn:
        # 🔵 MODIFIED: Extract BASE ROLE name from assumed role session
        # Assumed role ARN: arn:aws:sts::123456789012:assumed-role/RoleName/session-name
        # We want to extract "RoleName" (the base role)
        parts = arn.split(':assumed-role/')[-1].split('/')
        current_role = parts[0]  # This is the BASE ROLE name
        session_name = parts[1] if len(parts) > 1 else 'unknown'

        identity_type = 'role'
        logger.debug('  Type: Assumed Role Session')
        logger.debug(f'  Base Role: {current_role}')
        logger.debug(f'  Session Name: {session_name}')
        logger.debug(f'  → Will attach policy to base role: {current_role}')
        logger.warning(
            f"⚠️  Policy will be attached to role '{current_role}'\n"
            f'   This will grant Aurora access to ALL users/services that assume this role.'
        )

    elif ':federated-user/' in arn:
        logger.error('  Type: Federated User')
        raise ValueError(
            'Cannot attach policies to federated users.\n'
            'Please use the parent IAM user or role instead.'
        )

    elif ':root' in arn:
        logger.error('  Type: Root User')
        raise ValueError(
            'Cannot (and should not) attach policies to root user.\n'
            'Please use an IAM user instead.'
        )

    else:
        raise ValueError(f'Unexpected ARN format: {arn}')

    # 3. Prepare new resource ARN
    policy_name = f'AuroraIAMAuth-{db_user}'
    policy_arn = f'arn:aws:iam::{account_id}:policy/{policy_name}'

    new_resource_arn = (
        f'arn:aws:rds-db:{cluster_region}:{account_id}:dbuser:{cluster_resource_id}/{db_user}'
    )

    logger.debug('\nPolicy Configuration:')
    logger.debug(f'  Policy Name: {policy_name}')
    logger.debug(f'  New Resource: {new_resource_arn}')
    logger.debug(f'  Cluster Region: {cluster_region}')
    logger.debug(f'  Cluster Resource ID: {cluster_resource_id}')

    # 4. Create or update policy

    try:
        # Try to get existing policy
        existing_policy = iam.get_policy(PolicyArn=policy_arn)
        logger.debug(f'Policy already exists: {policy_name}')

        # Get current policy document
        policy_version = iam.get_policy_version(
            PolicyArn=policy_arn, VersionId=existing_policy['Policy']['DefaultVersionId']
        )

        current_doc = policy_version['PolicyVersion']['Document']
        current_resources = current_doc['Statement'][0]['Resource']

        # Normalize to list (could be string or list)
        if isinstance(current_resources, str):
            current_resources = [current_resources]

        logger.debug(f'  Current resources in policy: {len(current_resources)}')
        for idx, res in enumerate(current_resources, 1):
            logger.debug(f'    {idx}. {res}')

        # Check if new resource already exists
        if new_resource_arn in current_resources:
            logger.debug('Cluster already included in policy - no update needed')
        else:
            # Add new resource to the list
            current_resources.append(new_resource_arn)
            logger.debug('Adding new cluster to policy...')

            # Create updated policy document
            updated_doc = {
                'Version': '2012-10-17',
                'Statement': [
                    {'Effect': 'Allow', 'Action': 'rds-db:connect', 'Resource': current_resources}
                ],
            }

            # Handle AWS policy version limits (max 5 versions per policy)
            versions = iam.list_policy_versions(PolicyArn=policy_arn)['Versions']
            logger.debug(f'  Current policy versions: {len(versions)}/5')

            if len(versions) >= 5:
                # Find oldest non-default version to delete
                non_default_versions = [v for v in versions if not v['IsDefaultVersion']]
                if non_default_versions:
                    oldest_version = sorted(non_default_versions, key=lambda v: v['CreateDate'])[0]
                    logger.debug(
                        f'  Deleting oldest version: {oldest_version["VersionId"]} (created {oldest_version["CreateDate"]})'
                    )
                    iam.delete_policy_version(
                        PolicyArn=policy_arn, VersionId=oldest_version['VersionId']
                    )

            # Create new policy version
            new_version = iam.create_policy_version(
                PolicyArn=policy_arn,
                PolicyDocument=json.dumps(updated_doc, indent=2),
                SetAsDefault=True,
            )

            logger.info(
                f'Updated IAM policy {policy_name}: added cluster '
                f'{cluster_resource_id} (version {new_version["PolicyVersion"]["VersionId"]}, '
                f'{len(current_resources)} resources total)'
            )

    except iam.exceptions.NoSuchEntityException:
        # Policy doesn't exist - create new one
        logger.debug("Policy doesn't exist, creating new policy...")

        policy_document = {
            'Version': '2012-10-17',
            'Statement': [
                {'Effect': 'Allow', 'Action': 'rds-db:connect', 'Resource': [new_resource_arn]}
            ],
        }

        try:
            policy_response = iam.create_policy(
                PolicyName=policy_name,
                PolicyDocument=json.dumps(policy_document, indent=2),
                Description=f'IAM authentication for Aurora PostgreSQL user {db_user} across all clusters',
            )
            policy_arn = policy_response['Policy']['Arn']
            logger.info(f'Created new IAM policy: {policy_name}')
            logger.debug(f'  Policy ARN: {policy_arn}')

        except iam.exceptions.EntityAlreadyExistsException:
            logger.debug('Policy was just created by another process')

        except Exception as e:
            logger.exception(f'\n❌ Error creating policy: {e}')
            raise

    except Exception as e:
        logger.exception(f'\n❌ Error checking/updating policy: {e}')
        raise

    # ============================================================================
    # 🔵 MODIFIED: Attach to base role with better error handling
    # ============================================================================
    # 5. Attach policy to current user OR base role
    try:
        if identity_type == 'user':
            # IAM User - attach directly
            attached_policies = iam.list_attached_user_policies(UserName=current_user)
            already_attached = any(
                p['PolicyArn'] == policy_arn for p in attached_policies['AttachedPolicies']
            )

            if already_attached:
                logger.debug(f'Policy already attached to user: {current_user}')
            else:
                iam.attach_user_policy(UserName=current_user, PolicyArn=policy_arn)
                logger.info(f'Attached policy {policy_name} to user: {current_user}')

            # Display summary
            logger.debug(f'Attached policies for user {current_user}:')
            attached_policies = iam.list_attached_user_policies(UserName=current_user)
            for policy in attached_policies['AttachedPolicies']:
                marker = '  → ' if policy['PolicyArn'] == policy_arn else '    '
                logger.debug(f'{marker}{policy["PolicyName"]}')

        elif identity_type == 'role':
            # 🔵 MODIFIED: Attach to BASE ROLE (not session)
            logger.debug(f'Attempting to attach policy to base role: {current_role}')

            try:
                # Check if already attached to the base role
                attached_policies = iam.list_attached_role_policies(RoleName=current_role)
                already_attached = any(
                    p['PolicyArn'] == policy_arn for p in attached_policies['AttachedPolicies']
                )

                if already_attached:
                    logger.debug(f'Policy already attached to role: {current_role}')
                else:
                    # Attach to the BASE ROLE
                    iam.attach_role_policy(RoleName=current_role, PolicyArn=policy_arn)
                    logger.info(f'Attached policy {policy_name} to role: {current_role}')
                    logger.warning(
                        f"⚠️  All users/services assuming role '{current_role}' now have Aurora access"
                    )

                # Display summary
                logger.debug(f'Attached policies for role {current_role}:')
                attached_policies = iam.list_attached_role_policies(RoleName=current_role)
                for policy in attached_policies['AttachedPolicies']:
                    marker = '  → ' if policy['PolicyArn'] == policy_arn else '    '
                    logger.debug(f'{marker}{policy["PolicyName"]}')

            except iam.exceptions.NoSuchEntityException:
                logger.exception(f"\n❌ Role '{current_role}' not found")
                raise
            except ClientError as e:
                # The IAM client models no AccessDeniedException: access denied
                # arrives as a plain ClientError. Tolerate only that; anything
                # else (throttling, service errors) surfaces unchanged.
                if e.response.get('Error', {}).get('Code') not in _ACCESS_DENIED_CODES:
                    raise
                logger.exception(
                    f"\n❌ Access Denied: Cannot attach policy to role '{current_role}'"
                )
                logger.error(
                    "   Your session lacks 'iam:ListAttachedRolePolicies' or "
                    "'iam:AttachRolePolicy' on this role"
                )
                logger.info(f'\n✓ Policy created successfully: {policy_arn}')
                logger.info('   But could not be attached automatically.')
                logger.info('\n📋 MANUAL STEPS REQUIRED:')
                logger.info('\n Option 1: Have an administrator attach the policy to the role')
                logger.info('   aws iam attach-role-policy \\')
                logger.info(f'     --role-name {current_role} \\')
                logger.info(f'     --policy-arn {policy_arn}')
                logger.info('\n Option 2: Attach to your individual IAM user (if you have one)')
                logger.info('   aws iam attach-user-policy \\')
                logger.info('     --user-name YOUR_IAM_USERNAME \\')
                logger.info(f'     --policy-arn {policy_arn}')
                logger.info('\n Option 3: Grant the role permission to attach policies')
                logger.info(
                    f"   (Admin needs to add iam:AttachRolePolicy to role '{current_role}')"
                )

                # Return policy ARN even though not attached
                return policy_arn

        return policy_arn

    except iam.exceptions.NoSuchEntityException:
        entity_name = current_user if identity_type == 'user' else current_role
        entity_type = 'User' if identity_type == 'user' else 'Role'
        logger.exception(f"\n❌ Error: {entity_type} '{entity_name}' not found")
        raise

    except iam.exceptions.LimitExceededException:
        entity_name = current_user if identity_type == 'user' else current_role
        entity_type = 'user' if identity_type == 'user' else 'role'
        logger.exception(
            f"\n❌ Error: Managed policy limit exceeded for {entity_type} '{entity_name}'"
        )
        raise

    except Exception as e:
        logger.exception(f'\n❌ Error attaching policy: {e}')
        raise


def internal_delete_cluster(region: str, cluster_id: str) -> None:
    """Delete an existing Amazon RDS (Aurora) cluster.

    Args:
        region: AWS region where the cluster is located
        cluster_id: The DB cluster identifier

    Raises:
        ClientError: If deletion fails or the cluster is not found
        Exception: If cluster was not created by MCP tool (safety check)
    """
    rds = internal_create_rds_client(region)

    # Check cluster exists and verify it was created by MCP
    try:
        resp = rds.describe_db_clusters(DBClusterIdentifier=cluster_id)
        cluster = resp['DBClusters'][0]
        status = cluster['Status']
        arn = cluster['DBClusterArn']

        tag_resp = rds.list_tags_for_resource(ResourceName=arn)
        tags = tag_resp.get('TagList', [])
        created_by_mcp = False
        if tags:
            for tag in tags:
                if tag['Key'] == 'CreatedBy' and tag['Value'] == 'MCP':
                    created_by_mcp = True
        logger.info(f"Found cluster '{cluster_id}' (status={status})")

        if not created_by_mcp:
            logger.error('Can only delete clusters created by MCP tool')
            raise Exception('Can only delete clusters created by MCP tool')

    except ClientError as e:
        if e.response['Error']['Code'] == 'DBClusterNotFoundFault':
            logger.info(f"Cluster '{cluster_id}' does not exist")
            return
        logger.exception(f"Error checking cluster '{cluster_id}' for deletion")
        raise

    # Delete all DB instances in the cluster
    members = cluster.get('DBClusterMembers', [])
    instance_ids = [m['DBInstanceIdentifier'] for m in members]

    if instance_ids:
        logger.info(f'Deleting {len(instance_ids)} instance(s): {", ".join(instance_ids)}')

    for inst_id in instance_ids:
        try:
            rds.delete_db_instance(
                DBInstanceIdentifier=inst_id,
                SkipFinalSnapshot=True,
                DeleteAutomatedBackups=True,
            )
            logger.info(f"Deletion of instance '{inst_id}' initiated")
        except ClientError as e:
            code = e.response['Error']['Code']
            if code in ('DBInstanceNotFound', 'DBInstanceNotFoundFault'):
                logger.info(f"Instance '{inst_id}' already deleted")
            else:
                logger.exception(f"Error deleting instance '{inst_id}': {e}")
                raise

    # Wait for all instances to be fully deleted (max ~20 minutes)
    max_instance_attempts = 240
    if instance_ids:
        logger.info('Waiting for instances to be deleted...')
    remaining = set(instance_ids)
    instance_attempts = 0

    while remaining:
        instance_attempts += 1
        if instance_attempts > max_instance_attempts:
            raise TimeoutError(
                f'Timed out waiting for instance(s) to be deleted: {", ".join(remaining)}'
            )
        done = []
        for inst_id in list(remaining):
            try:
                rds.describe_db_instances(DBInstanceIdentifier=inst_id)
                # still exists
            except ClientError as e:
                if e.response['Error']['Code'] in (
                    'DBInstanceNotFound',
                    'DBInstanceNotFoundFault',
                ):
                    logger.info(f"Instance '{inst_id}' deleted")
                    done.append(inst_id)
                else:
                    raise
        for d in done:
            remaining.discard(d)
        if remaining:
            time.sleep(5)

    # Delete cluster
    try:
        rds.delete_db_cluster(
            DBClusterIdentifier=cluster_id,
            SkipFinalSnapshot=True,
        )
        logger.info(f"Deletion of cluster '{cluster_id}' initiated")
    except ClientError as e:
        logger.exception(f"Error deleting cluster '{cluster_id}': {e}")
        raise

    # Poll for cluster deletion (max ~20 minutes)
    max_cluster_attempts = 240
    logger.info('Waiting for cluster to be deleted...')
    cluster_attempts = 0
    while True:
        cluster_attempts += 1
        if cluster_attempts > max_cluster_attempts:
            raise TimeoutError(f"Timed out waiting for cluster '{cluster_id}' to be deleted")
        try:
            rds.describe_db_clusters(DBClusterIdentifier=cluster_id)
            time.sleep(5)
        except ClientError as e:
            if e.response['Error']['Code'] == 'DBClusterNotFoundFault':
                logger.info(f"Cluster '{cluster_id}' deleted successfully")
                break
            else:
                raise

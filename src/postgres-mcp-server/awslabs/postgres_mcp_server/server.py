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

"""awslabs postgres MCP Server implementation."""

import argparse
import asyncio
import json
import sys
import threading
import time
from awslabs.postgres_mcp_server.connection.abstract_db_connection import AbstractDBConnection
from awslabs.postgres_mcp_server.connection.cp_api_connection import (
    DEFAULT_POSTGRES_PORT,
    PROXY_LISTEN_PORT,
    ClusterCreatedError,
    find_proxy_for_cluster,
    find_proxy_for_instance,
    internal_create_express_cluster,
    internal_create_serverless_cluster,
    internal_get_cluster_properties,
    internal_get_cluster_valid_endpoints,
    internal_get_instance_properties,
    proxy_supports_connection,
    select_proxy_endpoint,
    setup_aurora_iam_policy_for_current_user,
)
from awslabs.postgres_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
    DBConnectionMap,
)
from awslabs.postgres_mcp_server.connection.psycopg_pool_connection import (
    ALLOWED_SSLMODES,
    DEFAULT_SSLMODE,
    PsycopgPoolConnection,
    get_credentials_from_secret,
)
from awslabs.postgres_mcp_server.connection.rds_api_connection import RDSDataAPIConnection
from awslabs.postgres_mcp_server.sql_guard import SqlPolicyError, assert_executable
from botocore.exceptions import BotoCoreError, ClientError
from contextlib import asynccontextmanager
from datetime import datetime
from functools import partial
from loguru import logger
from mcp.server.mcpserver import Context, MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS
from pydantic import Field
from typing import (
    Annotated,
    Any,
    AsyncIterator,
    Callable,
    Coroutine,
    Dict,
    List,
    Optional,
    Tuple,
)


if sys.version_info < (3, 11):
    from exceptiongroup import BaseExceptionGroup
else:
    from builtins import BaseExceptionGroup


# Max identifier length in bytes (NAMEDATALEN - 1, default compile-time constant)
MAX_IDENTIFIER_BYTES = 63

# Max number of parts: catalog.schema.table
MAX_PARTS = 3

db_connection_map = DBConnectionMap()
async_job_status: Dict[str, dict] = {}
async_job_status_lock = threading.Lock()
client_error_code_key = 'run_query ClientError code'
readonly_query = True
# Optional operator-supplied CA bundle for certificate verification on psycopg
# (PG Wire) connections, overriding the bundled Amazon RDS bundle. Set from
# --ca_bundle (a PEM path, or the sentinel 'system' for the OS trust store).
# None means use the bundled bundle (or system trust store as a last resort).
configured_ca_bundle: Optional[str] = None
# libpq SSL mode for psycopg (PG Wire) connections. Set from --sslmode; always
# one of ALLOWED_SSLMODES (the connection is always encrypted). Default is
# verify-full (AWS's production guidance): encrypted + CA chain + hostname
# verified against the bundled combined AWS CA (RDS private CAs + public Amazon
# roots), which connects to direct instances, cluster endpoints, and RDS Proxy
# out of the box. verify-ca / require are opt-downs for IP/tunnel/self-signed.
configured_sslmode: str = DEFAULT_SSLMODE

# Least-privilege guardrail policy for post-connect validation.
#   'warn' (default): log a warning but allow a connection whose Postgres role
#       is a superuser or a member of rds_superuser. Chosen as the default so
#       upgrades and express create_cluster (whose only role is the
#       rds_superuser master) don't break; operators are encouraged to set
#       'enforce' in production.
#   'enforce': reject such an over-privileged connection (fail-closed).
#   'off': skip the privilege check entirely (connectivity only).
# Set from the --privilege_check CLI arg in main().
PRIVILEGE_CHECK_ENFORCE = 'enforce'
PRIVILEGE_CHECK_WARN = 'warn'
PRIVILEGE_CHECK_OFF = 'off'
privilege_check_policy = PRIVILEGE_CHECK_WARN

# RDS Proxy auto-detection policy, set from --rds_proxy.
#   'off' (default): never look for a proxy. Behavior is identical to not having
#       this feature, which is why it is the default -- routing an existing
#       deployment through a proxy it was not configured for can turn a working
#       connection into an auth or reachability failure.
#   'auto': look for a proxy fronting the target and, when one is found that
#       will accept this connection method and secret, connect through it.
# Applies to standalone RDS instances (RPG) and to Aurora clusters (APG). For a
# cluster, only the writer and reader endpoints have proxy equivalents; a custom
# or member-instance endpoint always connects directly.
RDS_PROXY_OFF = 'off'
RDS_PROXY_AUTO = 'auto'
configured_rds_proxy_mode: str = RDS_PROXY_OFF

# Secrets Manager ARNs pinned to targets at server startup via repeatable
# --secret_arn <key>=<arn> flags. This map is an allowlist: a target with no
# entry is refused (the one exception is the IAM fallback for Aurora express
# clusters this process created, see express_clusters_created). There is no
# default ARN and no fallback to
# the cluster's or instance's master secret. Keys are lowercase and are
# compared against identities AWS reports, never against caller strings:
#   - DBClusterIdentifier for Aurora and RDS Multi-AZ DB clusters. Every
#     endpoint of a cluster (writer, reader, custom, member) uses the cluster's
#     pin, since a cluster's Postgres roles are shared by all its instances.
#   - Endpoint.Address for a standalone RDS instance (a read replica has its
#     own endpoint and so its own pin).
# Pins are read once at startup; changing them requires a server restart.
configured_secret_arns: Dict[str, str] = {}
# Aurora express clusters created by this server process through create_cluster,
# keyed by (region, DBClusterIdentifier) and mapped to the cluster's
# DbClusterResourceId. Only these may connect without a pin (as their master
# user, over PG_WIRE_IAM_PROTOCOL). AWS-reported express markers are not enough
# on their own: RestoreDBClusterFromSnapshot and RestoreDBClusterToPointInTime
# can set them, so a restored copy of another database would look express. The
# resource ID changes when a cluster is deleted and its name reused, so a
# replacement with the same name does not inherit the entry. Not persisted: after
# a restart, an express cluster needs a pin like any other target.
express_clusters_created: Dict[Tuple[str, str], str] = {}
# The express login probe in create_cluster retries while new IAM access takes
# effect. A privilege rejection is not retried.
EXPRESS_PROBE_ATTEMPTS = 4
EXPRESS_PROBE_RETRY_DELAY_SECONDS = 10.0
# A configured PG-wire connection is constructed and cached synchronously in
# main(), but its pool must not be initialized until MCP starts serving on its
# own event loop. The lifespan validates it on that loop before tool calls are
# accepted.
startup_pg_wire_connection: Optional[AbstractDBConnection] = None


class SecretArnConfigError(ValueError):
    """Raised when the --secret_arn values given at startup are invalid."""


def parse_secret_arn_args(values: Optional[List[str]]) -> Dict[str, str]:
    """Parse repeated ``--secret_arn <key>=<arn>`` values into the pin map.

    Keys are stripped and lowercased, because AWS reports cluster identifiers
    and endpoint hostnames in lowercase and treats them case-insensitively.

    Raises:
        SecretArnConfigError: for a value without ``=`` (a default ARN is not
            supported), an empty key or ARN, or a key given twice (including
            keys that differ only in case).
    """
    pins: Dict[str, str] = {}
    for raw in values or []:
        if '=' not in raw:
            raise SecretArnConfigError(
                f'Invalid --secret_arn value {raw!r}: expected '
                '<cluster identifier or instance endpoint>=<secret ARN>. A default '
                'ARN without a target is no longer supported; pin each target.'
            )
        key, _, arn = raw.partition('=')
        key = key.strip().lower()
        arn = arn.strip()
        if not key or not arn:
            raise SecretArnConfigError(
                f'Invalid --secret_arn value {raw!r}: both the target and the ARN '
                'must be non-empty.'
            )
        if key in pins:
            raise SecretArnConfigError(
                f'Duplicate --secret_arn target {key!r}: each target can be pinned '
                'once (targets are case-insensitive).'
            )
        pins[key] = arn
    return pins


def is_express_cluster(cluster_properties: Dict[str, Any]) -> bool:
    """Return whether AWS reports this cluster as an Aurora express cluster.

    describe_db_clusters has no explicit express flag. Express clusters are
    the only Aurora PostgreSQL clusters with an internet access gateway and
    without VPC networking. Only AWS-reported fields are consulted, so a caller
    cannot make a cluster count as express. A missing field means "not express"
    (fail closed).

    This does not show where a cluster came from: a cluster restored from a
    snapshot or to a point in time can carry the same fields. The unpinned
    master fallback therefore also requires the cluster to be in
    ``express_clusters_created``.
    """
    return (
        cluster_properties.get('Engine') == 'aurora-postgresql'
        and cluster_properties.get('InternetAccessGatewayEnabled') is True
        and cluster_properties.get('VPCNetworkingEnabled') is False
    )


class TargetArgumentError(ValueError):
    """A connection target or argument the server refuses, worded for both readers.

    ``str(error)`` is the tool-facing text the AI reads; it names tool
    parameters. ``cli_message`` says the same thing to the operator in terms
    of command-line flags, for when the startup connection is refused.
    """

    def __init__(self, tool_message: str, cli_message: str):
        """Store both wordings of the refusal."""
        super().__init__(tool_message)
        self.cli_message = cli_message


# Error messages the AI sees when it passes a parameter that RDS_API does not
# use. They say what to do instead, so the next call is correct.
RDS_API_DB_ENDPOINT_ERROR = (
    'db_endpoint is not used with connection_method RDS_API: the Data API always '
    'runs on the cluster\'s writer. Retry with db_endpoint set to "" (empty).'
)
RDS_API_PORT_ERROR = 'port is not used with connection_method RDS_API. Omit it.'
RDS_API_PROXY_ERROR = (
    'rds_proxy is not used with connection_method RDS_API: the Data API never goes '
    'through an RDS Proxy. Omit it.'
)
RDS_API_NEEDS_AURORA_ERROR = (
    'RDS_API needs an Aurora PostgreSQL cluster with the Data API enabled: pass its '
    'cluster_identifier. For a standalone RDS instance or an RDS Multi-AZ DB cluster, '
    'use PG_WIRE_PROTOCOL or PG_WIRE_IAM_PROTOCOL.'
)


RDS_API_DB_ENDPOINT_CLI_ERROR = (
    'Remove --db_endpoint from the server configuration: it is not used with '
    "--connection_method RDS_API (the Data API always runs on the cluster's writer)."
)
RDS_API_PORT_CLI_ERROR = (
    'Remove --port from the server configuration: it is not used with --connection_method RDS_API.'
)
RDS_API_NEEDS_AURORA_CLI_ERROR = (
    '--connection_method RDS_API needs an Aurora PostgreSQL cluster with the Data API '
    'enabled. Set --db_cluster_arn to such a cluster, or set --connection_method to '
    'PG_WIRE_PROTOCOL or PG_WIRE_IAM_PROTOCOL.'
)


def no_pin_error(target_key: str) -> TargetArgumentError:
    """Build the error for a target that has no pinned secret.

    Names only the requested target, never the other configured pins.
    """
    return TargetArgumentError(
        f"No secret is configured for '{target_key}'. The server operator must add "
        f'--secret_arn {target_key}=<secret ARN> to the MCP server configuration and '
        'restart the server.',
        f"No secret is pinned for '{target_key}'. Add --secret_arn {target_key}=<secret "
        'ARN> to the server configuration.',
    )


def _port_mismatch_error(kind: str, name: str, port: int, actual: int) -> TargetArgumentError:
    """Build the error for a port that differs from the one AWS reports."""
    return TargetArgumentError(
        f"port {port} does not match {kind} '{name}', which listens on {actual}. "
        f'Omit port, or pass {actual}.',
        f"--port {port} does not match {kind} '{name}', which listens on {actual}. "
        f'Remove --port, or set it to {actual}.',
    )


def _startup_validation_uses_serving_loop(db_connection: AbstractDBConnection) -> bool:
    """Return whether startup validation must run on MCP's serving loop.

    Loop-affine connectors set ``requires_serving_loop`` on the class. The
    class is checked, rather than the instance, so a test double that
    auto-creates attributes stays on the synchronous startup path.
    """
    return getattr(type(db_connection), 'requires_serving_loop', False) is True


def _configure_windows_event_loop_policy() -> None:
    """Use a selector loop on Windows for psycopg's async connections."""
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


class DummyCtx(Context):
    """A dummy context class for error handling in MCP tools."""

    def __init__(self) -> None:
        """Initialize with no request context; nothing here needs one."""
        super().__init__()

    async def error(self, data: Any, *, logger_name: Optional[str] = None):
        """Raise a runtime error with the given message.

        Args:
            data: The error message to include in the runtime error
            logger_name: Accepted for signature compatibility with Context.error; unused
        """
        # Do nothing
        pass


def _extract_array_value(raw):
    """Unwrap an RDS Data API arrayValue dict (or plain list) into JSON-safe Python values."""
    if isinstance(raw, list):
        return [_extract_array_value(item) if isinstance(item, dict) else item for item in raw]
    if isinstance(raw, dict):
        if 'arrayValues' in raw:
            return [_extract_array_value(item) for item in raw['arrayValues']]
        for key in ('stringValues', 'longValues', 'doubleValues', 'booleanValues'):
            if key in raw:
                return list(raw[key])
    return []


def extract_cell(cell: dict):
    """Extracts the scalar or array value from a single cell."""
    if cell.get('isNull'):
        return None
    if 'blobValue' in cell:
        blob = cell['blobValue']
        if isinstance(blob, (bytes, bytearray, memoryview)):
            return '\\x' + bytes(blob).hex()
        return blob
    for key in (
        'stringValue',
        'longValue',
        'doubleValue',
        'booleanValue',
        'arrayValue',
    ):
        if key in cell:
            if key == 'arrayValue':
                return _extract_array_value(cell[key])
            return cell[key]
    return None


def parse_execute_response(response: dict) -> list[dict]:
    """Convert RDS Data API execute_statement response to list of rows."""
    columns = [col['name'] for col in response.get('columnMetadata', [])]
    records = []

    for row in response.get('records', []):
        row_data = {col: extract_cell(cell) for col, cell in zip(columns, row)}
        records.append(row_data)

    return records


class ConnectionValidationError(Exception):
    """Raised when a freshly established connection fails post-connect validation.

    Currently signals a least-privilege violation (the connected Postgres role
    is a superuser, a member of rds_superuser, or carries the BYPASSRLS
    attribute) under the 'enforce' policy, or an inability to verify the
    role's privileges (fail-closed).
    """


class _StartupRefusedError(ConnectionValidationError):
    """Mark a deliberate validation refusal before MCP begins serving."""


def _is_startup_refusal(error: BaseException) -> bool:
    """Recognize only startup refusals, including nested AnyIO exception groups."""
    if isinstance(error, _StartupRefusedError):
        return True
    if isinstance(error, BaseExceptionGroup):
        return all(_is_startup_refusal(child) for child in error.exceptions)
    return False


# Determine whether the connected role is over-privileged: a superuser, a
# member of the managed rds_superuser role, or a role carrying the BYPASSRLS
# attribute (which defeats row-level security without being a superuser).
# current_user can always read its own row in the pg_roles view, and the
# EXISTS clause evaluates to false (rather than erroring) on clusters where
# rds_superuser does not exist (e.g. self-hosted PostgreSQL), so the query is
# safe across managed and unmanaged deployments.
POSTGRES_PRIVILEGE_QUERY = (
    'SELECT rolsuper AS is_superuser, '
    'rolbypassrls AS is_bypassrls, '
    'EXISTS ('
    "SELECT 1 FROM pg_roles r WHERE r.rolname = 'rds_superuser' "
    "AND pg_has_role(current_user, r.oid, 'MEMBER')"
    ') AS is_rds_superuser '
    'FROM pg_roles WHERE rolname = current_user'
)


async def validate_connection(db_connection: AbstractDBConnection, policy: str) -> None:
    """Post-connect validation: connectivity plus a least-privilege guardrail.

    Runs once when a connection is established (at startup and via the
    connect_to_database tool). The privilege query doubles as a connectivity
    check. Behaviour by policy:

      - 'off':     connectivity only (a shared SELECT 1 health probe); no
                   privilege check.
      - 'warn':    run the privilege check. If the role is over-privileged or
                   its privileges can't be determined, log a warning but still
                   ALLOW the connection. However, if the check query cannot run
                   at all (database unreachable or authentication failed), that
                   error is raised, not suppressed: 'warn' only softens the
                   privilege check, it does not waive the need for a working
                   connection.
      - 'enforce': run the privilege check; raise ConnectionValidationError
                   on a violation, or if the check could not be performed
                   (fail-closed).

    Any unrecognized policy value is treated as 'enforce' (fail-closed) so a
    typo or a direct global assignment that bypasses argparse can never
    silently allow an over-privileged connection.

    The primary security boundary is a least-privilege database role; this
    guardrail simply refuses to operate as an over-privileged role (superuser,
    rds_superuser member, or BYPASSRLS) so the MCP is not silently running
    with privileges that would render row-level security and the blocklist
    moot.

    Args:
        db_connection: the freshly established data-plane connection.
        policy: one of 'enforce', 'warn', 'off'.

    Raises:
        ConnectionValidationError: under 'enforce', on a privilege violation
            or when privileges cannot be verified.
    """
    if policy == PRIVILEGE_CHECK_OFF:
        # Connectivity only — reuse the connection's own SELECT 1 health probe
        # instead of hand-rolling one. check_connection_health() returns False
        # (and logs the underlying error) on failure, so translate that into a
        # raised error to preserve fail-fast behavior at startup / connect.
        if not await db_connection.check_connection_health():
            raise ConnectionValidationError('Connectivity check failed: SELECT 1 did not succeed.')
        return

    try:
        response = await db_connection.execute_query(POSTGRES_PRIVILEGE_QUERY)
        rows = parse_execute_response(response)
    except Exception as e:
        # A thrown error here means the probe query did not execute at all —
        # a genuine connectivity/auth failure, not merely an "unverifiable
        # privilege". Connectivity is required under every policy: 'warn'
        # relaxes the privilege guardrail, not the requirement that the
        # connection works. Fail closed under enforce; propagate the
        # underlying error under warn (previously this was swallowed, which
        # let an unreachable/mis-authenticated connection start up as if
        # healthy).
        message = f'Could not verify connection role privileges: {type(e).__name__}: {e}'
        # Fail-closed for enforce AND any unrecognized policy; only an explicit
        # 'warn' propagates the raw error without wrapping.
        if policy != PRIVILEGE_CHECK_WARN:
            raise ConnectionValidationError(f'{message}. Rejecting connection (fail-closed).')
        logger.warning(f'{message}. Connectivity check failed; rejecting connection.')
        raise

    # Treat both an empty result set and a result missing the expected
    # columns as "unverifiable" — we control the query, so this should not
    # happen, but a guardrail must not silently pass a role it could not
    # actually inspect.
    if (
        not rows
        or 'is_superuser' not in rows[0]
        or 'is_rds_superuser' not in rows[0]
        or 'is_bypassrls' not in rows[0]
    ):
        message = 'Could not determine connection role privileges (unexpected result shape).'
        # Fail-closed for enforce AND any unrecognized policy; only 'warn' allows.
        if policy != PRIVILEGE_CHECK_WARN:
            raise ConnectionValidationError(f'{message} Rejecting connection (fail-closed).')
        logger.warning(f'{message} Allowing connection (privilege_check=warn).')
        return

    is_superuser = bool(rows[0].get('is_superuser'))
    is_rds_superuser = bool(rows[0].get('is_rds_superuser'))
    is_bypassrls = bool(rows[0].get('is_bypassrls'))
    over_privileged = is_superuser or is_rds_superuser or is_bypassrls

    # Record the probe result on the connection for diagnostics (observability
    # only; the enforcement decision below is independent of this attribute).
    db_connection.effective_is_over_privileged = over_privileged

    if over_privileged:
        flags = []
        if is_superuser:
            flags.append('a superuser')
        if is_rds_superuser:
            flags.append('a member of rds_superuser')
        if is_bypassrls:
            flags.append('a BYPASSRLS role')
        message = (
            f'The MCP server is connecting as an over-privileged Postgres role '
            f'({" and ".join(flags)}). Such privileges bypass row-level security; '
            f'a superuser or rds_superuser member can additionally read credential '
            f'catalogs and terminate other sessions. Connect using a dedicated '
            f'least-privilege role instead (see the Security Consideration section '
            f'of README.md). To run with this role anyway, set '
            f'--privilege_check=warn or off (not recommended).'
        )
        # Fail-closed for enforce AND any unrecognized policy; only 'warn' allows.
        if policy != PRIVILEGE_CHECK_WARN:
            raise ConnectionValidationError(message)
        logger.warning(f'{message} Allowing connection (privilege_check=warn).')
        return

    logger.debug(
        'Connection role privilege check passed (not superuser / rds_superuser / BYPASSRLS).'
    )


def attach_privilege_advisory(llm_response: str, db_connection: AbstractDBConnection) -> str:
    """Attach an over-privileged advisory to a successful connect response.

    Under 'warn' an over-privileged connection (superuser, rds_superuser
    member, or BYPASSRLS) is allowed and validate_connection logs a warning.
    That server-side log is frequently invisible to the MCP host (the server's
    stderr is often not captured), so also surface the posture in the tool
    response itself as a structured, parseable advisory the caller can see.

    Additive and non-destructive: existing response fields are preserved; an
    'advisories' list is added (or appended to). No-op when the role is not
    over-privileged or the posture was not determined (``effective_is_over_privileged``
    is False/None), and under 'enforce' this path is never reached for an
    over-privileged role (it is rejected and reported as a 'Failed' response).

    Args:
        llm_response: the JSON string returned by internal_create_connection.
        db_connection: the connection whose privilege posture was just probed.

    Returns:
        The response JSON string, with an advisory appended when applicable.
    """
    if db_connection.effective_is_over_privileged is not True:
        return llm_response
    advisory = {
        'code': 'over_privileged_role',
        'severity': 'warning',
        'message': (
            'Connected as an over-privileged Postgres role (superuser, a member '
            'of rds_superuser, or a BYPASSRLS role). Such a role bypasses '
            'row-level security and can read credential catalogs; prefer a '
            'dedicated least-privilege role (see the Security Consideration '
            'section of README.md). Allowed because privilege_check=warn.'
        ),
    }
    try:
        payload = json.loads(llm_response)
    except (TypeError, ValueError):
        # Response was not JSON (unexpected for the normal path); leave it
        # untouched rather than dropping the original content.
        return llm_response
    if not isinstance(payload, dict):
        return llm_response
    payload.setdefault('advisories', []).append(advisory)
    return json.dumps(payload, indent=2, default=str)


@asynccontextmanager
async def server_lifespan(server: MCPServer) -> AsyncIterator[Dict[str, Any]]:
    """Validate startup PG-wire state and close cached connections on MCP's loop."""
    global startup_pg_wire_connection

    try:
        if startup_pg_wire_connection is not None:
            # A PsycopgPoolConnection lazily initializes its AsyncConnectionPool
            # and aiorwlock on first use. Doing this here keeps the startup
            # validation and every subsequent tool call on MCP's serving loop,
            # instead of binding them to the temporary loop from asyncio.run().
            try:
                await validate_connection(startup_pg_wire_connection, privilege_check_policy)
                logger.success('Successfully validated database connection to Postgres')
            except ConnectionValidationError as e:
                logger.error(f'Refusing to start: {e}')
                raise _StartupRefusedError(str(e)) from e
            except Exception as e:
                logger.error(
                    f'Failed to validate database connection to Postgres: {e}. Exit the MCP server'
                )
                raise

        yield {}
    finally:
        # Pools and their locks are loop-bound after validation/tool use, so
        # close them before MCP tears down this same serving loop.
        await db_connection_map.close_all_async()
        startup_pg_wire_connection = None


mcp = MCPServer(
    'pg-mcp MCP server. This is the starting point for all solutions created',
    dependencies=[
        'loguru',
    ],
    lifespan=server_lifespan,
)


DB_ENDPOINT_DESCRIPTION = (
    'database endpoint. Leave empty for RDS_API. Required for PG_WIRE_PROTOCOL and '
    'PG_WIRE_IAM_PROTOCOL: use the db_endpoint returned by connect_to_database.'
)


def _lookup_db_endpoint(connection_method: ConnectionMethod, db_endpoint: str) -> str:
    """Return the endpoint part of the cache key for a tool lookup.

    RDS_API connections have no endpoint, so a non-empty value is refused
    rather than ignored.
    """
    if connection_method == ConnectionMethod.RDS_API:
        if db_endpoint:
            raise ValueError(RDS_API_DB_ENDPOINT_ERROR)
        return ''
    return db_endpoint


def _no_connection_error(
    connection_method: ConnectionMethod, cluster_identifier: str, db_endpoint: str, database: str
) -> str:
    """Explain a lookup miss and say exactly which values to retry with.

    When connections for the same method and cluster are saved, they are
    listed (as get_database_connection_info would show them), so a caller
    that connected without a db_endpoint learns the endpoint it was given.
    """
    method = ConnectionMethod(connection_method)
    err = (
        f"No database connection available for connection_method '{method.value}', "
        f"cluster_identifier '{cluster_identifier}', db_endpoint '{db_endpoint}', "
        f"database '{database}'."
    )
    saved = [
        (key[2], key[3])
        for key in db_connection_map.list_keys()
        if key[0] == method and key[1] == (cluster_identifier or '').strip().lower()
    ]
    if saved and method != ConnectionMethod.RDS_API:
        listed = ', '.join(f"db_endpoint '{e}' (database '{d}')" for e, d in saved)
        return (
            f'{err} Saved {method.value} connections for this cluster: {listed}. '
            'Retry with one of these db_endpoint values.'
        )
    if method == ConnectionMethod.RDS_API:
        return (
            f'{err} Call connect_to_database first, then retry with the same '
            'connection_method, cluster_identifier and database (leave db_endpoint empty '
            'for RDS_API).'
        )
    return (
        f'{err} Call connect_to_database first. For PG_WIRE_PROTOCOL and '
        'PG_WIRE_IAM_PROTOCOL, pass the db_endpoint that connect_to_database returned.'
    )


@mcp.tool(name='run_query', description='Run a SQL query against PostgreSQL')
async def run_query(
    sql: Annotated[str, Field(description='The SQL query to run')],
    ctx: Context,
    connection_method: Annotated[ConnectionMethod, Field(description='connection method')],
    cluster_identifier: Annotated[str, Field(description='Cluster identifier')],
    database: Annotated[str, Field(description='database name')],
    db_endpoint: Annotated[str, Field(description=DB_ENDPOINT_DESCRIPTION)] = '',
    query_parameters: Annotated[
        Optional[List[Dict[str, Any]]], Field(description='Parameters for the SQL query')
    ] = None,
) -> list[dict]:  # type: ignore
    """Run a SQL query against PostgreSQL.

    Args:
        sql: The sql statement to run
        ctx: MCP context for logging and state management
        connection_method: connection method
        cluster_identifier: Cluster identifier
        database: database name
        db_endpoint: database endpoint; empty for RDS_API
        query_parameters: Parameters for the SQL query

    Returns:
        List of dictionary that contains query response rows
    """
    global client_error_code_key
    global db_connection_map

    # Metadata at INFO; the full SQL text may contain credential/token/PII
    # literals, so it is emitted only at DEBUG (opt-in), never at INFO. This
    # keeps the no-echo property the SQL guard maintains true end to end.
    logger.info(
        f'Entered run_query with '
        f'method:{connection_method}, cluster_identifier:{cluster_identifier}, '
        f'db_endpoint:{db_endpoint}, database:{database}'
    )
    logger.debug(f'run_query SQL: {sql}')

    try:
        lookup_endpoint = _lookup_db_endpoint(connection_method, db_endpoint)
    except ValueError as e:
        await ctx.error(str(e))
        return [{'error': str(e)}]

    db_connection = db_connection_map.get(
        method=connection_method,
        cluster_identifier=cluster_identifier,
        db_endpoint=lookup_endpoint,
        database=database,
    )
    if not db_connection:
        err = _no_connection_error(connection_method, cluster_identifier, db_endpoint, database)
        logger.error(err)
        await ctx.error(err)
        return [{'error': err}]

    # Parser-based policy guard (pglast). Rejects dangerous constructs in both
    # modes and, in read-only mode, any non-read (write-set) statement. Fails
    # closed on parse errors, oversized input, and multi-statement submissions.
    try:
        assert_executable(sql, allow_write_query=not db_connection.readonly_query)
    except SqlPolicyError as e:
        # Only the sanitized reason at INFO. The guard keeps string literals out
        # of its message (see sql_guard and
        # test_rejection_message_does_not_echo_sensitive_literal); the full
        # statement was already logged at DEBUG on entry, so it is not repeated
        # here and never reaches INFO.
        logger.info(f'query rejected by SQL policy guard: {e}')
        await ctx.error(str(e))
        return [{'error': str(e)}]

    try:
        logger.debug(
            (
                f'run_query: method:{connection_method}, '
                f'cluster_identifier:{cluster_identifier} database:{database} '
                f'db_endpoint:{db_endpoint} '
                f'readonly:{db_connection.readonly_query} query_parameters:{query_parameters}'
            )
        )

        response = await db_connection.execute_query(sql, query_parameters)

        logger.success('run_query executed query successfully')
        return parse_execute_response(response)
    except ClientError as e:
        logger.exception(f'run_query ClientError: {e.response["Error"]["Code"]}')
        await ctx.error(
            str({'code': e.response['Error']['Code'], 'message': e.response['Error']['Message']})
        )
        return [{'error': client_error_code_key}]
    except Exception as e:
        logger.exception(f'run_query failed: {type(e).__name__}')
        error_details = f'{type(e).__name__}: {str(e)}'
        await ctx.error(str({'message': error_details}))
        return [{'error': error_details}]


@mcp.tool(name='get_table_schema', description='Fetch table columns and comments from Postgres')
async def get_table_schema(
    connection_method: Annotated[ConnectionMethod, Field(description='connection method')],
    cluster_identifier: Annotated[str, Field(description='Cluster identifier')],
    database: Annotated[str, Field(description='database name')],
    table_name: Annotated[str, Field(description='name of the table')],
    ctx: Context,
    db_endpoint: Annotated[str, Field(description=DB_ENDPOINT_DESCRIPTION)] = '',
) -> list[dict]:
    """Get a table's schema information given the table name.

    Args:
        connection_method: connection method
        cluster_identifier: Cluster identifier
        database: database name
        table_name: name of the table
        ctx: MCP context for logging and state management
        db_endpoint: database endpoint; empty for RDS_API

    Returns:
        List of dictionary that contains query response rows
    """
    logger.info(
        (
            f'Entered get_table_schema: table_name:{table_name} connection_method:{connection_method}, '
            f'cluster_identifier:{cluster_identifier}, db_endpoint:{db_endpoint}, database:{database}'
        )
    )

    if not validate_table_name(table_name):
        raise MCPError(code=INVALID_PARAMS, message=(f"Invalid table name: '{table_name}'. "))

    sql = """
        SELECT
            a.attname AS column_name,
            pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
            col_description(a.attrelid, a.attnum) AS column_comment
        FROM
            pg_attribute a
        WHERE
            a.attrelid = to_regclass(:table_name)
            AND a.attnum > 0
            AND NOT a.attisdropped
        ORDER BY a.attnum
    """

    params = [{'name': 'table_name', 'value': {'stringValue': table_name}}]

    return await run_query(
        sql=sql,
        ctx=ctx,
        connection_method=connection_method,
        cluster_identifier=cluster_identifier,
        db_endpoint=db_endpoint,
        database=database,
        query_parameters=params,
    )


@mcp.tool(
    name='connect_to_database',
    description='Connect to a specific database and save the connection internally',
)
async def connect_to_database(
    region: Annotated[str, Field(description='region')],
    database_type: Annotated[DatabaseType, Field(description='database type')],
    connection_method: Annotated[ConnectionMethod, Field(description='connection method')],
    cluster_identifier: Annotated[
        str,
        Field(
            description=(
                'cluster identifier (Aurora or RDS Multi-AZ DB cluster). Leave empty for '
                'a standalone RDS instance.'
            )
        ),
    ],
    database: Annotated[str, Field(description='database name')],
    db_endpoint: Annotated[
        str,
        Field(
            description=(
                'database endpoint. Leave empty for RDS_API. For a cluster, optional: '
                'empty means the writer endpoint. Required for a standalone RDS instance.'
            )
        ),
    ] = '',
    port: Annotated[
        Optional[int],
        Field(
            description=(
                'Postgres port. Omit to use the port AWS reports for the endpoint. Must '
                'be omitted for RDS_API.'
            )
        ),
    ] = None,
    rds_proxy: Annotated[
        Optional[str],
        Field(
            description=(
                "Optional RDS Proxy mode for this connection: 'auto' to connect through "
                "an RDS Proxy fronting the target when a usable one exists, 'off' to "
                'connect directly. Omit to use the server default set by --rds_proxy. '
                'Must be omitted for RDS_API.'
            )
        ),
    ] = None,
) -> str:
    """Connect to a specific database save the connection internally.

    Args:
        region: region of the database. Required parametere.
        database_type: Either APG for Aurora Postgres or RPG for RDS Postgres cluster. Required parameter
        connection_method: Either RDS_API, PG_WIRE_PROTOCOL, or PG_WIRE_IAM_PROTOCOL. Required parameter
        cluster_identifier: Aurora or RDS Multi-AZ DB cluster identifier; empty for a
            standalone RDS instance
        database: database name. Required parameter
        db_endpoint: database endpoint. Empty for RDS_API. Optional for a cluster
            (empty means the writer). Required for a standalone RDS instance.
        port: database port. Omit to use the port AWS reports; must be omitted for RDS_API.
        rds_proxy: Optional. 'auto' to connect through an RDS Proxy fronting the
            target when a usable one exists, 'off' to connect directly. Omit to
            use the server default. Must be omitted for RDS_API. Applies to
            standalone RDS instances and to Aurora clusters addressed by their
            writer or reader endpoint; a custom or member-instance endpoint
            always connects directly, since a proxy chooses its own backend.

        The secret, and so the database user, is the one the operator pinned
        to the target with --secret_arn; the caller never chooses it. A target
        without a pin is refused (except an Aurora express cluster this server
        process created with create_cluster, which connects over
        PG_WIRE_IAM_PROTOCOL as its master user). A target with the same name
        as a saved connection in another region is refused.

        Supported scenarios:
        1. Aurora cluster with RDS_API (Data API): cluster_identifier set;
            db_endpoint, port and rds_proxy omitted. Needs the Data API enabled.
        2. Aurora or RDS Multi-AZ DB cluster with PG_WIRE_PROTOCOL or
            PG_WIRE_IAM_PROTOCOL: cluster_identifier set; db_endpoint optional.
        3. Standalone RDS instance with PG_WIRE_PROTOCOL or PG_WIRE_IAM_PROTOCOL:
            cluster_identifier empty; db_endpoint set to the instance endpoint.
    """
    try:
        # Decide whether internal_create_connection returned an existing
        # (already-validated) connection or created a fresh one, so we can skip
        # re-running pool init / the privilege probe on a cache hit. Re-probing
        # is redundant (an extra round-trip / billable Data API call) and, worse,
        # a transient probe failure (throttling, Serverless resume, pool timeout)
        # would evict a healthy, in-use shared connection.
        #
        # Detect the cache hit by OBJECT IDENTITY against a pre-call snapshot,
        # not by rebuilding the map key. internal_create_connection stores under
        # the AWS-resolved endpoint/port, which can differ from the caller args
        # (e.g. an empty db_endpoint the resolver fills in, or a non-5432 port),
        # so a key-based lookup here can wrongly report "not cached". If the
        # returned connection already existed it is in this snapshot; if it was
        # just created it is not. internal_create_connection is synchronous, so
        # nothing interleaves between the snapshot and the identity check.
        #
        # Skipping re-validation for a cached connection is safe because every
        # path that caches one validates it first: this tool validates a new
        # connection before caching it (below), the startup path validates
        # before MCP serves any request, and the express create_cluster path
        # validates before caching. The serverless create_cluster path caches
        # nothing.
        #
        # A new connection is built WITHOUT caching it, opened, and checked by
        # the guardrail; only then is it cached. Caching first would let a
        # concurrent tool call (the MCP SDK runs each request as its own task)
        # use a connection the guardrail is about to reject -- for example an
        # rds_superuser connection under --privilege_check=enforce.
        db_connection, llm_response = internal_create_connection(
            region=region,
            database_type=database_type,
            connection_method=connection_method,
            cluster_identifier=cluster_identifier,
            db_endpoint=db_endpoint,
            port=port,
            database=database,
            rds_proxy=rds_proxy,
            store=False,
        )

        # Detect a cache hit by object identity: a returned connection that is
        # already in the map was validated when it was cached, and
        # internal_create_connection has checked it against this call's region,
        # port and rds_proxy.
        if any(existing is db_connection for existing in db_connection_map.list_connections()):
            # A previously-validated over-privileged connection keeps its
            # diagnostic flag, so re-surface the advisory on reconnect too.
            return attach_privilege_advisory(str(llm_response), db_connection)

        # New connection: eagerly initialize the pool (so it's ready for
        # queries and created_time is set at connect time) and run the
        # least-privilege guardrail. On ANY failure close it, so an opened
        # AsyncConnectionPool is not orphaned; it was never cached.
        try:
            if isinstance(db_connection, PsycopgPoolConnection):
                await db_connection.initialize_pool()
            await validate_connection(db_connection, privilege_check_policy)
        except Exception:
            try:
                await db_connection.close()
            except Exception as close_err:
                logger.warning(
                    f'Error closing rejected/failed connection during cleanup: {close_err}'
                )
            raise

        cached = db_connection_map.get_or_set(
            connection_method,
            db_connection.target_cluster_identifier,
            db_connection.target_endpoint,
            db_connection.target_database,
            db_connection,
        )
        if cached is not db_connection:
            # A concurrent call cached the same target first; keep that one,
            # and close this call's connection whatever the outcome.
            try:
                await db_connection.close()
            except Exception as close_err:
                logger.warning(f'Error closing unused connection after a race: {close_err}')
            # The winner was built for the other call's parameters, so check
            # this call's region, port and rds_proxy against it.
            _check_cached_connection(
                cached,
                region,
                port,
                rds_proxy,
                db_connection.target_rds_proxy_mode or configured_rds_proxy_mode,
            )
            return attach_privilege_advisory(
                _connection_response(connection_method, cached), cached
            )

        return attach_privilege_advisory(str(llm_response), db_connection)

    except Exception as e:
        logger.exception(f'connect_to_database failed with error: {str(e)}')
        llm_response = {'status': 'Failed', 'error': str(e)}
        return json.dumps(llm_response, indent=2)


@mcp.tool(name='is_database_connected', description='Check if a connection has been established')
def is_database_connected(
    cluster_identifier: Annotated[str, Field(description='cluster identifier')],
    db_endpoint: Annotated[
        str,
        Field(
            description=(
                'database endpoint. Leave empty to check for an RDS_API connection; '
                'set it to check for a PG_WIRE_PROTOCOL or PG_WIRE_IAM_PROTOCOL connection.'
            )
        ),
    ] = '',
    database: Annotated[str, Field(description='database name')] = 'postgres',
) -> bool:
    """Check if a connection has been established.

    Args:
        cluster_identifier: cluster identifier
        db_endpoint: database endpoint. Empty checks for an RDS_API connection
            (which has no endpoint); non-empty checks the PG wire methods.
        database: database name

    Returns:
        result in boolean
    """
    global db_connection_map
    if not db_endpoint:
        return (
            db_connection_map.get(ConnectionMethod.RDS_API, cluster_identifier, '', database)
            is not None
        )

    if db_connection_map.get(
        ConnectionMethod.PG_WIRE_PROTOCOL, cluster_identifier, db_endpoint, database
    ):
        return True

    if db_connection_map.get(
        ConnectionMethod.PG_WIRE_IAM_PROTOCOL, cluster_identifier, db_endpoint, database
    ):
        return True

    return False


@mcp.tool(
    name='get_database_connection_info',
    description='Get all cached database connection information',
)
def get_database_connection_info() -> str:
    """Get all cached database connection information.

    Return:
        A list of cached connection information.
    """
    global db_connection_map
    return db_connection_map.get_keys_json()


@mcp.tool(name='create_cluster', description='Create an Aurora Postgres cluster')
def create_cluster(
    region: Annotated[str, Field(description='region')],
    cluster_identifier: Annotated[str, Field(description='cluster identifier')],
    database: Annotated[str, Field(description='default database name')] = 'postgres',
    engine_version: Annotated[str, Field(description='engine version')] = '17.5',
    with_express_configuration: Annotated[
        bool, Field(description='with express configuration')
    ] = False,
    enable_iam_auth: Annotated[
        bool,
        Field(
            description=(
                'Enable IAM database authentication on the created cluster. Only '
                'permits IAM token auth in addition to password auth (does not '
                'disable passwords). Capability toggle only: a DB role still needs '
                'GRANT rds_iam and an rds-db:connect IAM policy to connect via IAM. '
                'Ignored for express clusters (they enable IAM auth automatically).'
            )
        ),
    ] = False,
) -> str:
    """Create an RDS/Aurora cluster.

    Args:
        region: region
        cluster_identifier: cluster identifier
        database: database name, ignored when with_express_configuration is set to true
        engine_version: engine version, ignored when with_express_configuration is set to true
        with_express_configuration: create the cluster with express configuration
        enable_iam_auth: enable IAM database authentication on the cluster (serverless
            path only; express enables IAM auth via its express configuration). Only
            permits IAM auth in addition to passwords; still requires GRANT rds_iam and
            an rds-db:connect IAM policy to be usable.

    Serverless path: runs as a background job and saves no connection. The job
    result (get_job_status) names the writer endpoint and the cluster's master
    secret ARN, and says how the operator pins a secret for the cluster
    (--secret_arn <cluster>=<arn>, then a server restart) before
    connect_to_database can be used.

    Express path: runs synchronously. Express clusters only accept IAM logins
    and start with only the master user, so the master's IAM connection is
    checked by the --privilege_check guardrail and saved only if it passes
    (warn/off: saved, with a warning that it is the master; enforce: not saved).
    The login is retried for a short while as the new IAM access takes effect.
    Until the server restarts, connect_to_database may also connect to the
    cluster as its master without a pin; after a restart it needs a pin.

    Returns:
        result
    """
    logger.info(
        f'Entered create_cluster with region:{region}, '
        f'cluster_identifier:{cluster_identifier} '
        f'database:{database} '
        f'engine_version:{engine_version} '
        f'with_express_configuration:{with_express_configuration}'
    )

    if with_express_configuration:
        # Express is inherently IAM-based (it hardcodes PG_WIRE_IAM_PROTOCOL and
        # enables IAM auth via its express configuration), so enable_iam_auth is
        # not honored here. Surface the contradiction rather than silently doing
        # the opposite of what enable_iam_auth=False requested.
        if not enable_iam_auth:
            logger.warning(
                'create_cluster: enable_iam_auth=False is ignored with '
                'with_express_configuration=True; express clusters are always '
                'IAM-enabled (PG_WIRE_IAM_PROTOCOL). Proceeding with IAM auth enabled.'
            )

        try:
            internal_create_express_cluster(cluster_identifier, region)
        except ClusterCreatedError as e:
            # AWS accepted the create, so the cluster exists even though the
            # helper did not finish.
            logger.warning(f'create_cluster: express cluster created but not ready: {e}')
            return _express_not_saved(
                e.cluster_identifier.lower(),
                e.cause,
                f"Cluster '{e.cluster_identifier.lower()}' was created and is running or "
                'still starting, but waiting for it to become available failed. Check its '
                'status in the RDS console, and delete it if it is not needed.',
            )

        # From here on the cluster exists and is billing. Any failure must
        # still say so, rather than surface as a bare tool error.
        created_id = cluster_identifier.lower()
        try:
            properties = internal_get_cluster_properties(
                cluster_identifier=cluster_identifier, region=region
            )
            created_id = str(properties.get('DBClusterIdentifier') or created_id).lower()
            # Created by this process, so its master may be used without a pin.
            # Recorded with the resource ID so a later cluster reusing the name
            # does not inherit it.
            express_clusters_created[(region.strip().lower(), created_id)] = str(
                properties.get('DbClusterResourceId') or ''
            )
            setup_aurora_iam_policy_for_current_user(
                db_user=properties['MasterUsername'],
                cluster_resource_id=properties['DbClusterResourceId'],
                cluster_region=region,
            )
        except Exception as e:
            logger.exception(f'create_cluster: express cluster created but setup failed: {e}')
            return _express_not_saved(
                created_id,
                e,
                f"Cluster '{created_id}' was created and is running, but setting up "
                'IAM database access failed. Grant the server identity the IAM '
                'permissions create_cluster needs (see README), or delete the '
                'cluster if it is not needed.',
            )
        result: Dict[str, Any] = {
            'status': 'Completed',
            'cluster_identifier': str(
                properties.get('DBClusterIdentifier') or cluster_identifier
            ).lower(),
            'db_endpoint': properties['Endpoint'],
            'message': 'Express cluster creation completed successfully',
        }
        result.update(
            _save_express_connection(
                region=region,
                cluster_identifier=result['cluster_identifier'],
                db_endpoint=properties['Endpoint'],
                database=database,
            )
        )

        return json.dumps(result, indent=2, default=str)

    job_id = (
        f'create-cluster-{cluster_identifier}-{datetime.now().isoformat(timespec="milliseconds")}'
    )

    try:
        async_job_status_lock.acquire()
        async_job_status[job_id] = {'state': 'pending', 'result': None}
    finally:
        async_job_status_lock.release()

    t = threading.Thread(
        target=create_cluster_worker,
        args=(
            job_id,
            region,
            cluster_identifier,
            engine_version,
            database,
            enable_iam_auth,
        ),
        daemon=False,
    )
    t.start()

    logger.info(
        f'start_create_cluster_job return with job_id:{job_id}'
        f'region:{region} cluster_identifier:{cluster_identifier} database:{database} '
        f'engine_version:{engine_version}'
    )

    result = {
        'status': 'Pending',
        'message': 'cluster creation started',
        'job_id': job_id,
        'cluster_identifier': cluster_identifier,
        'check_status_tool': 'get_job_status',
        'next_action': f"Use get_job_status(job_id='{job_id}') to get results",
    }

    return json.dumps(result, indent=2)


def _express_not_saved(created_id: str, error: BaseException, next_steps: str) -> str:
    """Build the create_cluster result for an express cluster that exists but was not set up."""
    return json.dumps(
        {
            'status': 'Completed',
            'cluster_identifier': created_id,
            'message': 'Express cluster creation completed, but setup failed',
            'connection': 'not_saved',
            'reason': f'{type(error).__name__}: {error}',
            'next_steps': next_steps,
        },
        indent=2,
        default=str,
    )


@mcp.tool(name='get_job_status', description='get background job status')
def get_job_status(job_id: str) -> dict:
    """Get background job status.

    Args:
        job_id: job id
    Returns:
        job status
    """
    global async_job_status
    global async_job_status_lock

    try:
        async_job_status_lock.acquire()
        return async_job_status.get(job_id, {'state': 'not_found'})
    finally:
        async_job_status_lock.release()


def create_cluster_worker(
    job_id: str,
    region: str,
    cluster_identifier: str,
    engine_version: str,
    database: str,
    enable_iam_auth: bool = False,
):
    """Background worker for serverless cluster creation.

    Saves no connection: the server only connects with a secret the operator
    pinned to the cluster. The job result says how to do that.

    Args:
        job_id: Unique job identifier
        region: AWS region
        cluster_identifier: Cluster identifier
        engine_version: Engine version
        database: Database name
        enable_iam_auth: Enable IAM database authentication on the created cluster.
    """
    global async_job_status
    global async_job_status_lock

    created_id = ''
    try:
        cluster_result = internal_create_serverless_cluster(
            region=region,
            cluster_identifier=cluster_identifier,
            engine_version=engine_version,
            database_name=database,
            enable_iam_auth=enable_iam_auth,
        )
        # The cluster exists from here on; a later failure must say so.
        created_id = str(cluster_result.get('DBClusterIdentifier') or cluster_identifier).lower()

        setup_aurora_iam_policy_for_current_user(
            db_user=cluster_result['MasterUsername'],
            cluster_resource_id=cluster_result['DbClusterResourceId'],
            cluster_region=region,
        )
        resolved_cluster_id = str(
            cluster_result.get('DBClusterIdentifier') or cluster_identifier
        ).lower()
        master_secret_arn = (cluster_result.get('MasterUserSecret') or {}).get('SecretArn')
        job_result = {
            'cluster_identifier': resolved_cluster_id,
            'db_endpoint': cluster_result.get('Endpoint'),
            'database': database,
            'master_secret_arn': master_secret_arn,
            'connection': 'not_saved',
            'next_steps': (
                'No connection was saved. To query this cluster, the server operator '
                f'must add --secret_arn {resolved_cluster_id}=<secret ARN> to the MCP '
                'server configuration and restart the server; then call '
                'connect_to_database. Use the secret of a least-privilege database role '
                'created for this purpose (recommended), or master_secret_arn, which logs '
                'in as the master user, a member of rds_superuser.'
            ),
        }

        try:
            async_job_status_lock.acquire()
            async_job_status[job_id]['state'] = 'succeeded'
            async_job_status[job_id]['result'] = job_result
        finally:
            async_job_status_lock.release()
    except Exception as e:
        logger.exception(f'create_cluster_worker failed with {e}')
        message = str(e)
        cause: BaseException = e
        if isinstance(e, ClusterCreatedError):
            # AWS accepted the create; a later step inside the helper failed.
            created_id = e.cluster_identifier.lower()
            cause = e.cause
        if created_id:
            message = (
                f"Cluster '{created_id}' was created and is still running (delete it if it "
                f'is not needed), but a later step failed: {type(cause).__name__}: {cause}'
            )
        try:
            async_job_status_lock.acquire()
            async_job_status[job_id]['state'] = 'failed'
            async_job_status[job_id]['result'] = message
        finally:
            async_job_status_lock.release()


def _run_in_fresh_event_loop(coro_factory: Callable[[], Coroutine[Any, Any, None]]) -> None:
    """Run a coroutine to completion on a new event loop in its own thread.

    For sync code (such as the create_cluster tool, which the MCP SDK runs on
    a worker thread) that must run async connection code without touching
    MCP's serving loop. A dedicated thread works whether or not the calling
    thread already has a running loop.
    """
    errors: List[BaseException] = []

    def _target() -> None:
        try:
            asyncio.run(coro_factory())
        except BaseException as e:  # re-raised in the calling thread
            errors.append(e)

    worker = threading.Thread(target=_target, name='mcp-connection-probe')
    worker.start()
    worker.join()
    if errors:
        raise errors[0]


async def _probe_connection(db_connection: AbstractDBConnection) -> None:
    """Open a throwaway connection, run the privilege guardrail, and close it."""
    try:
        if isinstance(db_connection, PsycopgPoolConnection):
            await db_connection.initialize_pool()
        await validate_connection(db_connection, privilege_check_policy)
    finally:
        try:
            await db_connection.close()
        except Exception as close_err:
            logger.warning(f'Error closing probe connection: {close_err}')


def _save_express_connection(
    region: str, cluster_identifier: str, db_endpoint: str, database: str
) -> Dict[str, Any]:
    """Validate, then cache, the IAM connection to a freshly created express cluster.

    The target is resolved once. The guardrail runs over a throwaway copy of
    that connection on its own event loop, retried while new IAM access takes
    effect. Only if it passes is the resolved connection, never opened, cached;
    it opens its pool lazily on MCP's serving loop at first use, so nothing is
    bound to the probe's temporary loop.

    Returns:
        Fields to merge into the create_cluster result.
    """
    pinned = bool(configured_secret_arns.get(cluster_identifier.lower()))
    pin_hint = (
        'To connect as a non-master role instead, create the role with GRANT rds_iam, '
        'store a secret holding its username (and any password value), have the server '
        f'operator add --secret_arn {cluster_identifier}=<secret ARN> to the MCP server '
        'configuration, and restart the server.'
    )
    not_saved_steps = (
        'The cluster was created, but no connection was saved. ' + pin_hint
        if not pinned
        else 'The cluster was created, but no connection was saved.'
    )
    try:
        db_connection, _ = internal_create_connection(
            region=region,
            database_type=DatabaseType.APG,
            connection_method=ConnectionMethod.PG_WIRE_IAM_PROTOCOL,
            cluster_identifier=cluster_identifier,
            db_endpoint=db_endpoint,
            database=database,
            reuse=False,
            store=False,
        )
        if not isinstance(
            db_connection, PsycopgPoolConnection
        ):  # pragma: no cover - defensive; PG_WIRE_IAM_PROTOCOL always builds one
            raise TypeError('An express connection must be a PsycopgPoolConnection.')
        template = db_connection

        attempt = 1
        while True:
            probe = template.unopened_copy()
            try:
                _run_in_fresh_event_loop(partial(_probe_connection, probe))
                break
            except ConnectionValidationError:
                # A privilege rejection does not change on retry.
                raise
            except Exception as e:
                # Most often the login, while the new IAM policy takes effect.
                if attempt >= EXPRESS_PROBE_ATTEMPTS:
                    logger.warning(f'create_cluster: express login still failing: {e}')
                    return {
                        'connection': 'not_saved',
                        'reason': str(e),
                        'next_steps': (
                            'The cluster was created, but logging in to it failed, '
                            'possibly because its IAM access has not taken effect yet. '
                            'Try connect_to_database for this cluster again in a minute.'
                        ),
                    }
                logger.info(
                    f'create_cluster: express login attempt {attempt} failed ({e}); '
                    f'retrying in {EXPRESS_PROBE_RETRY_DELAY_SECONDS} seconds'
                )
                attempt += 1
                time.sleep(EXPRESS_PROBE_RETRY_DELAY_SECONDS)

        template.effective_is_over_privileged = probe.effective_is_over_privileged
        db_connection = db_connection_map.get_or_set(
            ConnectionMethod.PG_WIRE_IAM_PROTOCOL,
            template.target_cluster_identifier,
            template.target_endpoint,
            template.target_database,
            template,
        )
        response = _connection_response(ConnectionMethod.PG_WIRE_IAM_PROTOCOL, db_connection)
    except Exception as e:
        logger.warning(f'create_cluster: express connection not saved: {e}')
        return {'connection': 'not_saved', 'reason': str(e), 'next_steps': not_saved_steps}

    saved: Dict[str, Any] = {'connection': 'saved', 'connection_info': json.loads(response)}
    if not pinned:
        saved['warning'] = (
            "The saved connection logs in as the cluster's master user, a member of "
            'rds_superuser (superuser privileges). ' + pin_hint
        )
    return saved


def internal_create_connection(
    region: Annotated[str, Field(description='region')],
    database_type: Annotated[DatabaseType, Field(description='database type')],
    connection_method: Annotated[ConnectionMethod, Field(description='connection method')],
    cluster_identifier: Annotated[str, Field(description='cluster identifier')],
    db_endpoint: Annotated[str, Field(description='database endpoint')] = '',
    port: Annotated[Optional[int], Field(description='Postgres port')] = None,
    database: Annotated[str, Field(description='database name')] = 'postgres',
    rds_proxy: Annotated[
        Optional[str], Field(description="RDS Proxy mode override: 'off' or 'auto'")
    ] = None,
    reuse: bool = True,
    store: bool = True,
) -> Tuple:
    """Resolve a target, pick its pinned secret, and build (and cache) a connection.

    Secret selection is an allowlist (``configured_secret_arns``):

      - Cluster path (``cluster_identifier`` set): the pin keyed by the
        cluster's AWS ``DBClusterIdentifier``. Every endpoint of the cluster
        uses it.
      - Standalone instance path: the pin keyed by the instance's AWS
        ``Endpoint.Address``. An instance that belongs to a cluster is refused;
        it must be reached through its cluster.
      - No pin: refused, for every connection method. The one exception is an
        Aurora express cluster this process created (see
        ``express_clusters_created``) over PG_WIRE_IAM_PROTOCOL, which falls
        back to the cluster's master user.
      - A pin whose secret is in another region than the target is refused.

    Keys always come from AWS, never from caller strings. There is no default
    ARN and no fallback to a cluster's or instance's master secret.

    The connection map key has no region, because run_query and the other
    query tools take none. A saved connection records its region instead, and
    a target with the same key in a different region is refused.
    RDS_API takes no ``db_endpoint``, ``port`` or ``rds_proxy``: the Data API
    always runs on the cluster's writer and never through a proxy, so passing
    any of them is an error rather than silently ignored.

    Args:
        region: region
        database_type: database type (APG or RPG)
        connection_method: connection method (RDS_API, PG_WIRE_PROTOCOL, or PG_WIRE_IAM_PROTOCOL)
        cluster_identifier: cluster identifier
        db_endpoint: database endpoint. Must be empty for RDS_API. Optional on the
            cluster path (defaults to the writer). Required for a standalone instance.
        port: database port. Must be omitted for RDS_API. When given on the other
            methods it must match the port AWS reports for the endpoint.
        database: database name
        rds_proxy: Per-call RDS Proxy mode ('off' or 'auto'), overriding the
            startup --rds_proxy setting. None means use the startup setting.
            Must be omitted for RDS_API.
        reuse: return a connection already cached for this target, if any. The
            lookup happens once the target's AWS identity is known and before
            any secret is read, proxy looked up, or connection built.
        store: cache a newly built connection in ``db_connection_map``. Callers
            that must validate a connection before anything else can use it
            pass False, validate, and then cache it with ``get_or_set``.

    Returns:
        ``(connection, response_json)``.
    """
    global db_connection_map
    global readonly_query
    global configured_secret_arns

    logger.debug(
        f'Enter internal_create_connection\n'
        f'region:{region}\n'
        f'database_type:{database_type}\n'
        f'connection_method:{connection_method}\n'
        f'cluster_identifier:{cluster_identifier}\n'
        f'db_endpoint:{db_endpoint}\n'
        f'port:{port}\n'
        f'database:{database}\n'
        f'readonly_query:{readonly_query}'
    )

    if not region:
        raise ValueError("region can't be none or empty")
    # The caller's port, before it is replaced by the one AWS reports.
    requested_port = port

    if not connection_method:
        raise ValueError("connection_method can't be none or empty")

    if not database_type:
        raise ValueError("database_type can't be none or empty")

    if database_type == DatabaseType.APG and not cluster_identifier:
        raise TargetArgumentError(
            "cluster_identifier can't be none or empty for Aurora Postgres Database",
            '--db_type APG needs --db_cluster_arn.',
        )

    is_rds_api = connection_method == ConnectionMethod.RDS_API
    if is_rds_api:
        # Checked before any AWS call or cache lookup: these parameters have no
        # meaning for the Data API, and accepting them would suggest they do.
        if db_endpoint:
            raise TargetArgumentError(RDS_API_DB_ENDPOINT_ERROR, RDS_API_DB_ENDPOINT_CLI_ERROR)
        if port is not None:
            raise TargetArgumentError(RDS_API_PORT_ERROR, RDS_API_PORT_CLI_ERROR)
        if rds_proxy is not None:
            # Not reachable from startup, which never passes rds_proxy.
            raise ValueError(RDS_API_PROXY_ERROR)
        if not cluster_identifier:
            raise TargetArgumentError(RDS_API_NEEDS_AURORA_ERROR, RDS_API_NEEDS_AURORA_CLI_ERROR)
    elif not cluster_identifier and not db_endpoint:
        raise TargetArgumentError(
            'db_endpoint is required for a standalone RDS instance (no cluster_identifier). '
            'Pass the instance endpoint, or pass cluster_identifier for a cluster.',
            'Set --db_endpoint to the instance endpoint, or set --db_cluster_arn for a cluster.',
        )

    # Per-call override wins over the startup default. The startup flag sets the
    # default rather than a ceiling: a caller going through connect_to_database
    # already chooses the connection method, endpoint and database, and the proxy
    # itself is discovered from the RDS APIs rather than supplied, so this cannot
    # redirect the connection to a host the caller names.
    # Validated, not just compared, and before the cache lookup so a cache hit
    # cannot accept a value a fresh connection would refuse. --rds_proxy is
    # guarded by argparse choices=; this parameter has no such guard, so an
    # unrecognized value would fail the == RDS_PROXY_AUTO test below and
    # silently connect directly -- indistinguishable from "this target has no
    # proxy". A model filling in an enum will produce 'AUTO' or 'true' some of
    # the time. Normalize case, then reject what cannot be honored. (RDS_API
    # has already refused any rds_proxy value above.)
    if rds_proxy is not None:
        effective_rds_proxy_mode = rds_proxy.strip().lower()
        if effective_rds_proxy_mode not in (RDS_PROXY_OFF, RDS_PROXY_AUTO):
            raise ValueError(
                f"rds_proxy must be '{RDS_PROXY_OFF}' or '{RDS_PROXY_AUTO}', got '{rds_proxy}'"
            )
    else:
        effective_rds_proxy_mode = configured_rds_proxy_mode

    if reuse:
        # A fast path before any AWS call. RDS_API connections are keyed without
        # an endpoint. For the other methods this lookup uses the caller's
        # strings and can miss even when the target is cached (for example
        # db_endpoint='' on the cluster path, which resolves to the writer); the
        # lookup on the AWS identity below catches that case.
        existing_conn = db_connection_map.get(
            connection_method, cluster_identifier, '' if is_rds_api else db_endpoint, database
        )
        if existing_conn:
            _check_cached_connection(
                existing_conn, region, requested_port, rds_proxy, effective_rds_proxy_mode
            )
            return (existing_conn, _connection_response(connection_method, existing_conn))

    # The RDS Proxy endpoint fronting this target, when there is one.
    # Deliberately kept separate from db_endpoint, which stays the
    # AWS-resolved instance or cluster endpoint for the whole function, because
    # db_endpoint serves as the target's identity: it keys the per-target
    # Secrets Manager pin map, keys the connection map, and is echoed back to the caller.
    proxy_endpoint: Optional[str] = None
    # Set only on the standalone-RPG path; empty for cluster targets.
    db_instance_id: str = ''
    # Set only on the cluster path. eligible is False when the caller asked for a
    # custom or member-instance endpoint, which a proxy cannot reproduce.
    cluster_proxy_eligible: bool = False
    cluster_wants_read_only: bool = False

    cluster_arn: str = ''
    express = False
    master_username = ''
    cluster_resource_id = ''

    if cluster_identifier:
        # Aurora, or an RDS Multi-AZ DB cluster. database_type does not matter
        # here: the cluster's identity and pin come from AWS.
        cluster_properties = internal_get_cluster_properties(
            cluster_identifier=cluster_identifier, region=region
        )
        if not cluster_properties.get('DBClusterIdentifier'):
            # The pin key must come from AWS, never from the caller's string.
            raise ValueError(
                f"AWS reports no DBClusterIdentifier for cluster '{cluster_identifier}'."
            )
        resolved_cluster_id = str(cluster_properties['DBClusterIdentifier']).lower()
        cluster_arn = cluster_properties.get('DBClusterArn', '')
        express = is_express_cluster(cluster_properties)
        master_username = cluster_properties.get('MasterUsername', '') or ''
        cluster_resource_id = cluster_properties.get('DbClusterResourceId', '') or ''

        cluster_writer_endpoint = cluster_properties.get('Endpoint', '')
        cluster_reader_endpoint = cluster_properties.get('ReaderEndpoint', '') or ''
        try:
            cluster_port = int(cluster_properties.get('Port') or 0)
        except (TypeError, ValueError):
            cluster_port = DEFAULT_POSTGRES_PORT

        if is_rds_api:
            if cluster_properties.get('Engine') != 'aurora-postgresql':
                raise TargetArgumentError(
                    RDS_API_NEEDS_AURORA_ERROR, RDS_API_NEEDS_AURORA_CLI_ERROR
                )
            if cluster_properties.get('HttpEndpointEnabled') is not True:
                raise TargetArgumentError(
                    f"The Data API is not enabled on cluster '{resolved_cluster_id}', so "
                    'RDS_API cannot be used. Use PG_WIRE_PROTOCOL or PG_WIRE_IAM_PROTOCOL, '
                    'or ask the operator to enable the Data API on the cluster.',
                    f"The Data API is not enabled on cluster '{resolved_cluster_id}'. Enable "
                    'it on the cluster, or set --connection_method to PG_WIRE_PROTOCOL or '
                    'PG_WIRE_IAM_PROTOCOL.',
                )
            # The Data API has no endpoint; the connection is keyed without one.
            db_endpoint = ''
            port = None
        elif not db_endpoint:
            # No endpoint supplied: default to the cluster's writer endpoint/port
            # sourced directly from AWS. Caller never influences the host string.
            if port is not None and port != cluster_port:
                raise _port_mismatch_error('cluster', resolved_cluster_id, port, cluster_port)
            db_endpoint = cluster_writer_endpoint
            port = cluster_port
        else:
            # Endpoint supplied: validate (host, port) against the cluster's
            # advertised endpoints (writer, reader, custom, members). If the
            # caller-supplied pair does not match any legitimate endpoint,
            # refuse the connection — this prevents directing credentials or
            # IAM auth tokens at an attacker-controlled host. An omitted port
            # matches the endpoint's own port.
            #
            # On match, we overwrite the local db_endpoint/port with the
            # AWS-sourced strings so the connection string is never built
            # from caller input.
            valid_endpoints = internal_get_cluster_valid_endpoints(
                cluster_properties=cluster_properties, region=region
            )

            requested_host = db_endpoint.strip().lower()
            matched: Optional[Tuple[str, int]] = None
            for valid_host, valid_port in valid_endpoints:
                if valid_host.lower() == requested_host and (port is None or valid_port == port):
                    matched = (valid_host, valid_port)
                    break

            if matched is None:
                valid_repr = ', '.join(f'{h}:{p}' for h, p in valid_endpoints) or '<none>'
                shown = f'{db_endpoint}:{port}' if port is not None else db_endpoint
                err = (
                    f"db_endpoint '{shown}' does not match any endpoint of "
                    f"cluster '{resolved_cluster_id}'. Valid endpoints: {valid_repr}"
                )
                logger.error(err)
                raise TargetArgumentError(
                    err,
                    f"--db_endpoint '{shown}' is not an endpoint of cluster "
                    f"'{resolved_cluster_id}'. Set it to one of: {valid_repr}",
                )

            db_endpoint, port = matched

        # Which role did the caller ask for? Classified after both branches so it
        # covers the default case too (no endpoint supplied resolves to the
        # writer). Derived from the AWS-resolved host, never the caller's raw
        # string. Only the writer and reader cluster endpoints have proxy
        # equivalents: a custom endpoint or a specific member instance endpoint
        # names a backend the proxy cannot be asked for, since the proxy chooses
        # -- those stay direct.
        if not is_rds_api:
            if db_endpoint == cluster_writer_endpoint:
                cluster_proxy_eligible = True
            elif cluster_reader_endpoint and db_endpoint == cluster_reader_endpoint:
                cluster_proxy_eligible = True
                cluster_wants_read_only = True

        cluster_identifier = resolved_cluster_id
        target_key = resolved_cluster_id
    else:
        # Standalone RDS instance. internal_get_instance_properties matches the
        # caller's endpoint (case-insensitively) against the instances AWS
        # reports; from here on only the AWS-sourced host and port are used.
        instance_properties = internal_get_instance_properties(db_endpoint, region)
        instance_id = instance_properties.get('DBInstanceIdentifier', '')
        owning_cluster = instance_properties.get('DBClusterIdentifier') or ''
        if owning_cluster:
            # A cluster member's Postgres roles belong to the cluster, and so
            # does its pin. Connecting here by instance endpoint would bypass
            # the cluster's pin.
            raise TargetArgumentError(
                f"Instance '{instance_id}' belongs to cluster '{owning_cluster}'; connect "
                f"with cluster_identifier='{owning_cluster}' (and this db_endpoint to "
                'target this instance).',
                f"Instance '{instance_id}' belongs to cluster '{owning_cluster}'. Set "
                "--db_cluster_arn to that cluster's ARN (keep --db_endpoint to target this "
                'instance).',
            )
        instance_endpoint = instance_properties.get('Endpoint', {}) or {}
        resolved_host = instance_endpoint.get('Address', '')
        if not resolved_host:
            raise ValueError(f"AWS reports no endpoint address for instance '{instance_id}'.")
        try:
            resolved_port = int(instance_endpoint.get('Port') or 0)
        except (TypeError, ValueError):
            resolved_port = DEFAULT_POSTGRES_PORT
        if not resolved_port:
            resolved_port = DEFAULT_POSTGRES_PORT
        if port is not None and port != resolved_port:
            raise _port_mismatch_error('instance', instance_id, port, resolved_port)
        db_endpoint = resolved_host
        port = resolved_port

        # The proxy lookup itself happens after the secret is resolved, because
        # deciding whether a proxy will accept this connection requires knowing
        # which secret we will authenticate with.
        db_instance_id = instance_id
        # The AWS-resolved instance host. Never the RDS Proxy endpoint.
        target_key = resolved_host.lower()

    if reuse:
        # The target's AWS identity is known; reuse a connection saved under it
        # before reading a secret, looking up a proxy, or building anything.
        existing_conn = db_connection_map.get(
            connection_method, cluster_identifier, db_endpoint, database
        )
        if existing_conn:
            _check_cached_connection(
                existing_conn, region, requested_port, rds_proxy, effective_rds_proxy_mode
            )
            return (existing_conn, _connection_response(connection_method, existing_conn))

    # Pick the pinned secret. Refuse before any secret is read, any proxy is
    # looked up, or any connection is built.
    effective_secret_arn = configured_secret_arns.get(target_key, '')
    use_express_master = False
    if effective_secret_arn:
        pin_region = _secret_arn_region(effective_secret_arn)
        if pin_region and pin_region != region.strip().lower():
            # Pin keys carry no region, so the same name can exist in two
            # regions. A secret from another region was not meant for this one.
            message = (
                f"The secret pinned for '{target_key}' is in region {pin_region}, but the "
                f"target is in {region}. Pin a secret from the target's region."
            )
            raise TargetArgumentError(message, message)
    else:
        created_resource_id = express_clusters_created.get((region.strip().lower(), target_key))
        if (
            express
            and connection_method == ConnectionMethod.PG_WIRE_IAM_PROTOCOL
            and created_resource_id
            and created_resource_id == cluster_resource_id
        ):
            # Aurora express clusters only accept IAM logins, and a new one has
            # only its master user. Allow one this process created without a
            # pin; the privilege check still applies to the new connection.
            if not master_username:
                raise ValueError(
                    f"AWS reports no master username for express cluster '{target_key}'."
                )
            use_express_master = True
        else:
            raise no_pin_error(target_key)

    # RDS Proxy detection, opt-in via --rds_proxy. Default 'off' keeps upgrades a
    # no-op: routing a connection through a proxy can turn a working direct
    # connection into an auth or network failure (unregistered secret, IAMAuth
    # mismatch, an rds-db:connect policy scoped to the instance, or a security
    # group that reaches the instance but not the proxy), so the operator has to
    # ask for it.

    # RDS_API is excluded here rather than only in proxy_supports_connection: the
    # Data API speaks HTTPS to the cluster and can never use a proxy, so running
    # the lookup first would spend one describe_db_proxies plus N paginated
    # describe_db_proxy_targets on a result that is then discarded. The check in
    # proxy_supports_connection stays as the backstop.
    if (
        effective_rds_proxy_mode == RDS_PROXY_AUTO
        and connection_method != ConnectionMethod.RDS_API
    ):
        # One lookup per target shape. RDS registers an instance with the proxy;
        # Aurora registers the cluster, so the match key and the endpoint choice
        # both differ -- see find_proxy_for_cluster.
        candidate: Optional[Dict[str, Any]] = None
        target_desc = ''
        want_read_only = False
        if db_instance_id:
            candidate = find_proxy_for_instance(db_instance_id, region)
            target_desc = f"instance '{db_instance_id}'"
        elif cluster_identifier and cluster_proxy_eligible:
            want_read_only = cluster_wants_read_only
            candidate = find_proxy_for_cluster(cluster_identifier, region, want_read_only)
            role = 'read-only' if want_read_only else 'read/write'
            target_desc = f"cluster '{cluster_identifier}' ({role})"
        elif cluster_identifier:
            # A custom or member-instance endpoint. The proxy picks the backend,
            # so it cannot honor "this specific one"; stay direct and say so.
            logger.info(
                f"Not using an RDS Proxy for cluster '{cluster_identifier}': "
                f"'{db_endpoint}' is not the cluster's writer or reader endpoint, "
                f'and a proxy cannot be asked for a specific member. Connecting '
                f'directly.'
            )

        if candidate:
            supported, reason = proxy_supports_connection(
                candidate, connection_method, effective_secret_arn
            )
            if not supported:
                # Found a proxy we would be rejected by. Connecting directly is
                # what this deployment already does, so prefer that over a
                # guaranteed failure -- but say why, since the operator asked for
                # proxy routing and is not getting it.
                logger.warning(
                    f"Skipping RDS Proxy '{candidate.get('DBProxyName', '')}' for "
                    f'{target_desc}: {reason}. Connecting directly to '
                    f"'{db_endpoint}' instead."
                )
            else:
                selected, how = select_proxy_endpoint(candidate, region, want_read_only)
                if selected:
                    proxy_endpoint = selected
                    logger.info(
                        f'RDS Proxy fronts {target_desc} and accepts this connection '
                        f'({reason}); using the {how}, while '
                        f"'{db_endpoint}' remains the target's identity"
                    )
                else:
                    # The proxy is usable but has no endpoint for the role asked
                    # for. Using the default would silently serve reads from the
                    # writer, so go direct instead.
                    logger.warning(
                        f"Skipping RDS Proxy '{candidate.get('DBProxyName', '')}' for "
                        f'{target_desc}: {how}. Connecting directly to '
                        f"'{db_endpoint}' instead."
                    )
        elif db_instance_id or (cluster_identifier and cluster_proxy_eligible):
            logger.info(
                f'No usable RDS Proxy detected for {target_desc}; '
                f"connecting directly to '{db_endpoint}'"
            )

    # Where the socket actually goes: the selected RDS Proxy endpoint when one
    # fronts this target, otherwise the target itself. Only the PsycopgPoolConnection
    # host/port below read these; everything that identifies the target keeps
    # using db_endpoint and port.
    #
    # The port has to move with the host. RDS Proxy for PostgreSQL listens on the
    # engine default and the DBProxy object carries no port to read, so an
    # instance on a non-default port would otherwise be dialed on the wrong port
    # -- and that port also feeds generate_db_auth_token, which would sign the IAM
    # token for the wrong one.
    connect_host = proxy_endpoint or db_endpoint
    connect_port = PROXY_LISTEN_PORT if proxy_endpoint else port

    logger.debug(
        f'About to create internal DB connections with:'
        f'cluster_arn:{cluster_arn}\n'
        f'effective_secret_arn:{effective_secret_arn}\n'
        f'use_express_master:{use_express_master}\n'
        f'db_endpoint:{db_endpoint}\n'
        f'connect_host:{connect_host}\n'
        f'connect_port:{connect_port}\n'
        f'proxy_endpoint:{proxy_endpoint}\n'
        f'port:{port}\n'
        f'region:{region}\n'
        f'readonly:{readonly_query}'
    )

    # Both PG branches resolved a port above; only RDS_API leaves it unset.
    pg_connect_port: int = connect_port if connect_port is not None else DEFAULT_POSTGRES_PORT

    db_connection: AbstractDBConnection
    if connection_method == ConnectionMethod.PG_WIRE_IAM_PROTOCOL:
        # IAM auth uses a generated token as the password and only needs a
        # username: the pinned secret's, or the express cluster's master user.
        if use_express_master:
            iam_username = master_username
        else:
            iam_username, _ = get_credentials_from_secret(
                secret_arn=effective_secret_arn, region=region
            )

        db_connection = PsycopgPoolConnection(
            host=connect_host,
            port=pg_connect_port,
            database=database,
            readonly=readonly_query,
            secret_arn='',
            db_user=iam_username,
            region=region,
            is_iam_auth=True,
            ca_bundle_path=configured_ca_bundle,
            sslmode=configured_sslmode,
        )

    elif is_rds_api:
        db_connection = RDSDataAPIConnection(
            cluster_arn=cluster_arn,
            secret_arn=effective_secret_arn,
            database=database,
            region=region,
            readonly=readonly_query,
        )
    else:
        # must be connection_method == ConnectionMethod.PG_WIRE_PROTOCOL
        db_connection = PsycopgPoolConnection(
            host=connect_host,
            port=pg_connect_port,
            database=database,
            readonly=readonly_query,
            secret_arn=effective_secret_arn,
            db_user='',
            region=region,
            is_iam_auth=False,
            ca_bundle_path=configured_ca_bundle,
            sslmode=configured_sslmode,
        )

    # Record the resolved identity on the connection itself, so cache hits and
    # get_database_connection_info report it without re-resolving. The proxy
    # host lives only in proxy_endpoint and never reaches the map key.
    db_connection.proxy_endpoint = proxy_endpoint
    db_connection.target_cluster_identifier = cluster_identifier
    db_connection.target_endpoint = db_endpoint
    db_connection.target_port = port
    db_connection.target_database = database
    db_connection.target_rds_proxy_mode = None if is_rds_api else effective_rds_proxy_mode
    db_connection.target_region = region

    if store:
        # Never overwrite: if this key was cached since the lookup above,
        # return the cached connection and drop the new one, which has not
        # been opened.
        stored = db_connection_map.get_or_set(
            connection_method, cluster_identifier, db_endpoint, database, db_connection
        )
        if stored is not db_connection:
            _check_cached_connection(
                stored, region, requested_port, rds_proxy, effective_rds_proxy_mode
            )
        db_connection = stored

    return (db_connection, _connection_response(connection_method, db_connection))


def _secret_arn_region(secret_arn: str) -> str:
    """Return the region field of an ARN, lowercased, or '' if it has none."""
    parts = secret_arn.split(':')
    return parts[3].strip().lower() if len(parts) > 3 and parts[0] == 'arn' else ''


def _check_cached_connection(
    db_connection: AbstractDBConnection,
    region: str,
    port: Optional[int],
    rds_proxy: Optional[str],
    effective_rds_proxy_mode: str,
) -> None:
    """Refuse a saved connection that does not match what the caller asked for.

    The saved connection is returned as is, so a caller asking for something
    else must be told rather than silently given it. Checked: the region (the
    map key has none), an explicit port, and an explicit rds_proxy. For
    rds_proxy the check is whether a proxy is actually in use: 'off' is
    refused only by a proxied connection, and 'auto' only by a connection made
    without proxy detection, which might have missed a proxy.
    """
    saved_region = getattr(db_connection, 'target_region', '')
    if (
        isinstance(saved_region, str)
        and saved_region
        and saved_region.strip().lower() != region.strip().lower()
    ):
        name = getattr(db_connection, 'target_cluster_identifier', '') or getattr(
            db_connection, 'target_endpoint', ''
        )
        raise ValueError(
            f"A connection to '{name}' in region {saved_region} already exists. Targets "
            'with the same name in different regions cannot be used in one server '
            f'session; restart the server to switch to region {region}.'
        )
    target_port = getattr(db_connection, 'target_port', None)
    if port is not None and isinstance(target_port, int) and port != target_port:
        raise ValueError(
            f'port {port} does not match the target, which listens on {target_port}. '
            f'Omit port, or pass {target_port}.'
        )
    saved_mode = getattr(db_connection, 'target_rds_proxy_mode', None)
    if rds_proxy is None or not isinstance(saved_mode, str):
        return
    proxy = getattr(db_connection, 'proxy_endpoint', None)
    if effective_rds_proxy_mode == RDS_PROXY_OFF and isinstance(proxy, str) and proxy:
        raise ValueError(
            f"A connection to this target already exists through RDS Proxy '{proxy}'. "
            "Omit rds_proxy, or pass 'auto'."
        )
    if effective_rds_proxy_mode == RDS_PROXY_AUTO and saved_mode == RDS_PROXY_OFF:
        raise ValueError(
            'A connection to this target already exists without RDS Proxy detection '
            "(rds_proxy='off'). Omit rds_proxy, or pass 'off'."
        )


def _connection_response(
    connection_method: ConnectionMethod, db_connection: AbstractDBConnection
) -> str:
    """Build the connect response from the identity recorded on the connection."""
    response: Dict[str, Any] = {
        'connection_method': connection_method,
        'cluster_identifier': getattr(db_connection, 'target_cluster_identifier', ''),
        'database': getattr(db_connection, 'target_database', ''),
    }
    if connection_method == ConnectionMethod.RDS_API:
        response['note'] = (
            "The Data API runs on the cluster's writer. Leave db_endpoint empty in "
            'later calls for this connection.'
        )
    else:
        response['db_endpoint'] = getattr(db_connection, 'target_endpoint', '')
        response['port'] = getattr(db_connection, 'target_port', None)
    proxy = getattr(db_connection, 'proxy_endpoint', None)
    if isinstance(proxy, str) and proxy:
        # Added only when a proxy is actually in use. Reported so the routing
        # is visible, but it is NOT the handle for this connection: subsequent
        # calls keep using db_endpoint. Omitted rather than null so its
        # presence alone answers "is this proxied?".
        response['proxy_endpoint'] = proxy
    return json.dumps(response, indent=2, default=str)


def _parse_identifier_parts(table_name: str) -> Optional[list[str]]:
    """Parse a possibly-qualified PostgreSQL table name into its identifier parts.

    Uses a character-by-character parser rather than regex because quoted
    identifiers can contain nearly any character, making regex fragile.

    Returns a list of unescaped identifier strings, or None if invalid.
    """
    parts = []
    pos = 0
    length = len(table_name)

    while pos < length:
        if table_name[pos] == '"':
            # ── Quoted identifier ──
            pos += 1  # skip opening quote
            content = []

            while pos < length:
                ch = table_name[pos]

                if ch == '\0':
                    return None  # NUL not allowed

                if ch == '"':
                    # Check for escaped double quote ""
                    if pos + 1 < length and table_name[pos + 1] == '"':
                        content.append('"')
                        pos += 2
                    else:
                        # Closing quote
                        pos += 1
                        break
                else:
                    content.append(ch)
                    pos += 1
            else:
                # Reached end of string without closing quote
                return None

            identifier = ''.join(content)
            if not identifier:
                return None  # zero-length delimited identifier is invalid

            parts.append(identifier)

        else:
            # ── Unquoted identifier ──
            # First character: letter or underscore
            # (Unicode letters: \u0080-\uFFFF covers Latin-1 supplement through BMP)
            ch = table_name[pos]
            if not (ch.isalpha() or ch == '_'):
                return None  # must start with letter or underscore

            start = pos
            pos += 1

            # Subsequent characters: letter, digit, underscore, dollar sign
            while pos < length:
                ch = table_name[pos]
                if ch.isalpha() or ch.isdigit() or ch in ('_', '$'):
                    pos += 1
                else:
                    break

            parts.append(table_name[start:pos])

        # After each identifier, expect '.' separator or end of string
        if pos < length:
            if table_name[pos] == '.':
                pos += 1
                if pos >= length:
                    return None  # trailing dot, no identifier after
            else:
                return None  # unexpected character between identifiers

    return parts if parts else None


def validate_table_name(table_name: str | None) -> bool:
    """Validate a PostgreSQL table name reference.

    Follows PostgreSQL lexical rules from:
    https://www.postgresql.org/docs/current/sql-syntax-lexical.html#SQL-SYNTAX-IDENTIFIERS

    Accepts:
        users                          simple unquoted
        _my_table                      leading underscore
        public.users                   schema-qualified
        mydb.public.users              fully qualified (catalog.schema.table)
        "my-table"                     quoted with special chars
        "column with spaces"           quoted with spaces
        public."My-Table"              mixed quoting
        "My Schema"."My-Table"         both quoted
        "has""quote"                   escaped double quote inside

    Rejects:
        users'; DROP TABLE foo --      injection attempt
        ""                             zero-length identifier
        .users / users.                leading or trailing dot
        a.b.c.d                        more than 3 parts
        123table                       starts with digit (unquoted)
        my-table                       hyphen in unquoted identifier
        (empty string)                 empty input
        (identifiers > 63 bytes)       exceeds NAMEDATALEN - 1
    """
    if not table_name:
        return False

    parts = _parse_identifier_parts(table_name)

    if parts is None:
        return False

    if len(parts) > MAX_PARTS:
        return False

    # Each identifier must fit within NAMEDATALEN - 1 (63 bytes)
    for part in parts:
        if len(part.encode('utf-8')) > MAX_IDENTIFIER_BYTES:
            return False

    return True


def validate_secret_arn_at_startup(secret_arn: str, region: str) -> None:
    """Verify the configured Secrets Manager ARN is readable at startup.

    Calls Secrets Manager once with GetSecretValue against the given ARN.
    Exits the process with a clear error message if the call fails, so the
    operator learns about misconfiguration (missing IAM permission, typo in
    ARN, wrong region, KMS Decrypt denied, deleted secret) at start time
    rather than at first query.

    The fetched credentials are discarded immediately. The connection pool
    will re-fetch them during its own initialize_pool call.

    Args:
        secret_arn: The ARN from --secret_arn.
        region: AWS region for Secrets Manager.

    Raises:
        SystemExit: If the secret cannot be read. Exit code 1.
    """
    try:
        get_credentials_from_secret(secret_arn, region)
    except Exception as e:
        logger.error(
            f'MCP server cannot start: unable to read Secrets Manager ARN '
            f'{secret_arn!r} in region {region!r}. '
            f'Verify the ARN exists, the region is correct, and the AWS '
            f'principal has secretsmanager:GetSecretValue (and kms:Decrypt '
            f'on the secret CMK if non-default). '
            f'Underlying error: {type(e).__name__}: {e}'
        )
        sys.exit(1)

    logger.success(f'Verified Secrets Manager access for {secret_arn} in region {region}')


def _parse_enum_flag(enum_type: Any, value: str, flag: str) -> Any:
    """Look up a startup flag value by enum member name, or exit 2 naming the flag."""
    try:
        return enum_type[value]
    except KeyError:
        names = [member.name for member in enum_type]
        accepted = ', '.join(names[:-1]) + ' or ' + names[-1]
        logger.error(f"Invalid {flag} '{value}': use {accepted}.")
        sys.exit(2)


def main():
    """Main entry point for the MCP server application.

    Runs the MCP server with CLI argument support for PostgreSQL connections.
    """
    global db_connection_map
    global readonly_query
    global configured_secret_arns
    global privilege_check_policy
    global configured_rds_proxy_mode
    global configured_ca_bundle
    global configured_sslmode
    global startup_pg_wire_connection

    # main() is normally called once, but reset this lifecycle handoff so a
    # failed/test invocation cannot leave a stale connection for a later run.
    startup_pg_wire_connection = None

    # psycopg's async mode does not support ProactorEventLoop. Set the policy
    # before startup validation or MCP can create an event loop.
    _configure_windows_event_loop_policy()

    parser = argparse.ArgumentParser(
        description='An AWS Labs Model Context Protocol (MCP) server for postgres'
    )

    parser.add_argument(
        '--connection_method',
        help='Connection method to the database. It can be RDS_API, PG_WIRE_PROTOCOL OR PG_WIRE_IAM_PROTOCOL)',
    )
    parser.add_argument('--db_cluster_arn', help='ARN of the RDS or Aurora Postgres cluster')
    parser.add_argument('--db_type', help='APG for Aurora Postgres or RPG for RDS Postgres')
    parser.add_argument('--db_endpoint', help='Instance endpoint address')
    parser.add_argument('--region', help='AWS region')
    parser.add_argument(
        '--rds_proxy',
        choices=[RDS_PROXY_OFF, RDS_PROXY_AUTO],
        default=RDS_PROXY_OFF,
        help=(
            'RDS Proxy auto-detection for standalone RDS PostgreSQL instances (RPG) '
            "and Aurora PostgreSQL clusters (APG). 'off' (default) connects directly, "
            "as before. 'auto' looks for an available RDS Proxy fronting the target and "
            'connects through it when one is found that accepts the connection method '
            'and secret in use. For a cluster, the proxy endpoint is chosen to match '
            'the cluster endpoint supplied: writer to the default endpoint, reader to a '
            'READ_ONLY proxy endpoint; a custom or member-instance endpoint always '
            'connects directly. Opt-in because routing through a proxy can turn a '
            "working direct connection into a failure: the proxy's Auth config may not "
            'register the secret, its IAMAuth mode may not match the connection method, '
            'an rds-db:connect policy scoped to the instance will not authorize the '
            'proxy (prx-*), and the proxy may not be reachable from a host that can '
            'reach the target. Needs rds:DescribeDBProxies and '
            'rds:DescribeDBProxyTargets, plus rds:DescribeDBProxyEndpoints for Aurora '
            'read-only routing.'
        ),
    )
    parser.add_argument(
        '--privilege_check',
        choices=[PRIVILEGE_CHECK_ENFORCE, PRIVILEGE_CHECK_WARN, PRIVILEGE_CHECK_OFF],
        default=PRIVILEGE_CHECK_WARN,
        help=(
            'Least-privilege guardrail applied when a database connection is established. '
            "'warn' (default) logs a warning but allows a connection whose Postgres role is a "
            "superuser or a member of rds_superuser; 'enforce' rejects it (recommended for "
            "production); 'off' skips the check. Use a dedicated least-privilege role "
            '(see README) and set enforce rather than operating as a superuser.'
        ),
    )
    parser.add_argument(
        '--allow_write_query', action='store_true', help='Enforce readonly SQL statements'
    )
    parser.add_argument('--database', help='Database name')
    parser.add_argument(
        '--port',
        type=int,
        default=None,
        help=(
            'Database port for the startup connection. Omit to use the port AWS reports '
            'for the endpoint. Must be omitted with --connection_method RDS_API.'
        ),
    )
    parser.add_argument(
        '--sslmode',
        choices=ALLOWED_SSLMODES,
        default=DEFAULT_SSLMODE,
        help=(
            'TLS mode for direct (psycopg / PG Wire) connections. The connection '
            'is always encrypted; this tunes certificate verification: '
            "'verify-full' (default) verifies the CA chain and the hostname; "
            "'verify-ca' verifies the CA chain but not the hostname (use for "
            'IP/tunnel/CNAME endpoints that will not match the certificate); '
            "'require' encrypts but does not verify the certificate (e.g. a "
            'self-signed cert you do not want to validate). Plaintext modes are '
            'not offered.'
        ),
    )
    parser.add_argument(
        '--ca_bundle',
        default=None,
        help=(
            'CA bundle for certificate verification on psycopg (PG Wire) '
            "connections when --sslmode is 'verify-ca' or 'verify-full'. Either a "
            'path to a PEM file (e.g. a private CA for self-hosted PostgreSQL) or '
            "the literal 'system' to use the OS trust store. Overrides the bundled "
            'combined AWS CA bundle (RDS private CAs + public Amazon roots) shipped '
            "with the package. Ignored when --sslmode is 'require'."
        ),
    )
    parser.add_argument(
        '--secret_arn',
        required=False,
        action='append',
        default=None,
        help=(
            'Pin a Secrets Manager secret, and so the database user, to a target: '
            '"<target>=<secret ARN>". Repeat the flag once per target. <target> is a '
            'cluster identifier for an Aurora or RDS Multi-AZ DB cluster (every endpoint '
            'of the cluster uses it), or the endpoint address of a standalone RDS '
            'instance (a read replica has its own endpoint and needs its own pin). '
            'Targets are case-insensitive. The server connects only to pinned targets '
            "and never falls back to a default or to the target's master secret; the "
            'one exception is an Aurora express cluster this server process created '
            'with create_cluster, which connects over PG_WIRE_IAM_PROTOCOL as its master '
            "user when unpinned. The secret must be in the target's region. For "
            'PG_WIRE_IAM_PROTOCOL the '
            'secret supplies the username (it must still contain a password field). '
            'Pins are read at startup only: adding or changing one requires a restart. '
            'The LLM cannot choose a secret.'
        ),
    )
    args = parser.parse_args()

    try:
        secret_arn_map = parse_secret_arn_args(args.secret_arn)
    except SecretArnConfigError as e:
        logger.error(str(e))
        sys.exit(2)

    # Flag values are checked like argparse checks its own: exit 2, naming the flag.
    startup_db_type: Optional[DatabaseType] = None
    startup_connection_method: Optional[ConnectionMethod] = None
    if args.db_type:
        startup_db_type = _parse_enum_flag(DatabaseType, args.db_type, '--db_type')
        if not args.connection_method:
            logger.error('--connection_method is required with --db_type.')
            sys.exit(2)
        startup_connection_method = _parse_enum_flag(
            ConnectionMethod, args.connection_method, '--connection_method'
        )
    logger.info(
        f'MCP configuration:\n'
        f'db_type:{args.db_type}\n'
        f'db_cluster_arn:{args.db_cluster_arn}\n'
        f'connection_method:{args.connection_method}\n'
        f'db_endpoint:{args.db_endpoint}\n'
        f'region:{args.region}\n'
        f'allow_write_query:{args.allow_write_query}\n'
        f'database:{args.database}\n'
        f'port:{args.port}\n'
        f'secret_arn pins: {len(secret_arn_map)}\n'
    )

    readonly_query = not args.allow_write_query
    privilege_check_policy = args.privilege_check
    configured_rds_proxy_mode = args.rds_proxy
    configured_ca_bundle = args.ca_bundle
    configured_sslmode = args.sslmode
    # Surface a reduced TLS posture so operators/auditors can see it in logs.
    # The connection is still encrypted (plaintext modes are not offered), but
    # any mode below the default (verify-full) verifies less of the server's
    # identity: 'verify-ca' skips the hostname check, 'require' skips
    # certificate verification entirely.
    if configured_sslmode != DEFAULT_SSLMODE:
        logger.warning(
            f'TLS certificate verification reduced: --sslmode={configured_sslmode} '
            f'(default is {DEFAULT_SSLMODE}). Connections remain encrypted, but '
            'the server certificate is '
            + (
                'not verified.'
                if configured_sslmode == 'require'
                else 'verified without a hostname check.'
            )
        )
    configured_secret_arns.clear()
    configured_secret_arns.update(secret_arn_map)

    # Probe every pinned ARN at startup so misconfiguration surfaces before
    # any query is attempted. Each secret is read in its own region: a pin is
    # only used for a target in the secret's region, which need not be --region.
    for target, arn in configured_secret_arns.items():
        try:
            validate_secret_arn_at_startup(arn, _secret_arn_region(arn) or args.region)
        except SystemExit:
            logger.error(f'Configured --secret_arn entry for target {target!r} is unreadable.')
            raise

    try:
        if startup_db_type and startup_connection_method:
            # Create the appropriate database connection based on the provided parameters
            db_connection: Optional[AbstractDBConnection] = None

            # A standalone RDS instance has no cluster ARN.
            cluster_identifier = args.db_cluster_arn.split(':')[-1] if args.db_cluster_arn else ''
            try:
                db_connection, llm_response = internal_create_connection(
                    region=args.region,
                    database_type=startup_db_type,
                    connection_method=startup_connection_method,
                    cluster_identifier=cluster_identifier,
                    db_endpoint=args.db_endpoint or '',
                    port=args.port,
                    database=args.database,
                )
            except TargetArgumentError as e:
                # A configuration problem (no pin for the target, a flag the
                # connection method does not use, a mismatched port): say
                # which flag to change.
                logger.error(f'Refusing to start: {e.cli_message}')
                sys.exit(1)
            except (ValueError, ClientError, BotoCoreError) as e:
                # An unknown cluster, an AWS error, missing credentials: report
                # it plainly instead of a traceback.
                logger.error(f'Refusing to start: {e}')
                sys.exit(1)
            except Exception as e:
                # Anything else is unexpected; keep the traceback to debug it.
                logger.exception(f'Refusing to start: unexpected error: {e}')
                sys.exit(1)

            # Validate the database connection: connectivity plus the
            # least-privilege guardrail. Under 'enforce' a superuser /
            # rds_superuser connection aborts startup; under the default
            # 'warn' it is allowed with a logged warning.
            if db_connection:
                if _startup_validation_uses_serving_loop(db_connection):
                    # Defer loop-affine validation to the MCP lifespan. Running
                    # it through asyncio.run() here would bind the pool and
                    # RWLock to a temporary loop that closes before mcp.run().
                    startup_pg_wire_connection = db_connection
                else:
                    try:
                        asyncio.run(validate_connection(db_connection, privilege_check_policy))
                        logger.success('Successfully validated database connection to Postgres')
                    except ConnectionValidationError as e:
                        # The exception message carries its own remediation: an
                        # over-privileged rejection mentions the --privilege_check
                        # override, while a connectivity/unverifiable failure does
                        # not (relaxing the policy would not make an unreachable DB
                        # reachable).
                        logger.error(f'Refusing to start: {e}')
                        sys.exit(1)
                    except Exception as e:
                        logger.error(
                            f'Failed to validate database connection to Postgres: {e}. '
                            'Exit the MCP server'
                        )
                        sys.exit(1)

        logger.info('Postgres MCP server started')
        try:
            mcp.run()
        except (_StartupRefusedError, BaseExceptionGroup) as e:
            # stdio's AnyIO task group wraps lifespan failures. Translate only
            # deliberate startup refusals after those task groups have unwound;
            # an unrelated failure (even in a mixed group) must retain its traceback.
            if not _is_startup_refusal(e):
                raise
            raise SystemExit(1) from None
        logger.info('Postgres MCP server stopped')
    finally:
        # The lifespan closes loop-bound pools on MCP's serving loop. Keep this
        # synchronous fallback for exits before that lifespan is entered.
        db_connection_map.close_all()
        startup_pg_wire_connection = None


if __name__ == '__main__':
    main()

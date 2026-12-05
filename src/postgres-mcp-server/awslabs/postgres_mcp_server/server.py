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
import base64
import boto3
import hashlib
import hmac
import json
import re
import secrets
import string
import sys
import threading
from awslabs.postgres_mcp_server.connection.abstract_db_connection import AbstractDBConnection
from awslabs.postgres_mcp_server.connection.cp_api_connection import (
    DEFAULT_POSTGRES_PORT,
    PROXY_LISTEN_PORT,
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
from botocore.exceptions import ClientError
from contextlib import asynccontextmanager
from datetime import datetime
from loguru import logger
from mcp.server.mcpserver import Context, MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS
from pydantic import Field
from typing import Annotated, Any, AsyncIterator, Dict, List, Optional, Tuple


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
#       upgrades and the create_cluster bootstrap (which connects as the
#       rds_superuser master before any least-privilege role exists) don't
#       break; operators are encouraged to set 'enforce' in production.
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

# Per-target Secrets Manager ARN overrides configured at server startup via
# repeatable --secret_arn flags. Lookups are by:
#   - Cluster identifier (e.g. 'mcp-prod-1') for Aurora / RDS-multi-AZ-cluster
#     deployments. Matches the ``cluster_identifier`` parameter resolved
#     from --db_cluster_arn or from the connect_to_database tool.
#   - Instance endpoint hostname (e.g.
#     'myinstance.abc123.us-west-2.rds.amazonaws.com') for the RPG single-
#     instance deployment. Matches the AWS-resolved Endpoint.Address that
#     describe_db_instances returns, NOT any caller-supplied alias.
# The keying is intentional: the LLM can never inject a target string
# that wasn't provided by the operator at startup. configured_default_secret_arn
# (a bare --secret_arn ARN with no key) is used when no per-target entry
# matches; cluster/instance MasterUserSecret is used as a final fallback.
configured_secret_arns: Dict[str, str] = {}
configured_default_secret_arn: Optional[str] = None
# A configured PG-wire connection is constructed and cached synchronously in
# main(), but its pool must not be initialized until MCP starts serving on its
# own event loop. The lifespan validates it on that loop before tool calls are
# accepted.
startup_pg_wire_connection: Optional[AbstractDBConnection] = None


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


def extract_cell(cell: dict):
    """Extracts the scalar or array value from a single cell."""
    if cell.get('isNull'):
        return None
    for key in (
        'stringValue',
        'longValue',
        'doubleValue',
        'booleanValue',
        'blobValue',
        'arrayValue',
    ):
        if key in cell:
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


@mcp.tool(name='run_query', description='Run a SQL query against PostgreSQL')
async def run_query(
    sql: Annotated[str, Field(description='The SQL query to run')],
    ctx: Context,
    connection_method: Annotated[ConnectionMethod, Field(description='connection method')],
    cluster_identifier: Annotated[str, Field(description='Cluster identifier')],
    db_endpoint: Annotated[str, Field(description='database endpoint')],
    database: Annotated[str, Field(description='database name')],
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
        db_endpoint: database endpoint
        database: database name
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

    db_connection = db_connection_map.get(
        method=connection_method,
        cluster_identifier=cluster_identifier,
        db_endpoint=db_endpoint,
        database=database,
    )
    if not db_connection:
        err = (
            f'No database connection available for method:{connection_method}, '
            f'cluster_identifier:{cluster_identifier}, db_endpoint:{db_endpoint}, database:{database}'
        )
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
    db_endpoint: Annotated[str, Field(description='database endpoint')],
    database: Annotated[str, Field(description='database name')],
    table_name: Annotated[str, Field(description='name of the table')],
    ctx: Context,
) -> list[dict]:
    """Get a table's schema information given the table name.

    Args:
        connection_method: connection method
        cluster_identifier: Cluster identifier
        db_endpoint: database endpoint
        database: database name
        table_name: name of the table
        ctx: MCP context for logging and state management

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
    cluster_identifier: Annotated[str, Field(description='cluster identifier')],
    db_endpoint: Annotated[str, Field(description='database endpoint')],
    port: Annotated[int, Field(description='Postgres port')],
    database: Annotated[str, Field(description='database name')],
    rds_proxy: Annotated[
        Optional[str],
        Field(
            description=(
                "Optional RDS Proxy mode for this connection: 'auto' to connect through "
                "an RDS Proxy fronting the target when a usable one exists, 'off' to "
                'connect directly. Omit to use the server default set by --rds_proxy.'
            )
        ),
    ] = None,
) -> str:
    """Connect to a specific database save the connection internally.

    Args:
        region: region of the database. Required parametere.
        database_type: Either APG for Aurora Postgres or RPG for RDS Postgres cluster. Required parameter
        connection_method: Either RDS_API, PG_WIRE_PROTOCOL, or PG_WIRE_IAM_PROTOCOL. Required parameter
        cluster_identifier: Either Aurora Postgres cluster identifier or RDS Postgres cluster identifier
        db_endpoint: database endpoint
        port: database port
        database: database name. Required parameter
        rds_proxy: Optional. 'auto' to connect through an RDS Proxy fronting the
            target when a usable one exists, 'off' to connect directly. Omit to
            use the server default. Applies to standalone RDS instances and to
            Aurora clusters addressed by their writer or reader endpoint; a
            custom or member-instance endpoint always connects directly, since a
            proxy chooses its own backend.

        Supported scenario:
        1. Aurora Postgres database with RDS_API + Credential Manager:
            cluster_identifier must be set
            db_endpoint and port will be ignored
        2. Aurora Postgres database with direct connection + IAM:
            cluster_identifier must be set
            db_endpoint must be set
        3. Aurora Postgres database with direct connection + PG_AUTH (Credential Manager):
            cluster_identifier must be set
            db_endpoint must be set
        4. RDS Postgres database with direct connection + PG_AUTH (Credential Manager):
            credential manager setting is either on instance or cluster
            db_endpoint must be set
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
        # Caveat: connections established through connect_to_database (and the
        # startup path) are validated at creation, so skipping re-validation for
        # a cached one is safe. Connections seeded by create_cluster /
        # create_cluster_worker are cached WITHOUT validation (an intentional
        # bootstrap: the freshly created cluster only has the rds_superuser
        # master and no least-privilege role yet). For those this skip means an
        # over-privileged connection is not surfaced/evicted on reconnect — under
        # the default 'warn' this is moot, and under 'enforce' it is the known
        # create_cluster bootstrap gap tracked as a follow-up (validate-on-create
        # with a bootstrap exemption).
        existing_connections = db_connection_map.list_connections()

        db_connection, llm_response = internal_create_connection(
            region=region,
            database_type=database_type,
            connection_method=connection_method,
            cluster_identifier=cluster_identifier,
            db_endpoint=db_endpoint,
            port=port,
            database=database,
            rds_proxy=rds_proxy,
        )

        was_cached = any(existing is db_connection for existing in existing_connections)

        if was_cached:
            # A previously-validated over-privileged connection keeps its
            # diagnostic flag, so re-surface the advisory on reconnect too.
            return attach_privilege_advisory(str(llm_response), db_connection)

        # Newly-created connection: eagerly initialize the pool (so it's ready
        # for queries and created_time is set at connect time) and run the
        # least-privilege guardrail. On ANY failure, evict AND close the fresh
        # connection:
        #   - evict so a rejected/broken connection can't be reached later via
        #     run_query (fail-closed: a fresh connection we could not validate
        #     must not remain cached);
        #   - close so we don't orphan an already-opened AsyncConnectionPool
        #     with live backend sessions.
        # Evict by object identity because the map key uses the AWS-resolved
        # endpoint/port, which may differ from the caller-supplied args here
        # (empty db_endpoint, non-5432 port, host casing); a key-based remove()
        # rebuilt from caller args could miss and leave the connection cached.
        try:
            if isinstance(db_connection, PsycopgPoolConnection):
                await db_connection.initialize_pool()
            await validate_connection(db_connection, privilege_check_policy)
        except Exception:
            db_connection_map.remove_connection(db_connection)
            try:
                await db_connection.close()
            except Exception as close_err:
                logger.warning(
                    f'Error closing rejected/failed connection during cleanup: {close_err}'
                )
            raise

        return attach_privilege_advisory(str(llm_response), db_connection)

    except Exception as e:
        logger.exception(f'connect_to_database failed with error: {str(e)}')
        llm_response = {'status': 'Failed', 'error': str(e)}
        return json.dumps(llm_response, indent=2)


@mcp.tool(name='is_database_connected', description='Check if a connection has been established')
def is_database_connected(
    cluster_identifier: Annotated[str, Field(description='cluster identifier')],
    db_endpoint: Annotated[str, Field(description='database endpoint')] = '',
    database: Annotated[str, Field(description='database name')] = 'postgres',
) -> bool:
    """Check if a connection has been established.

    Args:
        cluster_identifier: cluster identifier
        db_endpoint: database endpoint
        database: database name

    Returns:
        result in boolean
    """
    global db_connection_map
    if db_connection_map.get(ConnectionMethod.RDS_API, cluster_identifier, db_endpoint, database):
        return True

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

    Note (serverless path): the connection cached for subsequent run_query calls is a
    dedicated **non-superuser** role (mcp_app), not the cluster master. So statements
    that need master/rds_superuser privileges (e.g. CREATE EXTENSION, CREATE ROLE,
    ALTER SYSTEM) will NOT work through run_query right after create_cluster, even
    under the default --privilege_check=warn. Use connect_to_database with the master
    (or a suitably privileged role) for administrative work. The express path is
    unchanged and still connects as the master.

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

    database_type = DatabaseType.APG
    if with_express_configuration:
        connection_method = ConnectionMethod.PG_WIRE_IAM_PROTOCOL
    else:
        connection_method = ConnectionMethod.RDS_API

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

        internal_create_express_cluster(cluster_identifier, region)

        properties = internal_get_cluster_properties(
            cluster_identifier=cluster_identifier, region=region
        )

        setup_aurora_iam_policy_for_current_user(
            db_user=properties['MasterUsername'],
            cluster_resource_id=properties['DbClusterResourceId'],
            cluster_region=region,
        )

        # Least-privilege bootstrap is NOT applied on the express path. Express
        # clusters are IAM/PAM-only (no native password auth), so the Secrets
        # Manager credential model the bootstrap uses cannot authenticate a
        # provisioned role there ("PAM authentication failed"); the only role an
        # express cluster has is its IAM master (`postgres`, an rds_superuser
        # member). Express therefore keeps its existing behavior: cache the
        # master IAM connection. Consequence: under --privilege_check=enforce the
        # express create path still connects as the over-privileged master (the
        # create_cluster gap is closed for the serverless path only). Operators
        # who need least privilege on express should connect with a dedicated
        # role via connect_to_database. See
        # docs/design/create-cluster-least-privilege-bootstrap.md (FR11).
        internal_create_connection(
            region=region,
            database_type=database_type,
            connection_method=connection_method,
            cluster_identifier=cluster_identifier,
            db_endpoint=properties['Endpoint'],
            port=properties.get('Port', DEFAULT_POSTGRES_PORT),
            database=database,
        )

        result = {
            'status': 'Completed',
            'cluster_identifier': cluster_identifier,
            'db_endpoint': properties['Endpoint'],
            'message': 'Express cluster creation completed successfully',
        }

        return json.dumps(result, indent=2)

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
            database_type,
            connection_method,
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


# --- create_cluster least-privilege bootstrap ------------------------------
# A freshly created cluster has only the rds_superuser master role, so caching
# the master connection for run_query is an over-privileged bootstrap gap (it is
# never seen by the privilege guardrail). Instead, create_cluster provisions a
# dedicated non-superuser read/write role, authenticates it via a Secrets
# Manager secret, validates it, and caches ONLY that connection; the master is
# used transiently to provision the role and is never stored in
# db_connection_map. See docs/design/create-cluster-least-privilege-bootstrap.md.
LOW_PRIV_ROLE_NAME = 'mcp_app'
# Role names allowed in the bootstrap DDL (see _bootstrap_role_statements).
_SAFE_ROLE_NAME = re.compile(r'[a-z_][a-z0-9_]{0,62}')


def _run_coro_blocking(coro):
    """Run a coroutine to completion from sync code, even if a loop is running.

    ``create_cluster`` is a synchronous MCP tool and ``create_cluster_worker`` runs
    in a plain thread; both need to drive the async bootstrap. When no event loop
    is running in this thread, use ``asyncio.run``. When one is (e.g. the tool was
    invoked directly on the server's event-loop thread, or from an async test),
    ``asyncio.run`` would raise, so run the coroutine on a dedicated worker thread
    and block for its result.
    """
    import concurrent.futures

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coro).result()


def _app_secret_name(cluster_identifier: str) -> str:
    """Fixed Secrets Manager name for a cluster's low-privilege role secret."""
    return f'mcp/{cluster_identifier}/app'


def _generate_role_password(length: int = 32) -> str:
    """Generate a strong role password from a SQL/JSON-safe charset.

    Letters and digits only: high entropy, and no single quote, double quote, or
    backslash, so the value is safe both in a single-quoted SQL literal and in
    JSON. It lives only in memory and in Secrets Manager and is never logged.
    """
    alphabet = string.ascii_letters + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(length))


def _quote_ident(identifier: str) -> str:
    """Double-quote a SQL identifier, escaping embedded double quotes."""
    return '"' + identifier.replace('"', '""') + '"'


def _scram_sha256_verifier(
    password: str, iterations: int = 4096, salt: bytes | None = None
) -> str:
    """Build a PostgreSQL SCRAM-SHA-256 password verifier for ``password``.

    Lets ``CREATE ROLE ... PASSWORD`` carry the (non-reversible) verifier instead
    of the plaintext, so the plaintext never appears in the DDL -- which on the
    Data API path is an ``rds-data:ExecuteStatement`` request parameter that could
    be captured by request logging. Postgres stores a pre-hashed verifier verbatim
    and the client still authenticates with the plaintext from the Secrets Manager
    secret, so role behavior is unchanged (Postgres already stores passwords as
    SCRAM verifiers; this just pre-computes the same thing client-side).

    Format (RFC 5802 / PostgreSQL):
    ``SCRAM-SHA-256$<iterations>:<b64 salt>$<b64 StoredKey>:<b64 ServerKey>``.

    The generated password is ASCII letters+digits, for which SASLprep is the
    identity, so no normalization is applied. ``salt`` is injectable for tests.
    """
    if not password.isascii():
        # SASLprep (RFC 4013) would normalize a non-ASCII password before hashing;
        # we skip it because the generated password is ASCII alnum. Fail loud rather
        # than silently emit a verifier that Postgres' SASLprep'd hash won't match.
        raise ValueError('SCRAM verifier helper expects an ASCII password')
    if salt is None:
        salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iterations, dklen=32)
    client_key = hmac.new(salted, b'Client Key', hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b'Server Key', hashlib.sha256).digest()
    salt_b64 = base64.b64encode(salt).decode('ascii')
    stored_b64 = base64.b64encode(stored_key).decode('ascii')
    server_b64 = base64.b64encode(server_key).decode('ascii')
    return f'SCRAM-SHA-256${iterations}:{salt_b64}${stored_b64}:{server_b64}'


def _bootstrap_role_statements(database: str, role: str, password: str) -> List[str]:
    """DDL provisioning the low-privilege read/write role (FR4).

    Idempotent (PostgreSQL has no CREATE ROLE IF NOT EXISTS): create the role, or,
    when it already exists (SQLSTATE ``duplicate_object``), rotate its password.
    Using the exception rather than a ``pg_roles`` lookup means the role name only
    ever appears as a quoted identifier, never inside a string literal. Grants are
    DB-scoped read/write with NO server-level privilege. Role passwords cannot be
    bound parameters, so the SCRAM verifier is interpolated as a single-quoted
    literal; it is base64 plus a fixed prefix and cannot contain a quote. Role and
    database names go through ``_quote_ident``.
    """
    # The role name is placed inside a DO $$ ... $$ body, where quoting it as an
    # identifier does not protect against a "$$" in the name ending the body
    # early. Accept only a plain lowercase identifier.
    if not _SAFE_ROLE_NAME.fullmatch(role):
        raise ValueError(f'unsafe role name for bootstrap DDL: {role!r}')
    qrole = _quote_ident(role)
    qdb = _quote_ident(database)
    # Carry a pre-computed SCRAM-SHA-256 verifier, not the plaintext, so the
    # password never appears in the DDL. The base64 verifier contains no single
    # quote or backslash, so it is safe in a single-quoted literal (and its single
    # '$' characters do not terminate the surrounding DO $$ ... $$ block).
    pw = f"'{_scram_sha256_verifier(password)}'"
    return [
        f'DO $$ BEGIN '
        f'CREATE ROLE {qrole} LOGIN PASSWORD {pw}; '
        f'EXCEPTION WHEN duplicate_object THEN '
        f'ALTER ROLE {qrole} LOGIN PASSWORD {pw}; '
        f'END $$;',
        f'GRANT CONNECT ON DATABASE {qdb} TO {qrole};',
        f'GRANT USAGE, CREATE ON SCHEMA public TO {qrole};',
        f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {qrole};',
        f'GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {qrole};',
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA public '
        f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {qrole};',
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE ON SEQUENCES TO {qrole};',
    ]


def _teardown_role_statements(database: str, role: str) -> List[str]:
    """Best-effort statements to remove the low-priv role and its grants (FR9).

    Reverses ``_bootstrap_role_statements`` so DROP ROLE is not blocked by
    dependent privileges (default ACL entries, schema/database grants) -- a bare
    DROP ROLE raises ``2BP01`` once any grant exists. Each statement is run
    independently and best-effort; DROP ROLE comes last.
    """
    qrole = _quote_ident(role)
    qdb = _quote_ident(database)
    return [
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE USAGE ON SEQUENCES FROM {qrole};',
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA public '
        f'REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM {qrole};',
        f'REVOKE USAGE ON ALL SEQUENCES IN SCHEMA public FROM {qrole};',
        f'REVOKE SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public FROM {qrole};',
        f'REVOKE USAGE, CREATE ON SCHEMA public FROM {qrole};',
        f'REVOKE CONNECT ON DATABASE {qdb} FROM {qrole};',
        f'DROP OWNED BY {qrole};',
        f'DROP ROLE IF EXISTS {qrole};',
    ]


def _secretsmanager_client(region: str):
    """Build a Secrets Manager client (mirrors get_credentials_from_secret)."""
    return boto3.Session().client(service_name='secretsmanager', region_name=region)


def _create_or_update_app_secret(
    region: str,
    secret_name: str,
    username: str,
    password: str,
    host: str,
    port: int,
    database: str,
) -> str:
    """Create, or update if it already exists, the low-priv role's secret (FR6).

    Returns the secret ARN. The shape matches what ``get_credentials_from_secret``
    reads. The password is written only to Secrets Manager and is never logged.
    """
    client = _secretsmanager_client(region)
    payload = json.dumps(
        {
            'username': username,
            'password': password,
            'engine': 'postgres',
            'host': host,
            'port': port,
            'dbname': database,
        }
    )
    try:
        return client.create_secret(Name=secret_name, SecretString=payload)['ARN']
    except client.exceptions.ResourceExistsException:
        client.put_secret_value(SecretId=secret_name, SecretString=payload)
        return client.describe_secret(SecretId=secret_name)['ARN']


def _best_effort_delete_app_secret(region: str, secret_name: str) -> None:
    """Best-effort secret deletion for the bootstrap-failure cleanup path (FR9)."""
    try:
        _secretsmanager_client(region).delete_secret(
            SecretId=secret_name, ForceDeleteWithoutRecovery=True
        )
    except Exception as e:  # pragma: no cover - cleanup is best-effort
        logger.warning(f'best-effort delete of secret {secret_name} failed: {type(e).__name__}')


async def bootstrap_low_privilege_connection(
    region: str,
    database_type: DatabaseType,
    low_priv_connection_method: ConnectionMethod,
    cluster_identifier: str,
    db_endpoint: str,
    port: int,
    database: str,
    master_connection: AbstractDBConnection,
) -> AbstractDBConnection:
    """Provision ``mcp_app`` and cache only its validated connection.

    ``master_connection`` is a transient, write-capable connection that is NOT in
    ``db_connection_map``; it is used solely to run the provisioning DDL and is
    always closed before this returns (FR2). On success the low-privilege
    connection is cached and returned (FR3). On any failure nothing is cached, a
    best-effort cleanup of the role and secret runs, and the error is re-raised
    (FR9).

    Args:
        region: AWS region.
        database_type: APG / RPG.
        low_priv_connection_method: transport for the cached low-priv connection
            (RDS_API on the serverless path; PG_WIRE_PROTOCOL on the express path).
        cluster_identifier: the created cluster.
        db_endpoint: AWS-resolved endpoint of the cluster.
        port: cluster port.
        database: default database.
        master_connection: transient write-capable master connection (not cached).

    Returns:
        The cached, validated low-privilege connection.

    Raises:
        Exception: any bootstrap failure, after fail-closed cleanup.
    """
    global configured_secret_arns
    role = LOW_PRIV_ROLE_NAME
    secret_name = _app_secret_name(cluster_identifier)
    password = _generate_role_password()
    low_priv_conn: Optional[AbstractDBConnection] = None
    secret_created = False
    role_created = False
    # Preserve any operator-configured --secret_arn entry for this target so a
    # bootstrap failure restores it rather than dropping it (we only take the
    # entry over on success, where the low-priv secret is the intended one).
    prior_secret_arn = configured_secret_arns.get(cluster_identifier)
    try:
        # A PG-wire master (express path) needs its pool before execute_query;
        # a Data API master (serverless) does not.
        if isinstance(master_connection, PsycopgPoolConnection):
            await master_connection.initialize_pool()

        # 1. Provision the role as master (write-capable). These statements carry
        #    the generated password; they are executed, never logged.
        for stmt in _bootstrap_role_statements(database, role, password):
            await master_connection.execute_query(stmt)
            # The first statement creates the role; once any statement has run,
            # a role may exist and the teardown path must try to remove it.
            role_created = True
        logger.info(f"Provisioned low-privilege role '{role}' on cluster '{cluster_identifier}'")

        # 2. Store the role credentials in Secrets Manager.
        secret_arn = _create_or_update_app_secret(
            region, secret_name, role, password, db_endpoint, port, database
        )
        secret_created = True

        # 3. Make the low-priv connection resolve to the app secret (precedence
        #    over the cluster master secret), then build and cache it.
        configured_secret_arns[cluster_identifier] = secret_arn
        new_conn: AbstractDBConnection
        new_conn, _ = internal_create_connection(
            region=region,
            database_type=database_type,
            connection_method=low_priv_connection_method,
            cluster_identifier=cluster_identifier,
            db_endpoint=db_endpoint,
            port=port,
            database=database,
        )
        # Record it for the cleanup path before anything else can fail.
        low_priv_conn = new_conn

        # 4. Initialize the pool (PG-wire) and validate the low-priv connection
        #    (FR8): it must not be over-privileged, so run_query only ever reuses
        #    a validated connection.
        if isinstance(new_conn, PsycopgPoolConnection):
            await new_conn.initialize_pool()
        await validate_connection(new_conn, privilege_check_policy)

        return new_conn
    except Exception:
        # Fail closed (FR9): never cache the master; drop a partial low-priv
        # connection; best-effort cleanup of the role and secret.
        if low_priv_conn is not None:
            db_connection_map.remove_connection(low_priv_conn)
            try:
                await low_priv_conn.close()
            except Exception as close_err:
                logger.warning(f'error closing low-priv connection during cleanup: {close_err}')
        if prior_secret_arn is None:
            configured_secret_arns.pop(cluster_identifier, None)
        else:
            configured_secret_arns[cluster_identifier] = prior_secret_arn
        # Only attempt role teardown if a role may actually exist. If the master
        # connection never became usable (e.g. the pool failed to open), running
        # the teardown statements would just burn one connect timeout each.
        if role_created:
            for stmt in _teardown_role_statements(database, role):
                try:
                    await master_connection.execute_query(stmt)
                except Exception as drop_err:
                    logger.warning(
                        f'best-effort role teardown step failed: {type(drop_err).__name__}'
                    )
        if secret_created:
            _best_effort_delete_app_secret(region, secret_name)
        raise
    finally:
        # The master is bootstrap-only and must never be cached or reused (FR2).
        try:
            await master_connection.close()
        except Exception as m_close_err:
            logger.warning(f'error closing master bootstrap connection: {m_close_err}')


def create_cluster_worker(
    job_id: str,
    region: str,
    database_type: DatabaseType,
    connection_method: ConnectionMethod,
    cluster_identifier: str,
    engine_version: str,
    database: str,
    enable_iam_auth: bool = False,
):
    """Background worker for cluster creation.

    Args:
        job_id: Unique job identifier
        region: AWS region
        database_type: Database type (APG or RPG)
        connection_method: Connection method
        cluster_identifier: Cluster identifier
        engine_version: Engine version
        database: Database name
        enable_iam_auth: Enable IAM database authentication on the created cluster.
    """
    global db_connection_map
    global async_job_status
    global async_job_status_lock
    global readonly_query

    try:
        cluster_result = internal_create_serverless_cluster(
            region=region,
            cluster_identifier=cluster_identifier,
            engine_version=engine_version,
            database_name=database,
            enable_iam_auth=enable_iam_auth,
        )

        setup_aurora_iam_policy_for_current_user(
            db_user=cluster_result['MasterUsername'],
            cluster_resource_id=cluster_result['DbClusterResourceId'],
            cluster_region=region,
        )

        # Least-privilege bootstrap: a transient, write-capable master Data API
        # connection (NOT cached) provisions the mcp_app role; only that
        # validated low-privilege connection is cached for run_query. The master
        # connection is never stored in db_connection_map. The master secret is
        # the cluster's MasterUserSecret.SecretArn (ManageMasterUserPassword=True).
        cluster_props = internal_get_cluster_properties(
            cluster_identifier=cluster_identifier, region=region
        )
        master_connection = RDSDataAPIConnection(
            cluster_arn=cluster_props.get('DBClusterArn', ''),
            secret_arn=cluster_props.get('MasterUserSecret', {}).get('SecretArn', ''),
            database=database,
            region=region,
            readonly=False,
        )
        _run_coro_blocking(
            bootstrap_low_privilege_connection(
                region=region,
                database_type=database_type,
                low_priv_connection_method=connection_method,
                cluster_identifier=cluster_identifier,
                db_endpoint=cluster_result['Endpoint'],
                port=5432,
                database=database,
                master_connection=master_connection,
            )
        )

        try:
            async_job_status_lock.acquire()
            async_job_status[job_id]['state'] = 'succeeded'
        finally:
            async_job_status_lock.release()
    except Exception as e:
        logger.exception(f'create_cluster_worker failed with {e}')
        try:
            async_job_status_lock.acquire()
            async_job_status[job_id]['state'] = 'failed'
            async_job_status[job_id]['result'] = str(e)
        finally:
            async_job_status_lock.release()


def internal_create_connection(
    region: Annotated[str, Field(description='region')],
    database_type: Annotated[DatabaseType, Field(description='database type')],
    connection_method: Annotated[ConnectionMethod, Field(description='connection method')],
    cluster_identifier: Annotated[str, Field(description='cluster identifier')],
    db_endpoint: Annotated[str, Field(description='database endpoint')],
    port: Annotated[int, Field(description='Postgres port')],
    database: Annotated[str, Field(description='database name')] = 'postgres',
    rds_proxy: Annotated[
        Optional[str], Field(description="RDS Proxy mode override: 'off' or 'auto'")
    ] = None,
) -> Tuple:
    """Connect to a specific database save the connection internally.

    Secrets Manager ARN resolution priority (each step falls through if
    nothing matches):

      1. ``configured_secret_arns[cluster_identifier]`` if cluster path,
         else ``configured_secret_arns[db_endpoint]`` for the RPG instance
         path. The instance lookup uses the AWS-resolved endpoint
         hostname, not the caller-supplied input — operator must register
         the hostname exactly as RDS reports it.
      2. ``configured_default_secret_arn`` — the bare ``--secret_arn`` ARN
         with no key, intended as a default for any target the operator
         didn't pin explicitly.
      3. Cluster's / instance's ``MasterUserSecret.SecretArn`` from RDS
         describe_* responses. This is the natural default for clusters
         whose master user is managed by Secrets Manager
         (ManageMasterUserPassword=True).
      4. If none of the above yields a value, raise ``ValueError``.

    Note: the LLM cannot influence steps 1–2. The map keys are facts
    about the target derived from RDS metadata or operator configuration.

    Args:
        region: region
        database_type: database type (APG or RPG)
        connection_method: connection method (RDS_API, PG_WIRE_PROTOCOL, or PG_WIRE_IAM_PROTOCOL)
        cluster_identifier: cluster identifier
        db_endpoint: database endpoint
        port: database port
        database: database name
        rds_proxy: Per-call RDS Proxy mode ('off' or 'auto'), overriding the
            startup --rds_proxy setting. None means use the startup setting.
    """
    global db_connection_map
    global readonly_query
    global configured_secret_arns
    global configured_default_secret_arn

    logger.debug(
        f'Enter internal_create_connection\n'
        f'region:{region}\n'
        f'database_type:{database_type}\n'
        f'connection_method:{connection_method}\n'
        f'cluster_identifier:{cluster_identifier}\n'
        f'db_endpoint:{db_endpoint}\n'
        f'database:{database}\n'
        f'readonly_query:{readonly_query}'
    )

    if not region:
        raise ValueError("region can't be none or empty")

    if not connection_method:
        raise ValueError("connection_method can't be none or empty")

    if not database_type:
        raise ValueError("database_type can't be none or empty")

    if database_type == DatabaseType.APG and not cluster_identifier:
        raise ValueError("cluster_identifier can't be none or empty for Aurora Postgres Database")

    existing_conn = db_connection_map.get(
        connection_method, cluster_identifier, db_endpoint, database, port
    )
    if existing_conn:
        cached_response: Dict[str, Any] = {
            'connection_method': connection_method,
            'cluster_identifier': cluster_identifier,
            'db_endpoint': db_endpoint,
            'database': database,
            'port': port,
        }
        # This path returns before the proxy lookup, so read proxied-ness off the
        # cached connection rather than re-deriving it. Omitted when absent, so the
        # key means the same thing here as on the create path.
        cached_proxy = getattr(existing_conn, 'proxy_endpoint', None)
        if isinstance(cached_proxy, str) and cached_proxy:
            cached_response['proxy_endpoint'] = cached_proxy
        llm_response = json.dumps(cached_response, indent=2, default=str)
        return (existing_conn, llm_response)

    # Resolve the Secrets Manager ARN and master-username candidate from
    # cluster / instance metadata. Both feed the resolution below: the
    # operator-supplied --secret_arn override (per-target or default) wins
    # when set; otherwise we fall back to whatever AWS advertises. Express
    # clusters have no MasterUserSecret (IAM-only auth, no shared password)
    # but always populate MasterUsername.
    # always populate MasterUsername.
    metadata_secret_arn: str = ''
    metadata_master_username: str = ''
    # The RDS Proxy endpoint fronting this target, when there is one.
    # Deliberately kept separate from db_endpoint, which stays the
    # AWS-resolved instance or cluster endpoint for the whole function, because
    # db_endpoint serves as the target's identity: it keys the per-target
    # Secrets Manager override map, keys the connection map, and is echoed back to the caller.
    proxy_endpoint: Optional[str] = None
    # Set only on the standalone-RPG path; empty for cluster targets.
    db_instance_id: str = ''
    # Set only on the cluster path. eligible is False when the caller asked for a
    # custom or member-instance endpoint, which a proxy cannot reproduce.
    cluster_proxy_eligible: bool = False
    cluster_wants_read_only: bool = False

    enable_data_api: bool = False
    cluster_arn: str = ''

    if cluster_identifier:
        # Can be either APG (APG always requires cluster) or RPG multi-AZ cluster deployment case
        cluster_properties = internal_get_cluster_properties(
            cluster_identifier=cluster_identifier, region=region
        )

        enable_data_api = cluster_properties.get('HttpEndpointEnabled', False)
        cluster_arn = cluster_properties.get('DBClusterArn', '')
        metadata_secret_arn = cluster_properties.get('MasterUserSecret', {}).get('SecretArn', '')
        metadata_master_username = cluster_properties.get('MasterUsername', '') or ''

        cluster_writer_endpoint = cluster_properties.get('Endpoint', '')
        cluster_reader_endpoint = cluster_properties.get('ReaderEndpoint', '') or ''
        try:
            cluster_port = int(cluster_properties.get('Port') or 0)
        except (TypeError, ValueError):
            cluster_port = DEFAULT_POSTGRES_PORT

        if not db_endpoint:
            # No endpoint supplied: default to the cluster's writer endpoint/port
            # sourced directly from AWS. Caller never influences the host string.
            db_endpoint = cluster_writer_endpoint
            port = cluster_port
        else:
            # Endpoint supplied: validate (host, port) against the cluster's
            # advertised endpoints (writer, reader, custom, members). If the
            # caller-supplied pair does not match any legitimate endpoint,
            # refuse the connection — this prevents directing credentials or
            # IAM auth tokens at an attacker-controlled host.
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
                if valid_host.lower() == requested_host and valid_port == port:
                    matched = (valid_host, valid_port)
                    break

            if matched is None:
                valid_repr = ', '.join(f'{h}:{p}' for h, p in valid_endpoints) or '<none>'
                err = (
                    f"db_endpoint '{db_endpoint}:{port}' does not match any endpoint of "
                    f"cluster '{cluster_identifier}'. Valid endpoints: {valid_repr}"
                )
                logger.error(err)
                raise ValueError(err)

            db_endpoint, port = matched

        # Which role did the caller ask for? Classified after both branches so it
        # covers the default case too (no endpoint supplied resolves to the
        # writer). Derived from the AWS-resolved host, never the caller's raw
        # string. Only the writer and reader cluster endpoints have proxy
        # equivalents: a custom endpoint or a specific member instance endpoint
        # names a backend the proxy cannot be asked for, since the proxy chooses
        # -- those stay direct.
        if db_endpoint == cluster_writer_endpoint:
            cluster_proxy_eligible = True
        elif cluster_reader_endpoint and db_endpoint == cluster_reader_endpoint:
            cluster_proxy_eligible = True
            cluster_wants_read_only = True
    else:
        # Must be RPG instance only deployment case (i.e. without cluster).
        # internal_get_instance_properties already verifies that the supplied
        # endpoint matches an actual RDS instance endpoint in the account.
        # We still overwrite db_endpoint/port with the AWS-sourced values so
        # the connection string never comes from the caller-supplied string.
        instance_properties = internal_get_instance_properties(db_endpoint, region)
        metadata_secret_arn = instance_properties.get('MasterUserSecret', {}).get('SecretArn', '')
        metadata_master_username = instance_properties.get('MasterUsername', '') or ''
        instance_endpoint = instance_properties.get('Endpoint', {}) or {}
        resolved_host = instance_endpoint.get('Address', '')
        try:
            resolved_port = int(instance_endpoint.get('Port') or 0)
        except (TypeError, ValueError):
            resolved_port = DEFAULT_POSTGRES_PORT
        if resolved_host:
            db_endpoint = resolved_host
        if resolved_port:
            port = resolved_port

        # The proxy lookup itself happens after the secret is resolved, because
        # deciding whether a proxy will accept this connection requires knowing
        # which secret we will authenticate with.
        db_instance_id = instance_properties.get('DBInstanceIdentifier', '')

    # Resolve the Secrets Manager ARN. Per-target override map wins,
    # then the bare default ARN, then the cluster/instance MasterUserSecret.
    # IAM-only clusters (Aurora express) advertise no MasterUserSecret,
    # which is fine — the IAM branch below doesn't need one.
    #
    # The lookup key is the cluster identifier on the cluster path, and
    # the AWS-resolved Endpoint.Address on the RPG instance-only path.
    # The LLM cannot influence either key.
    if cluster_identifier:
        target_key = cluster_identifier
    else:
        # The AWS-resolved instance host. Never the RDS Proxy endpoint.
        target_key = db_endpoint

    per_target_secret_arn = configured_secret_arns.get(target_key, '')
    effective_secret_arn = (
        per_target_secret_arn or configured_default_secret_arn or metadata_secret_arn or ''
    )

    # Whether a secret is mandatory depends on the connection method.
    # RDS_API and PG_WIRE_PROTOCOL need a password from Secrets Manager.
    # PG_WIRE_IAM_PROTOCOL does not — it uses an IAM auth token; only the
    # username matters, and it can come from the secret OR from the
    # cluster's MasterUsername metadata.
    if connection_method in (ConnectionMethod.RDS_API, ConnectionMethod.PG_WIRE_PROTOCOL):
        if not effective_secret_arn:
            raise ValueError(
                f'Connection method {connection_method} requires a Secrets '
                f'Manager ARN. Start the MCP server with --secret_arn <arn>, '
                f'or point at a cluster/instance whose master user is managed '
                f'by Secrets Manager (ManageMasterUserPassword=True).'
            )

    # RDS Proxy detection, opt-in via --rds_proxy. Default 'off' keeps upgrades a
    # no-op: routing a connection through a proxy can turn a working direct
    # connection into an auth or network failure (unregistered secret, IAMAuth
    # mismatch, an rds-db:connect policy scoped to the instance, or a security
    # group that reaches the instance but not the proxy), so the operator has to
    # ask for it.
    # Per-call override wins over the startup default. The startup flag sets the
    # default rather than a ceiling: a caller going through connect_to_database
    # already chooses the connection method, endpoint and database, and the proxy
    # itself is discovered from the RDS APIs rather than supplied, so this cannot
    # redirect the connection to a host the caller names.
    # Validated, not just compared. --rds_proxy is guarded by argparse choices=;
    # this parameter has no such guard, so an unrecognized value would fail the
    # == RDS_PROXY_AUTO test below and silently connect directly -- indistinguishable
    # from "this target has no proxy". That is the wrong failure mode here in
    # particular: the parameter exists so a caller that is not the config file can
    # ask for proxy routing, and a model filling in an enum will produce 'AUTO' or
    # 'true' some of the time. Normalize case, then reject what cannot be honored.
    if rds_proxy is not None:
        effective_rds_proxy_mode = rds_proxy.strip().lower()
        if effective_rds_proxy_mode not in (RDS_PROXY_OFF, RDS_PROXY_AUTO):
            raise ValueError(
                f"rds_proxy must be '{RDS_PROXY_OFF}' or '{RDS_PROXY_AUTO}', got '{rds_proxy}'"
            )
    else:
        effective_rds_proxy_mode = configured_rds_proxy_mode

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
        f'enable_data_api:{enable_data_api}\n'
        f'cluster_arn:{cluster_arn}\n'
        f'effective_secret_arn:{effective_secret_arn}\n'
        f'metadata_master_username:{metadata_master_username}\n'
        f'db_endpoint:{db_endpoint}\n'
        f'connect_host:{connect_host}\n'
        f'connect_port:{connect_port}\n'
        f'proxy_endpoint:{proxy_endpoint}\n'
        f'port:{port}\n'
        f'region:{region}\n'
        f'readonly:{readonly_query}'
    )

    db_connection = None
    if connection_method == ConnectionMethod.PG_WIRE_IAM_PROTOCOL:
        # IAM auth uses a generated token as the password and only needs a
        # username. Resolution priority for the username:
        #   1. The operator-configured secret (when --secret_arn is set,
        #      we read 'username' from it). This lets the operator bind
        #      the MCP to a non-master role.
        #   2. The cluster/instance MasterUsername advertised by AWS.
        #      This is the only path that works for Aurora express
        #      clusters, which never have a Secrets Manager secret.
        if effective_secret_arn:
            iam_username, _ = get_credentials_from_secret(
                secret_arn=effective_secret_arn, region=region
            )
        elif metadata_master_username:
            iam_username = metadata_master_username
        else:
            raise ValueError(
                'IAM authentication requires a username. Either supply '
                '--secret_arn pointing at a secret with a "username" field, '
                'or use a cluster/instance whose MasterUsername is reported '
                'by AWS.'
            )

        db_connection = PsycopgPoolConnection(
            host=connect_host,
            port=connect_port,
            database=database,
            readonly=readonly_query,
            secret_arn='',
            db_user=iam_username,
            region=region,
            is_iam_auth=True,
            ca_bundle_path=configured_ca_bundle,
            sslmode=configured_sslmode,
        )

    elif connection_method == ConnectionMethod.RDS_API:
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
            port=connect_port,
            database=database,
            readonly=readonly_query,
            secret_arn=effective_secret_arn,
            db_user='',
            region=region,
            is_iam_auth=False,
            ca_bundle_path=configured_ca_bundle,
            sslmode=configured_sslmode,
        )

    if db_connection:
        # NOTE: the key here uses the AWS-resolved db_endpoint (overwritten
        # above) and omits port, so it is stored as the 5432 default. This is
        # NOT the same key callers reconstruct in get()/remove() from their
        # own (pre-resolution) db_endpoint/port. Do not rely on rebuilding this
        # key to evict a specific connection — use
        # db_connection_map.remove_connection(conn) instead. Tracked for a
        # broader key-normalization fix (see connection-map follow-up issue).
        #
        # It is, however, the *instance* endpoint even when the connection was
        # opened through an RDS Proxy — the proxy host lives in connect_host and
        # never reaches this key. Callers therefore look this connection up with
        # the same endpoint they passed in.
        db_connection_map.set(
            connection_method, cluster_identifier, db_endpoint, database, db_connection
        )
        # Record the proxy on the connection itself, so proxied-ness stays visible
        # on paths that don't re-run the lookup: the cache-hit early return above
        # and get_database_connection_info.
        db_connection.proxy_endpoint = proxy_endpoint

        response: Dict[str, Any] = {
            'connection_method': connection_method,
            'cluster_identifier': cluster_identifier,
            'db_endpoint': db_endpoint,
            'database': database,
            'port': port,
        }
        if proxy_endpoint:
            # Added only when a proxy is actually in use. Reported so the routing
            # is visible, but it is NOT the handle for this connection: subsequent
            # calls keep using db_endpoint. Omitted rather than null so its
            # presence alone answers "is this proxied?".
            response['proxy_endpoint'] = proxy_endpoint
        llm_response = json.dumps(response, indent=2, default=str)
        return (db_connection, llm_response)

    raise ValueError("Can't create connection because invalid input parameter combination")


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


def main():
    """Main entry point for the MCP server application.

    Runs the MCP server with CLI argument support for PostgreSQL connections.
    """
    global db_connection_map
    global readonly_query
    global configured_secret_arns
    global configured_default_secret_arn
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
    parser.add_argument('--port', type=int, default=5432, help='Database port (default: 5432)')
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
            'Optional Secrets Manager ARN override. May be repeated. Each '
            'value is either:\n'
            '  - "<cluster_identifier>=<arn>" — bind the ARN to a specific '
            'Aurora / RDS-multi-AZ-cluster (matched against the cluster '
            'identifier from --db_cluster_arn or the connect_to_database tool).\n'
            '  - "<instance_endpoint>=<arn>" — bind the ARN to a specific '
            'RDS instance endpoint hostname (matched against the AWS-resolved '
            'Endpoint.Address from describe_db_instances).\n'
            '  - "<arn>" without "=" — bare ARN used as the default for any '
            'target the operator did not pin explicitly (at most one allowed).\n'
            'When unspecified, the MCP server falls back to the cluster / '
            'instance MasterUserSecret advertised by AWS. Used by RDS_API and '
            'PG_WIRE_PROTOCOL connection methods, and by PG_WIRE_IAM_PROTOCOL '
            'to source the username (the password is a generated IAM auth token). '
            'The LLM cannot pick a secret ARN — it can only target a cluster or '
            'instance the operator has registered here.'
        ),
    )
    args = parser.parse_args()

    # Parse --secret_arn entries into the per-target map and the optional
    # default. Each --secret_arn value is either "key=arn" (per-target)
    # or a bare ARN (default).
    secret_arn_map: Dict[str, str] = {}
    default_secret_arn: Optional[str] = None
    for raw in args.secret_arn or []:
        if '=' in raw:
            key, _, arn = raw.partition('=')
            key = key.strip()
            arn = arn.strip()
            if not key or not arn:
                logger.error(
                    f'Invalid --secret_arn value {raw!r}: both key and ARN '
                    'must be non-empty when using key=arn syntax.'
                )
                sys.exit(2)
            if key in secret_arn_map:
                logger.error(
                    f'Duplicate --secret_arn key {key!r} (already mapped to '
                    f'{secret_arn_map[key]!r}).'
                )
                sys.exit(2)
            secret_arn_map[key] = arn
        else:
            arn = raw.strip()
            if not arn:
                continue
            if default_secret_arn is not None:
                logger.error(
                    'At most one bare --secret_arn (no "=" separator) is '
                    'allowed; got at least two default ARNs.'
                )
                sys.exit(2)
            default_secret_arn = arn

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
        f'secret_arn entries: {len(secret_arn_map)} per-target, '
        f'default={"set" if default_secret_arn else "unset"}\n'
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
    configured_default_secret_arn = default_secret_arn

    # Probe every configured ARN at startup so misconfiguration surfaces
    # before any query is attempted. The probe is skipped only when no
    # ARNs are configured at all — the cluster's managed secret will be
    # discovered (and validated) lazily on the first connection attempt.
    for target, arn in configured_secret_arns.items():
        try:
            validate_secret_arn_at_startup(arn, args.region)
        except SystemExit:
            logger.error(f'Configured --secret_arn entry for target {target!r} is unreadable.')
            raise
    if configured_default_secret_arn:
        try:
            validate_secret_arn_at_startup(configured_default_secret_arn, args.region)
        except SystemExit:
            logger.error('Configured default --secret_arn is unreadable.')
            raise

    try:
        if args.db_type:
            # Create the appropriate database connection based on the provided parameters
            db_connection: Optional[AbstractDBConnection] = None

            cluster_identifier = args.db_cluster_arn.split(':')[-1]
            db_connection, llm_response = internal_create_connection(
                region=args.region,
                database_type=DatabaseType[args.db_type],
                connection_method=ConnectionMethod[args.connection_method],
                cluster_identifier=cluster_identifier,
                db_endpoint=args.db_endpoint,
                port=args.port,
                database=args.database,
            )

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

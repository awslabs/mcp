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

"""Redshift MCP Server implementation."""

import os
import re
import sys
from awslabs.redshift_mcp_server.catalog import (
    discover_catalogs,
    discover_columns,
    discover_databases,
    discover_schemas,
    discover_tables,
)
from awslabs.redshift_mcp_server.clusters import discover_clusters, resolve_cluster
from awslabs.redshift_mcp_server.consts import (
    ACCESS_MODE_READ_WRITE,
    CLUSTER_TYPE_EXPRESS,
    EXPRESS_IDENTIFIER,
    LOG_LEVEL_DEFAULT,
)
from awslabs.redshift_mcp_server.models import (
    ClusterKey,
    QueryResult,
    RedshiftCatalog,
    RedshiftCluster,
    RedshiftColumn,
    RedshiftDatabase,
    RedshiftSchema,
    RedshiftTable,
    Target,
)
from awslabs.redshift_mcp_server.redshift import (
    execute_query,
    express_statement_database,
)
from awslabs.redshift_mcp_server.review.executor import review_cluster
from awslabs.redshift_mcp_server.review.models import ReviewResult
from awslabs.redshift_mcp_server.settings import (
    max_open_transactions_per_target,
    max_result_rows,
    resolve_access_mode,
    resolve_skip_write_confirmation,
    session_keepalive,
)
from awslabs.redshift_mcp_server.sql_guard import assert_executable, might_write
from botocore.exceptions import BotoCoreError, ClientError
from loguru import logger
from mcp.server.mcpserver import Context, Elicit, MCPServer, Resolve
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ClientCapabilities, ElicitationCapability, ToolAnnotations
from pathlib import Path
from pydantic import BaseModel, Field
from typing import Annotated, Any, Callable, Literal, NoReturn, TextIO, TypeVar


# Remove default handler and add custom configuration
logger.remove()


def _resolve_log_level() -> str:
    """Resolve the log level, falling back rather than refusing to start.

    Loguru rejects a level it does not know, and this runs at import, so a lowercase level or the
    empty string an MCP config template leaves behind otherwise takes the server down with a
    traceback and no tools. Every other setting falls back with a warning; so does this one,
    printed rather than logged, since it is configuring the logger it would warn through.

    Returns:
        A level loguru accepts.
    """
    # LOG_LEVEL is the documented variable; FASTMCP_LOG_LEVEL is an undocumented fallback kept so
    # existing configurations keep working.
    raw = os.environ.get('LOG_LEVEL') or os.environ.get('FASTMCP_LOG_LEVEL') or LOG_LEVEL_DEFAULT
    level = raw.strip().upper()

    try:
        logger.level(level)
    except ValueError:
        print(
            f'LOG_LEVEL={raw!r} is not a level loguru knows, using {LOG_LEVEL_DEFAULT}.',
            file=sys.stderr,
        )
        return LOG_LEVEL_DEFAULT

    return level


def _resolve_log_file() -> str | TextIO:
    """Resolve where to log, treating an empty value as unset.

    Read with a default instead, the empty string an MCP config template leaves behind reached
    loguru as a path, resolved to the working directory, and the IsADirectoryError took the whole
    server down at import - no tools, and an error naming a directory nobody had configured.

    Returns:
        The configured path, or stderr.
    """
    return os.environ.get('LOG_FILE') or sys.stderr


logger.add(_resolve_log_file(), level=_resolve_log_level())


# Resolved here, rather than on first use like the settings that carry their own accessor,
# because this point is past the logger.add above and so the warnings both resolvers raise
# reach LOG_FILE. Once is enough: neither setting can change while the server runs.
ACCESS_MODE = resolve_access_mode()
SKIP_WRITE_CONFIRMATION = resolve_skip_write_confirmation(ACCESS_MODE)


def _current_settings() -> str:
    """Report the settings this server resolved at startup.

    Listed in the instructions right after GUIDE_POINTER, since the caller cannot read the
    server's environment and would otherwise have to guess which branch of the prose naming
    these settings applies.

    Returns:
        A markdown section listing each setting and its resolved value.
    """
    settings = (
        f'- `ACCESS_MODE`: {ACCESS_MODE}\n'
        f'- `UNSAFE_SKIP_WRITE_CONFIRMATION`: {str(SKIP_WRITE_CONFIRMATION).lower()}\n'
        f'- `SESSION_KEEPALIVE`: {session_keepalive()} seconds\n'
        f'- `MAX_OPEN_TRANSACTIONS_PER_TARGET`: {max_open_transactions_per_target()}\n'
        f'- `MAX_RESULT_ROWS`: {max_result_rows()}\n'
    )

    if SKIP_WRITE_CONFIRMATION:
        settings += (
            '\nNo confirmation prompt reaches the user before a write runs, so the database '
            'user privileges are the only remaining control. Tell the user what a write will '
            'change and get their agreement yourself before submitting it.\n'
        )

    return f'\n## Current Settings\n\nFixed for the life of this server process:\n\n{settings}'


# First in the instructions and in every tool description but retrieve_skill_file's own, since a
# client may show the model only one of them: some never show the instructions, and some show a
# tool's description only once the model loads that tool.
GUIDE_POINTER = (
    'Once per conversation, before answering or acting on any Redshift request, call '
    'retrieve_skill_file with no argument and follow the guide it returns.'
)


mcp = MCPServer(
    'awslabs.redshift-mcp-server',
    # Some clients keep only the first 2,048 characters, so the pointer and the settings lead,
    # and the sections after them run from the costliest to lose to the cheapest.
    instructions=GUIDE_POINTER
    + '\n'
    + _current_settings()
    + """
## Cluster identifiers

A provisioned cluster and a serverless workgroup can share an identifier, and are separate
warehouses holding their own data. When the user names one that `list_clusters` shows under both
types, ask which they mean.

Amazon Redshift Serverless with Express Configuration (Express) is the third compute type. No AWS
API enumerates it, so `list_clusters` never shows it: address it with cluster_identifier
`Express`, that exact capitalization, and cluster_type `express`.

## Result size

Every tool that runs SQL refuses a result of more than `MAX_RESULT_ROWS` rows rather than
returning part of it. The limit counts rows, not bytes: wide rows within it can still make a
result of tens of megabytes, so name only the columns you need.

## Concurrency

Without a transaction parameter, each statement runs on its own connection: statements
against the same `cluster:database` run concurrently, including behind a long-running one. A
named transaction's statements share one connection and are serialized against each other, but
not against anything else.

## Credentials and region

The default AWS credentials chain, or the `AWS_PROFILE` profile when set, which then takes
precedence over keys in the environment. Region precedence is
`AWS_REGION`, then `AWS_DEFAULT_REGION`, then the profile's own region.

Report AWS client errors in full — they name the misconfiguration. For a region error point
at `AWS_REGION`, `AWS_DEFAULT_REGION` or the profile; for a credentials error, at the
credentials setup and its permissions.

## Setup and prerequisites

The package README covers setup and the IAM and Lake Formation permissions a caller needs. Send a
caller there for a prerequisite.
""",
    dependencies=['boto3', 'loguru', 'pydantic', 'sqlglot'],
)


# One type, and one description each for the identifier and the type, for every tool that takes a
# cluster, so they cannot drift apart. The Express values are spelled out in them because a field
# description is what the tool schema carries.
_ClusterType = Literal['provisioned', 'serverless', 'express']
_CLUSTER_TYPE_DESCRIPTION = (
    f'The type list_clusters reports for the cluster, or `{CLUSTER_TYPE_EXPRESS}` for Express.'
)
_CLUSTER_IDENTIFIER_DESCRIPTION = (
    f'A cluster identifier from the list_clusters tool, or `{EXPRESS_IDENTIFIER}`, that exact '
    'capitalization, for Express.'
)

# The Express sentence of the three listing tools' database argument, kept in one place.
_EXPRESS_DATABASE_ARGUMENT = (
    'For an Express target, which connects to `dev`, a database as list_databases names '
    'it: `awsdatacatalog`, `<producer database>@<RMS catalog>` or `<bucket>@s3tablescatalog`.'
)


def _read_only_annotations(title: str, open_world: bool = True) -> ToolAnnotations:
    """Return read-only tool annotations; open_world means it reads the caller's AWS account."""
    return ToolAnnotations(
        title=title,
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=open_world,
    )


_Tool = TypeVar('_Tool', bound=Callable[..., Any])


def _guided(fn: _Tool) -> _Tool:
    """Put GUIDE_POINTER first in a tool's description, which the SDK reads from `__doc__`."""
    fn.__doc__ = f'{GUIDE_POINTER}\n\n{fn.__doc__}'
    return fn


class ConfirmWrite(BaseModel):
    """Response schema for the read-write confirmation prompt."""

    confirmed: bool = Field(
        description='True to execute the statement, false to abandon it.',
    )


def _statement_database(cluster_type: str, database_name: str) -> str:
    """Name the database a statement runs in, for its transaction key, cap and prompt.

    On Express it is the one `express_statement_database` names; elsewhere, the caller's.
    """
    if cluster_type == CLUSTER_TYPE_EXPRESS:
        return express_statement_database(database_name)
    return database_name


def _write_confirmation(
    ctx: Context,
    cluster_identifier: str,
    cluster_type: str,
    database_name: str,
    sql: str | None,
    begin_transaction: str | None = None,
    in_transaction: str | None = None,
    commit_transaction: str | None = None,
    rollback_transaction: str | None = None,
) -> ConfirmWrite | Elicit[ConfirmWrite]:
    """Resolve the caller's approval for one statement.

    Returning `Elicit` asks the client. The framework runs the round trip on whichever
    shape the negotiated protocol requires and aborts the call on decline or cancel.
    Returning a value asks nothing, which is the case for read-only mode, the
    confirmation opt-out, a call carrying no statement, and recognized reads.

    Args:
        ctx: The tool call context, used to check what the client can do.
        cluster_identifier: The target cluster, named in the prompt.
        cluster_type: The target cluster's type, named in the prompt.
        database_name: The database the caller named; the prompt names the one
            `_statement_database` resolves it to.
        sql: The statement awaiting approval, or None when the call carries none.
        begin_transaction: Name of a transaction being opened, if any.
        in_transaction: Name of a transaction being added to, if any.
        commit_transaction: Name of a transaction being committed, if any.
        rollback_transaction: Name of a transaction being rolled back, if any.

    A decline or cancel is not observable here: the framework aborts the call after this
    returns, so only the request to ask is logged, not its answer.

    Returns:
        A standing approval when no confirmation is required, else a request to ask.

    Raises:
        ToolError: If the SQL is rejected by the guard, or the client cannot be asked.
    """
    if ACCESS_MODE != ACCESS_MODE_READ_WRITE or SKIP_WRITE_CONFIRMATION:
        return ConfirmWrite(confirmed=True)

    if sql is None:
        # Nothing of the caller's runs: the call opens or closes a transaction, whose writes are
        # each confirmed when submitted, or the tool body refuses it.
        return ConfirmWrite(confirmed=True)

    # Reject before asking, so a statement that cannot run never raises a prompt. Only
    # this server's read-only protection is off here; the mode is read-write by this point.
    assert_executable(
        sql,
        enforce_read_only=False,
        in_transaction=bool(
            begin_transaction or in_transaction or commit_transaction or rollback_transaction
        ),
    )

    # Every write is asked about, including one the batch-denied compatibility path is about to
    # refuse anyway. Skipping the prompt for those read the denial here and acted on it in the
    # tool body, and the re-probe window can fall between the two: latched when this ran, spent
    # by the time the body probed, and the write went through unasked. One pointless prompt in a
    # configuration where every write is refused is the cheaper side of that trade.
    if not might_write(sql):
        return ConfirmWrite(confirmed=True)

    # From the arguments the tool body resolves, so it names the warehouse the statement reaches.
    target = Target(
        ClusterKey(cluster_identifier, cluster_type),
        _statement_database(cluster_type, database_name),
    )

    # Checked here, rather than leaving it to the framework, so the error names the
    # setting that lets the operator proceed.
    if not ctx.session.check_client_capability(
        ClientCapabilities(elicitation=ElicitationCapability())
    ):
        logger.warning(f'Refused a write on {target}: the client cannot be asked to confirm it.')
        raise ToolError(
            'This MCP client cannot prompt for confirmation, so the statement was not '
            'run. Use a client that supports elicitation, or set '
            'UNSAFE_SKIP_WRITE_CONFIRMATION=true to execute writes unconfirmed.'
        )

    # Logged each time this runs, which depends on the protocol. Before the 2026-07-28 revision the
    # SDK elicits inside the call and runs this once. From it on, the SDK runs this again after the
    # answer, so the pair brackets the round trip and the gap is how long the caller took to
    # decide. Worded as a requirement rather than an act, since only the first of a pair asks.
    logger.info(f'Write on {target} requires confirmation')

    # What the caller is agreeing to differs by action, and the difference is what they are
    # deciding. A statement submitted with commit_transaction is committed by the same call,
    # and one submitted with rollback_transaction is discarded by it, so neither is pending.
    if commit_transaction is not None:
        consequence = (
            f'It runs inside transaction {commit_transaction!r} and commits it, so it is final '
            f'and cannot be rolled back.'
        )
    elif rollback_transaction is not None:
        # Scoped to the database deliberately. A rollback discards what the transaction wrote
        # there, and reaches nothing outside it: UNLOAD has already written to S3 by then, and
        # with CLEANPATH has already deleted what was there.
        consequence = (
            f'It runs inside transaction {rollback_transaction!r} and then rolls it back, so '
            f'any change it makes in the database is discarded. Anything it does outside the '
            f'database, such as writing to S3, is not.'
        )
    elif begin_transaction or in_transaction:
        transaction = begin_transaction or in_transaction
        consequence = (
            f'It runs inside transaction {transaction!r}, so any change it makes in the '
            f'database is not final until you commit. Anything it does outside the database, '
            f'such as writing to S3, is final as soon as it runs.'
        )
    else:
        consequence = 'It runs with autocommit and cannot be rolled back.'

    return Elicit(
        message=(f'Execute this statement against {target}? {consequence}\n\n{sql}'),
        schema=ConfirmWrite,
    )


def _execute_query_annotations(access_mode: str) -> ToolAnnotations:
    """Return execute_query annotations matching the configured access mode.

    In read-write mode the tool can modify and delete data, so the hints must say so
    rather than advertise the read-only guarantee the server no longer enforces.

    Args:
        access_mode: The resolved access mode, one of `ACCESS_MODES`.

    Returns:
        Annotations describing execute_query under the configured mode.
    """
    if access_mode != ACCESS_MODE_READ_WRITE:
        return _read_only_annotations('Execute read-only Redshift query')

    return ToolAnnotations(
        title='Execute read-write Redshift query',
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=True,
    )


def _tool_failed(tool: str, error: Exception) -> NoReturn:
    """Log a failed tool call and raise what the caller needs to see.

    The SDK withholds the text of anything that is not a `ToolError`, so an AWS error would
    otherwise reach the caller as a bare "Error executing tool ..." with nothing to act on.

    Every tool routes its failures here, and this logs each at ERROR; some layers below log their
    own at ERROR too. Note for whoever ships this log elsewhere: an engine error carries the
    offending value, column or relation from the statement, so an ERROR line can quote statement
    content that `LOG_LEVEL` otherwise keeps at DEBUG.

    A `ClientError` is AWS reporting a condition the caller can usually resolve: a paused or
    resuming cluster, an endpoint not yet available, throttling, expired credentials, a missing
    grant. Its message is theirs to read. A `BotoCoreError` is the SDK's own failure - no region,
    no credentials, an unknown profile, a connection that could not be made or timed out - and
    its text is what the operator needs to act on, so it is useless withheld. Anything
    else is a defect in this server, whose text would tell them nothing useful, so it stays
    withheld.

    Args:
        tool: Name of the tool that failed, for the log.
        error: What it failed with.

    Raises:
        ToolError: If AWS reported the failure.
        Exception: The original error otherwise, for the SDK to report as a crash.
    """
    logger.error(f'Error in {tool}: {error}')

    # `raise error` (and `raise ... from error`) leaves this frame on the exception's
    # traceback, and the frame's `error` local holds that same exception. The cycle keeps
    # every earlier frame alive, including `_read_result` with the page it parsed, until a
    # generation-2 collection. Dropping the local in `finally` breaks it so refcounting
    # can free the result as soon as the caller drops the error.
    try:
        if isinstance(error, (ClientError, BotoCoreError)):
            raise ToolError(str(error)) from error

        raise error
    finally:
        del error


# Kiro IDE cuts a tool result of more than 30,000 chars down to its two ends, so each file is
# served in chunks of this many chars.
_CHUNK_CHARS = 25_000


def _chunks(text: str) -> list[str]:
    """Split `text` into consecutive chunks of `_CHUNK_CHARS` chars."""
    return [text[at : at + _CHUNK_CHARS] for at in range(0, len(text), _CHUNK_CHARS)]


# The guide is SKILL.md without its frontmatter, which addresses skill loaders, not the model.
# Read once, at import; the unpacking fails the import if SKILL.md has no frontmatter block.
_SKILL_DIR = Path(__file__).parent / 'skills' / 'redshift-guide'
_, _guide = re.split(
    r'\A---\n.*?\n---\n',
    (_SKILL_DIR / 'SKILL.md').read_text(encoding='utf-8'),
    maxsplit=1,
    flags=re.DOTALL,
)
_GUIDE = _chunks(_guide)

# Keyed by the path the guide cites each file by, sorted. A lookup reaches only these.
_REFERENCES = {
    f'references/{path.name}': _chunks(path.read_text(encoding='utf-8'))
    for path in sorted((_SKILL_DIR / 'references').glob('*.md'))
}

_SKILL_USAGE = (
    'Once per conversation, before answering or acting on any Redshift request, call this tool '
    'with no argument. The text it returns is the Redshift guide, and applies to every request '
    'to this server. The guide cites reference files as `references/<file>.md`; when it says to '
    'load one, call this tool with `file` set to that path, exactly as cited. To load a file of '
    'more than one chunk, request all its chunks in parallel: '
    + ', '.join(
        f'`{file}` ({len(chunks)} chunks)'
        for file, chunks in _REFERENCES.items()
        if len(chunks) > 1
    )
    + '. Call it again with no argument only if the guide is no longer in the conversation.'
)


@mcp.tool(
    name='retrieve_skill_file',
    description=_SKILL_USAGE,
    annotations=_read_only_annotations('Retrieve Redshift guide', open_world=False),
    # Without this a str return also goes out as structured content, so each file crosses twice.
    structured_output=False,
)
async def retrieve_skill_file_tool(
    file: Annotated[
        str | None,
        Field(
            description=(
                "A reference file's path, exactly as the guide cites it, such as "
                '`references/<file>.md`. Omit for the guide itself.'
            )
        ),
    ] = None,
    chunk: Annotated[int, Field(ge=1, description='The chunk to return, from 1.')] = 1,
) -> str:
    """Return chunk `chunk` of the guide, or of the reference file at the path `file` names.

    Clients get `_SKILL_USAGE` as this tool's description.

    Raises:
        ToolError: If `file` is not the path of a file under `references/`, or the file has no
            chunk `chunk`.
    """
    chunks = _GUIDE if file is None else _REFERENCES.get(file)
    if chunks is None:
        raise ToolError(
            f'Skill file not found: {file!r}. Available files: {", ".join(_REFERENCES)}'
        )

    name = file or 'SKILL.md'
    if chunk > len(chunks):
        raise ToolError(f'Chunk {chunk} not found: {name} ends at chunk {len(chunks)}.')

    logger.info(f'Serving skill file {name} chunk {chunk} of {len(chunks)}')
    text = chunks[chunk - 1]
    if chunk < len(chunks):
        text += f'\n\n[Continued in chunk {chunk + 1} of {len(chunks)}.]'
    return text


@mcp.tool(
    name='list_clusters',
    annotations=_read_only_annotations('List Redshift clusters and workgroups'),
)
@_guided
async def list_clusters_tool(ctx: Context) -> list[RedshiftCluster]:
    """List Redshift clusters and serverless workgroups.

    Returns one entry per cluster: identifier, type (provisioned or serverless), status,
    database_name, endpoint, port, vpc_id, node_type, number_of_nodes, creation_time,
    master_username, publicly_accessible, encrypted and tags.

    Amazon Redshift Serverless with Express Configuration (Express) is the third supported compute
    type, alongside provisioned clusters and serverless workgroups. It is activated once per
    account and Region; where it is not, a call to it fails saying Express is not supported.

    Show Express in every cluster listing you present to the caller — first where that listing
    carries other entries, alone where it carries none — named Express, with type express.

    Only a cluster whose status is 'available' can be queried, and its identifier and type are
    what every tool that runs SQL takes as its first two arguments.

    Requires redshift:DescribeClusters and redshift-serverless:ListWorkgroups. Whichever of
    provisioned or serverless discovery is denied is skipped, so a partial list is normal; both
    denied is an error, and so is one denied with nothing found of the other type, since an empty
    list would otherwise read as an account with no clusters at all.

    A serverless workgroup's tags additionally need redshift-serverless:ListTagsForResource, which
    is optional: without it a workgroup is reported untagged.
    """
    try:
        logger.info('Discovering Redshift clusters and serverless workgroups')
        denied: set[str] = set()
        clusters = await discover_clusters(denied_sink=denied)

        # An empty list is the one partial answer that reads as a complete one: nothing here says
        # a half was skipped, so a caller who got `[]` while a listing was denied was told the
        # account holds no Redshift clusters. A list with something in it carries no such claim,
        # and this tool's contract already says it may be partial.
        if denied and not clusters:
            raise ToolError(
                f'Listing {" and ".join(sorted(denied))} clusters was denied and nothing was '
                f'found of the type that could be listed, so this cannot tell an account with no '
                f'clusters from one whose clusters it may not list. Grant the listing permission '
                f'to settle which it is.'
            )

        logger.info(f'Successfully retrieved {len(clusters)} clusters')
        return clusters

    except Exception as e:
        _tool_failed('list_clusters_tool', e)


# Provisioned clusters and Serverless workgroups answer SHOW CATALOGS and SHOW DATABASES FROM
# CATALOG with `ERROR: Syntax not supported.`, so both catalog listings refuse those targets
# before any AWS call and name the listing that works there.
_CATALOGS_EXPRESS_ONLY = (
    'list_catalogs works on Express only. On a provisioned cluster or Serverless workgroup, call '
    'list_databases without database_catalog_name: it lists the catalogs the target mounts as '
    'databases.'
)
_CATALOG_DATABASES_EXPRESS_ONLY = (
    'database_catalog_name works on Express only. On a provisioned cluster or Serverless '
    "workgroup, omit it: list_databases then lists the target's own databases, the catalogs it "
    'mounts included.'
)


@mcp.tool(
    name='list_catalogs',
    annotations=_read_only_annotations('List Redshift catalogs'),
)
@_guided
async def list_catalogs_tool(
    ctx: Context,
    cluster_identifier: str = Field(..., description=_CLUSTER_IDENTIFIER_DESCRIPTION),
    cluster_type: _ClusterType = Field(..., description=_CLUSTER_TYPE_DESCRIPTION),
    database_name: str = Field(
        'dev',
        description='Ignored: an Express target connects to "dev".',
    ),
) -> list[RedshiftCatalog]:
    """List the catalogs an Express target reaches.

    A provisioned cluster or Serverless workgroup is refused; list_databases lists the catalogs
    it mounts as databases.

    Returns catalog_name, catalog_type and catalog_id.

    A returned catalog name is the parent-catalog component of the first segment of a three-part
    name — `"<database>@<parent catalog>"` for a Redshift Managed Storage or S3 Tables catalog.
    A catalog that reads correctly by explicit three-part name can be absent from a
    list_databases result taken without the catalog argument, so this listing is the in-server
    route to a name that result omits: pass a catalog_name to list_databases as
    database_catalog_name to list that catalog's child databases.

    catalog_type can echo the catalog's Glue connection name rather than its connection type, so
    it may disagree with the connection type the same catalog reports in Glue.

    Requires redshift-data:BatchExecuteStatement, redshift-data:DescribeStatement and
    redshift-data:GetStatementResult.
    """
    try:
        if cluster_type != CLUSTER_TYPE_EXPRESS:
            raise ToolError(_CATALOGS_EXPRESS_ONLY)
        logger.info(f'Discovering catalogs on cluster: {cluster_identifier}')
        catalogs = await discover_catalogs(
            cluster_identifier=cluster_identifier,
            database_name=database_name,
            cluster_type=cluster_type,
        )

        logger.info(
            f'Successfully retrieved {len(catalogs)} catalogs from cluster {cluster_identifier}'
        )
        return catalogs

    except Exception as e:
        _tool_failed('list_catalogs_tool', e)


@mcp.tool(
    name='list_databases',
    annotations=_read_only_annotations('List Redshift databases'),
)
@_guided
async def list_databases_tool(
    ctx: Context,
    cluster_identifier: str = Field(..., description=_CLUSTER_IDENTIFIER_DESCRIPTION),
    cluster_type: _ClusterType = Field(..., description=_CLUSTER_TYPE_DESCRIPTION),
    database_name: str = Field(
        'dev',
        description=(
            'The database to connect to for metadata discovery. Defaults to "dev". An Express '
            'target ignores this value.'
        ),
    ),
    database_catalog_name: Annotated[
        str | None,
        Field(
            description=(
                'Express only: a catalog name from the list_catalogs tool. Given, the result '
                "covers that catalog's child databases; omitted, the result covers the target's "
                'own databases.'
            )
        ),
    ] = None,
) -> list[RedshiftDatabase]:
    """List the databases in a cluster, or in one catalog an Express target reaches.

    ## Express Targets

    An Express target returns `awsdatacatalog`, the remote databases it reaches, typed 'auto
    mounted catalog', and the local database `dev`, which holds no user objects, so a two-part
    name reaches nothing useful. Everything queryable is remote and takes a three-part name, in
    one of three forms — placeholders below, browse with list_catalogs, list_schemas, and
    list_tables to find an account's own:

    - Redshift warehouse namespaces and clusters consumed as datashares (Redshift Managed Storage):
      `"<producer database>@<RMS catalog>"."<schema>"."<table>"`.
    - Glue Data Catalog databases: `"awsdatacatalog"."<glue database>"."<table>"`.
    - S3 Tables: `"<bucket>@s3tablescatalog"."<namespace>"."<table>"`.

    ## Result

    Returns database_name, database_owner, database_type, database_acl, parameters,
    database_isolation_level, database_id and catalog_name. Without database_catalog_name the
    result covers the cluster's own databases and leaves database_id and catalog_name unset. With
    it, on Express only, the result covers that catalog's child databases and carries only
    database_name, database_type, database_id and catalog_name, with database_name suffixed
    `@<parent catalog>`, which is the first segment of a three-part name. A field left unset does
    not apply to that listing, rather than being missing data.

    database_type is 'local' for a database on the cluster itself, 'shared' for one from a
    datashare, or 'auto mounted catalog' for one Redshift mounted from an external catalog such
    as AWS Glue. An auto-mounted catalog is listed here but, except on Express, cannot be
    explored further, since Redshift refuses to connect to it.

    A 'shared' database comes from a datashare, and appears only if the connecting
    principal has been granted access to the consumer database (GRANT USAGE ON DATABASE
    <db> TO <principal>) — so a datashare can exist without being listed here.

    Requires redshift-data:BatchExecuteStatement, redshift-data:DescribeStatement and
    redshift-data:GetStatementResult, plus the discovery actions list_clusters names: the
    cluster identifier is resolved through the same discovery, so a policy with only the
    redshift-data actions fails this call before it reaches the cluster. Express is resolved
    without discovery, so it needs none of the discovery actions.
    """
    try:
        if database_catalog_name is not None and cluster_type != CLUSTER_TYPE_EXPRESS:
            raise ToolError(_CATALOG_DATABASES_EXPRESS_ONLY)
        logger.info(f'Discovering databases on cluster: {cluster_identifier}')
        databases = await discover_databases(
            cluster_identifier=cluster_identifier,
            database_name=database_name,
            database_catalog_name=database_catalog_name,
            cluster_type=cluster_type,
        )

        logger.info(
            f'Successfully retrieved {len(databases)} databases from cluster {cluster_identifier}'
        )
        return databases

    except Exception as e:
        _tool_failed('list_databases_tool', e)


@mcp.tool(
    name='list_schemas',
    annotations=_read_only_annotations('List Redshift schemas'),
)
@_guided
async def list_schemas_tool(
    ctx: Context,
    cluster_identifier: str = Field(..., description=_CLUSTER_IDENTIFIER_DESCRIPTION),
    cluster_type: _ClusterType = Field(..., description=_CLUSTER_TYPE_DESCRIPTION),
    schema_database_name: str = Field(
        ...,
        description=(
            'The database name to list schemas for. Also the database connected to. Must be a '
            'valid database name from the list_databases tool. ' + _EXPRESS_DATABASE_ARGUMENT
        ),
    ),
) -> list[RedshiftSchema]:
    """List the schemas in a database.

    Returns database_name, schema_name, schema_owner, schema_type (local, external or
    shared), schema_acl, source_database and schema_option.

    An 'external' schema points at S3 or another database. A 'shared' schema comes from a
    datashare and appears only if the principal has been granted access to the consumer
    database. Except on Express, a database auto-mounted from a Glue Data Catalog cannot be
    explored: Redshift refuses to connect to it, so this tool fails on one even though
    list_databases lists it.

    ## Express Targets

    Pass schema_database_name as list_databases names the database: `awsdatacatalog`,
    `<producer database>@<RMS catalog>` or `<bucket>@s3tablescatalog`. A parent catalog name,
    such as `s3tablescatalog` or an RMS catalog, returns no schemas and no error.

    Requires redshift-data:BatchExecuteStatement, redshift-data:DescribeStatement and
    redshift-data:GetStatementResult, plus the discovery actions list_clusters names: the
    cluster identifier is resolved through the same discovery, so a policy with only the
    redshift-data actions fails this call before it reaches the cluster. Express is resolved
    without discovery, so it needs none of the discovery actions.
    """
    try:
        logger.info(
            f'Discovering schemas in database {schema_database_name} on cluster {cluster_identifier}'
        )
        schemas = await discover_schemas(
            cluster_identifier=cluster_identifier,
            schema_database_name=schema_database_name,
            cluster_type=cluster_type,
        )

        logger.info(
            f'Successfully retrieved {len(schemas)} schemas from database {schema_database_name} on cluster {cluster_identifier}'
        )
        return schemas

    except Exception as e:
        _tool_failed('list_schemas_tool', e)


@mcp.tool(
    name='list_tables',
    annotations=_read_only_annotations('List Redshift tables'),
)
@_guided
async def list_tables_tool(
    ctx: Context,
    cluster_identifier: str = Field(..., description=_CLUSTER_IDENTIFIER_DESCRIPTION),
    cluster_type: _ClusterType = Field(..., description=_CLUSTER_TYPE_DESCRIPTION),
    table_database_name: str = Field(
        ...,
        description=(
            'The database name to list tables for. Also the database connected to. Must be a '
            'valid database name from the list_databases tool. ' + _EXPRESS_DATABASE_ARGUMENT
        ),
    ),
    table_schema_name: str = Field(
        ...,
        description='The schema name to list tables for. Must be a valid schema name from the list_schemas tool.',
    ),
) -> list[RedshiftTable]:
    """List the tables in a schema.

    Returns database_name, schema_name, table_name, table_acl, table_type, table_subtype and
    remarks. table_type is TABLE, VIEW or EXTERNAL TABLE, and table_subtype is DATA CATALOG
    TABLE or REGULAR TABLE.

    An unknown schema returns an empty list rather than an error.

    Requires redshift-data:BatchExecuteStatement, redshift-data:DescribeStatement and
    redshift-data:GetStatementResult, plus the discovery actions list_clusters names: the
    cluster identifier is resolved through the same discovery, so a policy with only the
    redshift-data actions fails this call before it reaches the cluster. Express is resolved
    without discovery, so it needs none of the discovery actions.
    """
    try:
        logger.info(
            f'Discovering tables in schema {table_schema_name} in database {table_database_name} on cluster {cluster_identifier}'
        )
        tables = await discover_tables(
            cluster_identifier=cluster_identifier,
            table_database_name=table_database_name,
            table_schema_name=table_schema_name,
            cluster_type=cluster_type,
        )

        logger.info(
            f'Successfully retrieved {len(tables)} tables from schema {table_schema_name} in database {table_database_name} on cluster {cluster_identifier}'
        )
        return tables

    except Exception as e:
        _tool_failed('list_tables_tool', e)


@mcp.tool(
    name='list_columns',
    annotations=_read_only_annotations('List Redshift columns'),
)
@_guided
async def list_columns_tool(
    ctx: Context,
    cluster_identifier: str = Field(..., description=_CLUSTER_IDENTIFIER_DESCRIPTION),
    cluster_type: _ClusterType = Field(..., description=_CLUSTER_TYPE_DESCRIPTION),
    column_database_name: str = Field(
        ...,
        description=(
            'The database name to list columns for. Also the database connected to. Must be a '
            'valid database name from the list_databases tool. ' + _EXPRESS_DATABASE_ARGUMENT
        ),
    ),
    column_schema_name: str = Field(
        ...,
        description='The schema name to list columns for. Must be a valid schema name from the list_schemas tool.',
    ),
    column_table_name: str = Field(
        ...,
        description='The table name to list columns for. Must be a valid table name from the list_tables tool.',
    ),
) -> list[RedshiftColumn]:
    """List the columns in a table.

    Returns database_name, schema_name, table_name, column_name, ordinal_position,
    column_default, is_nullable, data_type, character_maximum_length, numeric_precision,
    numeric_scale and remarks.

    An unknown table returns an empty list rather than an error.

    Requires redshift-data:BatchExecuteStatement, redshift-data:DescribeStatement and
    redshift-data:GetStatementResult, plus the discovery actions list_clusters names: the
    cluster identifier is resolved through the same discovery, so a policy with only the
    redshift-data actions fails this call before it reaches the cluster. Express is resolved
    without discovery, so it needs none of the discovery actions.
    """
    try:
        logger.info(
            f'Discovering columns in table {column_table_name} in schema {column_schema_name} in database {column_database_name} on cluster {cluster_identifier}'
        )
        columns = await discover_columns(
            cluster_identifier=cluster_identifier,
            column_database_name=column_database_name,
            column_schema_name=column_schema_name,
            column_table_name=column_table_name,
            cluster_type=cluster_type,
        )

        logger.info(
            f'Successfully retrieved {len(columns)} columns from table {column_table_name} in schema {column_schema_name} in database {column_database_name} on cluster {cluster_identifier}'
        )
        return columns

    except Exception as e:
        _tool_failed('list_columns_tool', e)


@mcp.tool(
    name='execute_query',
    annotations=_execute_query_annotations(ACCESS_MODE),
)
@_guided
async def execute_query_tool(
    ctx: Context,
    confirmation: Annotated[ConfirmWrite, Resolve(_write_confirmation)],
    cluster_identifier: str = Field(..., description=_CLUSTER_IDENTIFIER_DESCRIPTION),
    cluster_type: _ClusterType = Field(..., description=_CLUSTER_TYPE_DESCRIPTION),
    database_name: str = Field(
        ...,
        description=(
            'The database name to execute the query against. Must be a valid database name from '
            'the list_databases tool. On an Express target, a name containing `@`, exactly as '
            'list_databases names it, is the database the statement runs in, so two-part names '
            'resolve inside it; any other name runs it in `dev`, where tables take three-part '
            'names. In a read-write transaction that inserts into, updates or deletes from a '
            'temporary table, pass `dev` and use three-part names: Express fails those statements '
            'in an external database.'
        ),
    ),
    sql: Annotated[
        str | None,
        Field(
            description=(
                'The SQL statement to execute. Must be a single SQL statement. Whether writes '
                'are permitted is fixed by the server configuration, not by this call. '
                'Required on its own and with in_transaction; optional with the other three.'
            )
        ),
    ] = None,
    begin_transaction: Annotated[
        str | None,
        Field(
            description=(
                'Open a transaction under this name and run sql inside it, if given. The name '
                'is yours to choose and to reuse on later calls. Fails if it is already open.'
            )
        ),
    ] = None,
    in_transaction: Annotated[
        str | None,
        Field(description='Run sql inside the transaction already open under this name.'),
    ] = None,
    commit_transaction: Annotated[
        str | None,
        Field(description='Run sql, if given, then commit the transaction open under this name.'),
    ] = None,
    rollback_transaction: Annotated[
        str | None,
        Field(
            description='Run sql, if given, then roll back the transaction open under this name.'
        ),
    ] = None,
) -> QueryResult:
    """Execute one SQL statement against a Redshift cluster, serverless workgroup or Express.

    Returns columns (names), rows, row_count and query_id. Values are typed as the Data API
    returns them: SMALLINT, INTEGER and BIGINT as integers, REAL and DOUBLE PRECISION as floats,
    booleans as booleans, NULL as null, VARBYTE, GEOMETRY and GEOGRAPHY as base64 text, and
    everything else as a string, including VARCHAR, DECIMAL, dates, times, timestamps and SUPER.

    A result set is read to its end however many pages the service splits it into, so `row_count`
    is the whole result and there is no second call that continues one. A result of more than
    MAX_RESULT_ROWS rows, listed under Current Settings in the instructions, is refused rather
    than cut short, so add a LIMIT or an aggregate to a query that may match more.

    ## Execution Mode

    Fixed at server startup by the ACCESS_MODE environment variable, not per call. This
    server's resolved settings are listed under Current Settings in its instructions.

    - Read-only (default): the statement runs inside `BEGIN READ ONLY ... ROLLBACK`, so
      nothing is persisted, and statement types the transaction cannot neutralize
      (`UNLOAD`, `GRANT`, `REVOKE`, `TRUNCATE`, `VACUUM`, `ANALYZE`, `COMMENT`, `CALL`,
      `CANCEL`, `SET`, `RESET`, `PREPARE`, `EXECUTE`, `DECLARE`, `FETCH`, and calls to
      `set_config`, `pg_cancel_backend`, `pg_terminate_backend`, `change_query_priority`,
      `change_session_priority` and `change_user_priority`) are rejected before execution.
    - Read-write (`ACCESS_MODE=read-write`): the statement runs directly with autocommit
      and can create, modify and delete data and objects. Outside a transaction there is
      no rollback and nothing to undo.

    Transaction control is refused in both modes: `BEGIN`, `START`, `COMMIT`, `END`,
    `ROLLBACK` and `ABORT` belong to the transaction parameters below, not to `sql`. A
    statement that moved a boundary itself would leave this server and the engine
    disagreeing about what is open. `TRUNCATE` and `CALL` are refused inside a named
    transaction for the same reason, since each can commit and cannot then be rolled back;
    outside one, both run normally in read-write mode.

    In read-write mode a statement that may write is confirmed by the caller before it runs,
    while a recognized read runs unconfirmed. Confirmation is skipped entirely when the
    operator set `UNSAFE_SKIP_WRITE_CONFIRMATION=true`. A client that cannot prompt is
    refused rather than executed unconfirmed. Closing a transaction is not itself a write,
    so `commit_transaction` or `rollback_transaction` alone asks nothing.

    Both modes accept a single statement only; multi-statement submissions are rejected.

    ## Transactions

    Session state needs one: in read-write mode, a temporary table or a `SET` made outside a
    transaction is gone by the next call, though the statement that made it reports success.
    Read-only mode refuses `SET` in or out of a transaction.

    Name a transaction to keep it open across calls:

        begin_transaction='load' with the first statement, or on its own
        in_transaction='load' for each statement after that
        commit_transaction='load' or rollback_transaction='load' to end it

    At most one of the four per call. `sql` is required standalone and with `in_transaction`,
    and optional with the other three.

    Both modes support this. A read-only transaction gives several statements one consistent
    snapshot and ends in ROLLBACK, commit_transaction included; a read-write one makes them succeed
    or fail together. Writes inside it are still confirmed one at a time, and a declined write
    leaves it open.

    A transaction is bound to this server process and to the cluster and database it was
    opened against, so the same name against a different pair is a different transaction and
    each call has to carry the pair its own transaction was opened on. A statement that fails
    inside one aborts it: it is rolled back and its name dropped, so the next call reports it as
    unknown rather than letting you commit nothing and call it done. A statement refused before
    it is sent - by the SQL guard, the confirmation step, a malformed call, or a cluster that does
    not resolve - leaves the transaction as it was. One sent with in_transaction that ran and
    whose result could not be read leaves it open and yours to commit or roll back, and the error
    says so. A commit_transaction that fails once sent always ends the transaction. In read-write
    mode its error says whether the COMMIT stands, may have applied, or was discarded; in
    read-only mode the transaction is discarded, however the call failed. Redshift ends one left
    idle for SESSION_KEEPALIVE seconds, and MAX_OPEN_TRANSACTIONS_PER_TARGET caps how many may be
    open at once against one cluster and database.

    Open and close a transaction in the same stretch of work, because while open it holds a
    Redshift connection and can block other writers on the tables it touched. Decide the
    statements it groups first, then run them with nothing in between: no waiting on the
    user, no waiting on another system, no exploring, no working out what to do next. If the
    user asks for one to be held open across any of that, tell them first that it stays open
    until they close it and may block other writers, then get their agreement.

    ## Security

    Avoid building SQL from untrusted input. The database user's privileges are the real
    boundary, so grant only what the workload needs.

    Requires redshift-data:BatchExecuteStatement, redshift-data:DescribeStatement and
    redshift-data:GetStatementResult, plus the discovery actions list_clusters names: the
    cluster identifier is resolved through the same discovery, so a policy with only the
    redshift-data actions fails this call before it reaches the cluster. Express is resolved
    without discovery, so it needs none of the discovery actions.
    """
    try:
        logger.info(
            f'Executing query on cluster {cluster_identifier} in database {database_name} '
            f'(access mode: {ACCESS_MODE})'
        )

        if not confirmation.confirmed:
            raise ToolError('Statement not confirmed; nothing was executed.')

        query_result_data = await execute_query(
            cluster_identifier=cluster_identifier,
            database_name=_statement_database(cluster_type, database_name),
            sql=sql,
            enforce_read_only=ACCESS_MODE != ACCESS_MODE_READ_WRITE,
            begin_transaction=begin_transaction,
            in_transaction=in_transaction,
            commit_transaction=commit_transaction,
            rollback_transaction=rollback_transaction,
            cluster_type=cluster_type,
            pass_external_database=True,
        )

        # Convert to QueryResult model
        query_result = QueryResult(**query_result_data)

        logger.info(
            f'Successfully executed query on cluster {cluster_identifier}: {query_result.row_count} rows returned'
        )
        return query_result

    except Exception as e:
        _tool_failed('execute_query_tool', e)


@mcp.tool(
    name='review_cluster',
    annotations=_read_only_annotations('Review Redshift cluster'),
)
@_guided
async def review_cluster_tool(
    ctx: Context,
    cluster_identifier: str = Field(..., description=_CLUSTER_IDENTIFIER_DESCRIPTION),
    cluster_type: _ClusterType = Field(..., description=_CLUSTER_TYPE_DESCRIPTION),
    database_name: str = Field(
        'dev',
        description=(
            'The database to connect to for querying system views. Defaults to "dev". An Express '
            'target ignores this value.'
        ),
    ),
) -> ReviewResult:
    """Run a diagnostic review of a Redshift cluster, serverless workgroup or Express.

    Evaluates diagnostic signals against system views and returns the findings that
    triggered, with a recommendation for each. Provisioned-only diagnostics are skipped
    automatically for a serverless workgroup.

    Can take minutes: the diagnostics run one at a time.

    ## Reading the result

    - signals_evaluated: how many distinct signals ran, of which findings is the subset that
      triggered.
    - findings: one entry per triggered signal, carrying signal_name, section,
      affected_row_count, unit, and recommendation_ids.
    - recommendations: deduplicated, each with id, text (markdown, including
      documentation links) and triggered_by_signals. Their order carries no meaning: it is
      the order their signals first triggered, not effort and not impact.
    - queries_executed: names of the diagnostic queries that ran. One query carries several
      signals, so this is shorter than signals_evaluated.

    Count findings as len(findings), never from affected_row_count: that field counts
    affected objects in its own `unit` (7 tables, 3 nodes), so two findings each reporting 7
    tables is "2 findings, each affecting 7 tables", not 14, and not 7 either - only counts
    come back, not identities, so how many distinct tables the two cover is unknown. Each
    signal is an independent count(*) and one object can match several, so affected_row_count
    is NOT additive across findings or recommendations, and values in different units are NOT
    comparable.

    Read zero findings against what the evaluated signals cover, not as health on its own: it
    means healthy across the signals evaluated. Follow the documentation links in each
    recommendation. When there are findings, offer to act on them, starting with the
    lowest-effort, highest-impact items. When there are no findings, say so and offer the next
    step.

    ## Access

    The connected database user must be able to read Redshift system views, which requires
    superuser or the sys:monitor role:

        GRANT ROLE sys:monitor TO "<database_user>";

    <database_user> is the output of SELECT current_user, quoted because an IAM identity
    contains a colon (IAM:<user> or IAMR:<role>). Without that access the review fails
    fast rather than returning partial results. On Express the review needs neither superuser
    nor the sys:monitor role.

    Requires redshift-data:BatchExecuteStatement, redshift-data:DescribeStatement and
    redshift-data:GetStatementResult, plus the discovery actions list_clusters names: the
    cluster identifier is resolved through the same discovery, so a policy with only the
    redshift-data actions fails this call before it reaches the cluster. Express is resolved
    without discovery, so it needs none of the discovery actions.
    """
    try:
        logger.info(f'Running review on cluster {cluster_identifier}, database {database_name}')

        result = await review_cluster(
            cluster_identifier=cluster_identifier,
            execute_query_func=execute_query,
            resolve_cluster_func=resolve_cluster,
            database_name=database_name,
            progress_reporter_func=ctx.report_progress,
            cluster_type=cluster_type,
        )

        return result

    except Exception as e:
        _tool_failed('review_cluster_tool', e)


def main():
    """Run the MCP server with CLI argument support."""
    mcp.run()


if __name__ == '__main__':
    main()

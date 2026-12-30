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


"""awslabs Timestream for InfluxDB MCP Server implementation."""

import boto3
import json
import os
from awslabs.timestream_for_influxdb_mcp_server import __version__
from botocore.config import Config
from influxdb_client.client.influxdb_client import InfluxDBClient
from influxdb_client.client.write.point import Point
from influxdb_client.client.write_api import ASYNCHRONOUS, SYNCHRONOUS
from influxdb_client.domain.bucket_retention_rules import BucketRetentionRules
from influxdb_client.domain.language_request import LanguageRequest
from influxdb_client.domain.write_precision import WritePrecision
from influxdb_client.rest import ApiException
from influxdb_client.service.query_service import QueryService
from loguru import logger
from mcp.server.mcpserver import MCPServer
from pydantic import Field
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse


USER_AGENT_EXTRA = f'md/awslabs#mcp#timestream-for-influxdb-mcp-server#{__version__}'
_config = Config(user_agent_extra=USER_AGENT_EXTRA)


# InfluxDB environment variables for data plane operations
INFLUXDB_TOKEN = os.environ.get('INFLUXDB_TOKEN')
INFLUXDB_URL = os.environ.get('INFLUXDB_URL')
INFLUXDB_ORG = os.environ.get('INFLUXDB_ORG')
INFLUXDB_ALLOWED_URLS = os.environ.get('INFLUXDB_ALLOWED_URLS', '')
INFLUXDB_WRITE_MODE = os.environ.get('INFLUXDB_WRITE_MODE', 'false').lower() == 'true'

# Operator-controlled write gate. Mutating tools (create/update/delete and
# data-plane writes) are refused unless the server operator starts the process
# with ALLOW_WRITE enabled. This is deliberately NOT a caller-supplied tool
# parameter: a caller (or a prompt-injected agent) must not be able to
# self-authorize destructive operations. Read-only is the default.
ALLOW_WRITE = os.environ.get('ALLOW_WRITE', '').lower() in ('true', '1', 'yes')

# Define Field parameters as global variables to avoid duplication
# Common fields
REQUIRED_FIELD_DB_CLUSTER_ID = Field(
    ..., description='Service-generated unique identifier of the DB cluster.'
)

REQUIRED_FIELD_DB_INSTANCE_NAME = Field(
    ...,
    description='The name that uniquely identifies the DB instance. '
    'This name will also be a prefix included in the endpoint. '
    'DB instance names must be unique per customer and per region.',
)
REQUIRED_FIELD_DB_INSTANCE_TYPE = Field(
    ..., description='The Timestream for InfluxDB DB instance type to run InfluxDB on.'
)

OPTIONAL_FIELD_DB_INSTANCE_TYPE_CLUSTER_UPDATE = Field(
    None, description='Update the DB cluster to use the specified DB instance Type.'
)

REQUIRED_FIELD_PASSWORD = Field(
    ...,
    description='The password of the initial admin user created in InfluxDB. '
    'This password will allow you to access the InfluxDB UI to perform various administrative task '
    'and also use the InfluxDB CLI to create an operator token.',
)
REQUIRED_FIELD_ALLOCATED_STORAGE_GB = Field(
    ...,
    description='The amount of storage to allocate for your DB storage type in GiB (gibibytes).',
)
OPTIONAL_FIELD_ALLOCATED_STORAGE_GB_OPTIONAL = Field(
    None, description='The amount of storage to allocate for your DB storage type (in gibibytes).'
)
REQUIRED_FIELD_VPC_SECURITY_GROUP_IDS = Field(
    ..., description='A list of VPC security group IDs to associate with the DB.'
)

REQUIRED_FIELD_VPC_SUBNET_IDS = Field(
    ...,
    description='A list of VPC subnet IDs to associate with the DB. '
    'Provide at least two VPC subnet IDs in different Availability Zones when deploying with a Multi-AZ standby.',
)

OPTIONAL_FIELD_PUBLICLY_ACCESSIBLE = Field(
    True,
    description='Configures the DB with a public IP to facilitate access from outside the VPC.',
)

OPTIONAL_FIELD_USERNAME = Field(
    None, description='The username of the initial admin user created in InfluxDB.'
)
OPTIONAL_FIELD_ORGANIZATION = Field(
    None,
    description='The name of the initial organization for the initial admin user in InfluxDB.'
    'An InfluxDB organization is a workspace for a group of users',
)
REQUIRED_FIELD_BUCKET = Field(..., description='The name of the initial InfluxDB bucket.')
OPTIONAL_FIELD_BUCKET = Field(None, description='The name of the initial InfluxDB bucket.')
OPTIONAL_FIELD_DB_STORAGE_TYPE = Field(
    None,
    description='The Timestream for InfluxDB DB storage type to read and write InfluxDB data.',
)
OPTIONAL_FIELD_DEPLOYMENT_TYPE_INSTANCE = Field(
    None,
    description='Specifies whether the DB instance will be deployed as a standalone instance or with a Multi-AZ standby for high availability.',
)
OPTIONAL_FIELD_NETWORK_TYPE = Field(
    None,
    description='Specifies whether the network type of the Timestream for InfluxDB cluster is IPv4 or DUAL.',
)

OPTIONAL_FIELD_PORT = Field(
    None, description='The port number on which InfluxDB accepts connections. Default: 8086'
)
OPTIONAL_FIELD_PORT_UPDATE = Field(
    None, description='Update the DB cluster to use the specified port.'
)

OPTIONAL_FIELD_FAILOVER_MODE = Field(
    None,
    description='Specifies the behavior of failure recovery when the primary node of the cluster fails.',
)
OPTIONAL_FIELD_FAILOVER_MODE_UPDATE = Field(
    None, description="Update the DB cluster's failover behavior."
)

OPTIONAL_FIELD_TAGS = Field(None, description='A list of tags to assign to the DB.')
OPTIONAL_FIELD_TAGS_PARAM_GROUP = Field(
    None, description='A list of key-value pairs to associate with the DB parameter group.'
)
OPTIONAL_FIELD_LOG_DELIVERY_CONFIGURATION = Field(
    None, description='Configuration for sending InfluxDB engine logs to a specified S3 bucket.'
)
OPTIONAL_FIELD_LOG_DELIVERY_CONFIGURATION_UPDATE = Field(
    None, description='The log delivery configuration to apply to the DB cluster.'
)

# Pagination fields
OPTIONAL_FIELD_NEXT_TOKEN = Field(
    None,
    description='The pagination token. To resume pagination, provide the next-token value as an argument of a subsequent API invocation.',
)

OPTIONAL_FIELD_MAX_RESULTS = Field(
    None,
    description='The maximum number of items to return in the output. If the total number of items available is more than the value specified, a nextToken is provided in the output.',
)

# Resource fields
REQUIRED_FIELD_RESOURCE_ARN = Field(
    ..., description='The Amazon Resource Name (ARN) of the tagged resource.'
)
REQUIRED_FIELD_TAG_KEYS = Field(..., description='The keys used to identify the tags to remove.')
REQUIRED_FIELD_TAGS_RESOURCE = Field(..., description='A list of key-value pairs as tags.')

# DB Parameter Group fiels
REQUIRED_FIELD_PARAMETER_GROUP_ID = Field(..., description='The id of the DB parameter group.')
REQUIRED_FIELD_PARAM_GROUP_NAME = Field(
    ...,
    description='The name of the DB parameter group. The name must be unique per customer and per region.',
)
OPTIONAL_FIELD_PARAM_GROUP_DESCRIPTION = Field(
    None, description='A description of the DB parameter group.'
)
OPTIONAL_FIELD_PARAMETERS = Field(
    None, description='A list of the parameters that comprise the DB parameter group.'
)
OPTIONAL_FIELD_DB_PARAMETER_GROUP_ID = Field(
    None, description='The id of the DB parameter group to assign to your DB.'
)
OPTIONAL_FIELD_DB_PARAMETER_GROUP_IDENTIFIER_UPDATE = Field(
    None, description='Update the DB cluster to use the specified DB parameter group.'
)

# DB Instance fields
REQUIRED_FIELD_DB_INSTANCE_IDENTIFIER = Field(..., description='The id of the DB instance.')

# Status fields
REQUIRED_FIELD_STATUS = Field(
    ..., description='The status to filter DB instances by (case-insensitive).'
)
REQUIRED_FIELD_STATUS_CLUSTER = Field(
    ..., description='The status to filter DB clusters by (case-insensitive).'
)

# InfluxDB fields
OPTIONAL_FIELD_URL = Field(
    None,
    description='Optional InfluxDB server URL override. The URL must match INFLUXDB_URL or '
    'an entry in INFLUXDB_ALLOWED_URLS, and all required connection parameters must be provided '
    'together. Omit all connection parameters to use the server environment configuration.',
)
OPTIONAL_FIELD_TOKEN = Field(
    None,
    description='Optional authentication token override. If any connection parameter is provided, '
    'all required connection parameters must be provided together; environment values are not mixed '
    'with caller-supplied values.',
)
REQUIRED_FIELD_BUCKET_INFLUX = Field(..., description='The destination bucket for writes.')
OPTIONAL_FIELD_ORG = Field(
    None,
    description='Optional organization override. If any connection parameter is provided, all '
    'required connection parameters must be provided together; environment values are not mixed '
    'with caller-supplied values.',
)
REQUIRED_FIELD_POINTS = Field(
    ...,
    description='List of data points to write. Each point should be a dictionary with measurement, tags, fields, and optional time.',
)
REQUIRED_FIELD_DATA_LINE_PROTOCOL = Field(
    ..., description='Data in InfluxDB Line Protocol format.'
)
OPTIONAL_FIELD_WRITE_PRECISION = Field(
    default='ns',
    description='The precision for the unix timestamps within the body line-protocol. One of: ns, us, ms, s (default is ns).',
)
OPTIONAL_FIELD_SYNC_MODE = Field(
    default='synchronous',
    description="The synchronization mode, either 'synchronous' or 'asynchronous'.",
)
OPTIONAL_FIELD_VERIFY_SSL = Field(
    True, description='Whether to verify SSL with https connections.'
)
REQUIRED_FIELD_QUERY = Field(..., description='The Flux query string.')

# Cluster name field
REQUIRED_FIELD_CLUSTER_NAME = Field(
    ...,
    description='The name that uniquely identifies the DB cluster when interacting with '
    'the Amazon Timestream for InfluxDB API and CLI commands. '
    'This name will also be a prefix included in the endpoint.',
)

mcp = MCPServer(
    'awslabs.timestream-for-influxdb-mcp-server',
    instructions="""
    This MCP server provides tools to interact with AWS Timestream for InfluxDB APIs.
    It allows you to create and manage databases, users, and perform other operations
    related to Timestream for InfluxDB service.
    """,
    dependencies=['loguru', 'boto3', 'influxdb-client'],
)


def get_timestream_influxdb_client():
    """Get the AWS Timestream for InfluxDB client."""
    aws_region: str = os.environ.get('AWS_REGION', 'us-east-1')
    aws_profile = os.environ.get('AWS_PROFILE')
    try:
        if aws_profile:
            logger.info(f'Using AWS profile for AWS Timestream Influx Client: {aws_profile}')
            client = boto3.Session(profile_name=aws_profile, region_name=aws_region).client(
                'timestream-influxdb', config=_config
            )
        else:
            client = boto3.Session(region_name=aws_region).client(
                'timestream-influxdb', config=_config
            )
    except Exception as e:
        logger.error(f'Error creating AWS Timestream for InfluxDB client: {str(e)}')
        raise

    return client


def resolve_influxdb_config(
    url: Optional[str] = None,
    token: Optional[str] = None,
    org: Optional[str] = None,
    require_org: bool = True,
) -> tuple:
    """Resolve InfluxDB configuration from parameters or environment variables.

    Caller-supplied connection parameters and server environment credentials are
    never mixed. Caller-supplied URLs must also be approved by the operator through
    INFLUXDB_URL or INFLUXDB_ALLOWED_URLS.

    Args:
        url: Optional operator-approved URL override for the InfluxDB server.
        token: Optional authentication token override.
        org: Optional organization name override.
        require_org: Whether the organization is required (default True).

    Returns:
        A tuple of (resolved_url, resolved_token, resolved_org).

    Raises:
        ValueError: If required parameters are not provided or if caller-supplied
            and server credentials are mixed.
    """
    # Any caller-supplied parameter signals a custom connection. In that case,
    # all required values must come from the caller.
    caller_supplied = any(p is not None for p in (url, token, org))

    if caller_supplied:
        resolved_url = url
        resolved_token = token
        resolved_org = org

        if not resolved_url:
            raise ValueError(
                'When custom connection parameters are provided, url is required. '
                'Server credentials cannot be mixed with caller-supplied parameters.'
            )
        if not resolved_token:
            raise ValueError(
                'When custom connection parameters are provided, token is required. '
                'Server credentials cannot be mixed with caller-supplied parameters.'
            )
        if require_org and not resolved_org:
            raise ValueError(
                'When custom connection parameters are provided, org is required. '
                'Server credentials cannot be mixed with caller-supplied parameters.'
            )
        resolved_url = validate_influxdb_url(resolved_url, require_approved=True)
    else:
        resolved_url = INFLUXDB_URL
        resolved_token = INFLUXDB_TOKEN
        resolved_org = INFLUXDB_ORG

        if not resolved_url:
            raise ValueError(
                'URL must be provided either as parameter or via INFLUXDB_URL environment variable'
            )
        if not resolved_token:
            raise ValueError(
                'Token must be provided either as parameter or via INFLUXDB_TOKEN environment variable'
            )
        if require_org and not resolved_org:
            raise ValueError(
                'Organization must be provided either as parameter or via INFLUXDB_ORG environment variable'
            )
        resolved_url = validate_influxdb_url(resolved_url, require_approved=False)

    return resolved_url, resolved_token, resolved_org


def normalize_influxdb_url(url: str) -> str:
    """Validate and normalize an InfluxDB base URL."""
    if not isinstance(url, str) or not url or url != url.strip():
        raise ValueError('InfluxDB URL must be a non-empty string without surrounding whitespace')

    try:
        parsed_url = urlparse(url)
        scheme = parsed_url.scheme.lower()
        hostname = parsed_url.hostname
        port = parsed_url.port
    except ValueError as e:
        raise ValueError(f'Invalid InfluxDB URL: {str(e)}') from e

    if scheme not in {'https', 'http'}:
        raise ValueError('InfluxDB URL must use HTTP(S) protocol')
    if not hostname:
        raise ValueError('InfluxDB URL must include a host')
    if parsed_url.username or parsed_url.password:
        raise ValueError('InfluxDB URL must not include user information')
    if parsed_url.params or parsed_url.query or parsed_url.fragment:
        raise ValueError('InfluxDB URL must not include parameters, a query string, or a fragment')

    normalized_hostname = hostname.lower()
    if ':' in normalized_hostname:
        normalized_hostname = f'[{normalized_hostname}]'
    normalized_netloc = (
        f'{normalized_hostname}:{port}' if port is not None else normalized_hostname
    )

    return parsed_url._replace(
        scheme=scheme,
        netloc=normalized_netloc,
        path=parsed_url.path.rstrip('/'),
        params='',
        query='',
        fragment='',
    ).geturl()


def validate_influxdb_url(url: str, *, require_approved: bool) -> str:
    """Validate an InfluxDB URL and optionally require operator approval."""
    normalized_url = normalize_influxdb_url(url)
    if not require_approved:
        return normalized_url

    configured_urls = [INFLUXDB_URL] if INFLUXDB_URL else []
    configured_urls.extend(
        candidate.strip() for candidate in INFLUXDB_ALLOWED_URLS.split(',') if candidate.strip()
    )
    approved_urls = {normalize_influxdb_url(candidate) for candidate in configured_urls}

    if normalized_url not in approved_urls:
        raise ValueError(
            'Caller-supplied InfluxDB URL is not approved by the server operator. '
            'Configure it through INFLUXDB_URL or INFLUXDB_ALLOWED_URLS.'
        )

    return normalized_url


def get_influxdb_client(url, token, org=None, timeout=10000, verify_ssl: bool = True):
    """Get an InfluxDB client.

    Args:
        url: The URL of the InfluxDB server e.g. https://<host-name>:8086.
        token: The authentication token.
        org: The organization name.
        timeout: The timeout in milliseconds.
        verify_ssl: whether to verify SSL with https connections

    Returns:
        An InfluxDB client.

    Raises:
        ValueError: If the URL does not use HTTPS protocol or is not properly formatted.
    """
    try:
        url = validate_influxdb_url(url, require_approved=True)
    except ValueError as e:
        logger.error(f'Error parsing URL: {str(e)}')
        raise

    if not token:
        raise ValueError('Token must be provided')

    # Ensure org is not None when passed to InfluxDBClient
    org_param = org if org is not None else ''

    return InfluxDBClient(
        url=url, token=token, org=org_param, timeout=timeout, verify_ssl=verify_ssl
    )


# Flux functions that write data back to a bucket. Both are in the Flux
# prelude, so a query can call them without an import statement.
FLUX_WRITE_FUNCTION_NAMES = frozenset({'to', 'wideTo'})

# Flux packages a query may import when INFLUXDB_WRITE_MODE is not enabled.
# Each package in this list only exports functions that compute values from
# their arguments or read from the connected InfluxDB instance. Packages that
# can write data or reach the network (for example `experimental`,
# `influxdata/influxdb`, `http`, `experimental/http/requests`, `sql`, `csv`,
# `socket`, `experimental/mqtt`, `influxdata/influxdb/secrets`, and the
# `contrib/*` notification packages) are not in this list.
FLUX_READ_ONLY_PACKAGES = frozenset(
    {
        'array',
        'bitwise',
        'date',
        'date/boundaries',
        'dict',
        'experimental/aggregate',
        'experimental/table',
        'influxdata/influxdb/schema',
        'influxdata/influxdb/v1',
        'interpolate',
        'join',
        'json',
        'math',
        'regexp',
        'runtime',
        'strings',
        'system',
        'timezone',
        'types',
    }
)

# Call argument that makes from(), buckets(), cardinality() and similar
# functions connect to a different InfluxDB host. A query that sets it can make
# the InfluxDB server send requests to an arbitrary address.
FLUX_REMOTE_HOST_ARGUMENT = 'host'

# Flux AST node types that a read query may contain. The guard rejects any
# other node type, so that syntax added in a later Flux version is refused
# until it is reviewed. BuiltinStatement, TestCaseStatement, BadStatement,
# BadExpression and type-expression nodes are deliberately not listed.
FLUX_ALLOWED_AST_NODE_TYPES = frozenset(
    {
        'Package',
        'File',
        'PackageClause',
        'ImportDeclaration',
        'Block',
        'ExpressionStatement',
        'ReturnStatement',
        'OptionStatement',
        'VariableAssignment',
        'MemberAssignment',
        'CallExpression',
        'PipeExpression',
        'MemberExpression',
        'IndexExpression',
        'FunctionExpression',
        'BinaryExpression',
        'UnaryExpression',
        'LogicalExpression',
        'ObjectExpression',
        'ConditionalExpression',
        'ArrayExpression',
        'DictExpression',
        'DictItem',
        'ParenExpression',
        'Property',
        'Identifier',
        'PipeLiteral',
        'StringLiteral',
        'StringExpression',
        'TextPart',
        'InterpolatedPart',
        'BooleanLiteral',
        'FloatLiteral',
        'IntegerLiteral',
        'UnsignedIntegerLiteral',
        'RegexpLiteral',
        'DurationLiteral',
        'DateTimeLiteral',
        'LabelLiteral',
    }
)

_WRITE_MODE_HINT = 'Set the INFLUXDB_WRITE_MODE=true environment variable to allow it.'

_WRITE_BLOCKED_MESSAGE = (
    'Query contains a write-producing Flux operation (to(), experimental.to(), '
    'or wideTo()) which is not allowed when INFLUXDB_WRITE_MODE is not enabled. '
    'Set the INFLUXDB_WRITE_MODE=true environment variable to allow write '
    'operations through Flux queries.'
)


def parse_flux_query(client: InfluxDBClient, query: str) -> Dict[str, Any]:
    """Parse a Flux query with the InfluxDB server's own Flux parser.

    Calls the InfluxDB `POST /api/v2/query/ast` endpoint on the same server that
    will run the query. The server uses one parser for this endpoint and for
    query execution, so the returned AST describes exactly the program that
    InfluxDB would run.

    Args:
        client: The InfluxDB client for the server that will run the query.
        query: The Flux query string to parse.

    Returns:
        The `ast` object from the endpoint response, as a dictionary.

    Raises:
        ValueError: If the query cannot be parsed, or if the endpoint does not
            return an AST. The caller must treat this as a rejection.
    """
    try:
        response = QueryService(client.api_client).post_query_ast(
            language_request=LanguageRequest(query=query),
            _preload_content=False,
        )
        body = json.loads(response.data)
    except ApiException as e:
        detail = e.body.decode() if isinstance(e.body, bytes) else e.body
        raise ValueError(
            f'Flux query could not be parsed for read-only validation: {detail or e.reason}'
        ) from e
    except Exception as e:
        raise ValueError(
            f'Flux query could not be parsed for read-only validation: {str(e)}'
        ) from e

    ast = body.get('ast') if isinstance(body, dict) else None
    if not isinstance(ast, dict) or ast.get('type') != 'Package':
        raise ValueError(
            'Flux query could not be parsed for read-only validation: '
            'InfluxDB did not return an AST.'
        )
    return ast


def _flux_property_key_name(key: Any) -> Optional[str]:
    """Return the name of a Flux record or call-argument key.

    A key is either an identifier (`host: ...`) or a string literal
    (`"host": ...`). Both forms are accepted by the Flux parser.
    """
    if not isinstance(key, dict):
        return None
    if key.get('type') == 'Identifier':
        return key.get('name')
    if key.get('type') == 'StringLiteral':
        return key.get('value')
    return None


def check_flux_ast(ast: Dict[str, Any]) -> None:
    """Reject a parsed Flux query that can write data or reach the network.

    The check walks every node of the AST returned by `parse_flux_query` and
    applies these rules:

    - A reference to the prelude write functions `to` or `wideTo` is rejected.
      This covers direct calls, calls through another name (`writer = to`),
      record values (`{f: to}`), and shorthand properties (`{to}`, which
      means `{to: to}`). An identifier that is a record field name (`r.to`) or
      a key with a value (`{to: 1}`) is not a reference and is allowed.
    - A member access whose property is `to` or `wideTo` on an imported package
      is rejected. This covers both `experimental.to` and `experimental["to"]`.
    - An import of a package that is not in FLUX_READ_ONLY_PACKAGES is
      rejected. This blocks package functions that write or send network
      requests, such as `experimental.to()`, `http.post()`,
      `requests.get()`, and `sql.to()`, regardless of how they are called.
    - A call with a `host` argument is rejected, because it makes InfluxDB
      connect to another server (for example `from(bucket:, host:)`).
    - Any node type that is not in FLUX_ALLOWED_AST_NODE_TYPES is rejected,
      so that syntax this check does not know about fails closed.

    Args:
        ast: The `Package` node returned by `parse_flux_query`.

    Raises:
        ValueError: If the query breaks any rule.
    """
    # Names under which the query refers to its imported packages. Imports are
    # only declared at the top of a file, so they are collected before the walk.
    import_aliases: set[str] = set()
    for file_node in ast.get('files') or []:
        for declaration in (file_node or {}).get('imports') or []:
            path = ((declaration or {}).get('path') or {}).get('value')
            alias = ((declaration or {}).get('as') or {}).get('name')
            if isinstance(alias, str):
                import_aliases.add(alias)
            elif isinstance(path, str):
                import_aliases.add(path.rsplit('/', 1)[-1])

    disallowed_imports: list[str] = []
    write_reference = False
    remote_host_call = False
    unsupported_node_types: set[str] = set()

    # Each stack entry is (node, key under which the parent holds the node,
    # type of the parent node).
    stack: list[tuple[Any, Optional[str], Optional[str]]] = [(ast, None, None)]
    while stack:
        node, parent_key, parent_type = stack.pop()

        if isinstance(node, list):
            stack.extend((child, parent_key, parent_type) for child in node)
            continue
        if not isinstance(node, dict):
            continue

        node_type = node.get('type')
        if node_type is not None:
            if node_type not in FLUX_ALLOWED_AST_NODE_TYPES:
                unsupported_node_types.add(str(node_type))
            if node.get('errors'):
                unsupported_node_types.add(f'{node_type} with parse errors')

        if node_type == 'ImportDeclaration':
            path = (node.get('path') or {}).get('value')
            if not isinstance(path, str) or path not in FLUX_READ_ONLY_PACKAGES:
                disallowed_imports.append(str(path))

        elif node_type == 'Identifier':
            # An identifier is a reference unless it is the property of a
            # member access (`r.to`) or the key of a record, argument, or
            # function parameter (`{to: 1}`).
            is_member_property = parent_type == 'MemberExpression' and parent_key == 'property'
            is_property_key = parent_type == 'Property' and parent_key == 'key'
            if (
                not is_member_property
                and not is_property_key
                and node.get('name') in FLUX_WRITE_FUNCTION_NAMES
            ):
                write_reference = True

        elif node_type == 'Property':
            # A property without a value is shorthand: `{to}` and `f(to)` mean
            # `{to: to}` and `f(to: to)`, so the key is also a reference.
            if (
                node.get('value') is None
                and _flux_property_key_name(node.get('key')) in FLUX_WRITE_FUNCTION_NAMES
            ):
                write_reference = True

        elif node_type == 'MemberExpression':
            target = node.get('object') or {}
            if (
                target.get('type') == 'Identifier'
                and target.get('name') in import_aliases
                and _flux_property_key_name(node.get('property')) in FLUX_WRITE_FUNCTION_NAMES
            ):
                write_reference = True

        elif node_type == 'CallExpression':
            for argument in node.get('arguments') or []:
                for prop in (argument or {}).get('properties') or []:
                    if _flux_property_key_name(prop.get('key')) == FLUX_REMOTE_HOST_ARGUMENT:
                        remote_host_call = True

        for key, child in node.items():
            # `location` holds the raw source text of the node. It is not part
            # of the program structure and must not be scanned.
            if key == 'location':
                continue
            if isinstance(child, (dict, list)):
                stack.append((child, key, node_type))

    # Rejections are ordered from the most specific message to the most
    # general, so the caller sees the most useful reason.
    if write_reference:
        raise ValueError(_WRITE_BLOCKED_MESSAGE)
    if disallowed_imports:
        raise ValueError(
            'Query imports a Flux package that is not permitted when INFLUXDB_WRITE_MODE '
            f'is not enabled: {", ".join(sorted(set(disallowed_imports)))}. Permitted '
            f'packages: {", ".join(sorted(FLUX_READ_ONLY_PACKAGES))}. {_WRITE_MODE_HINT}'
        )
    if remote_host_call:
        raise ValueError(
            'Query calls a Flux function with a host argument, which connects InfluxDB '
            'to another server. This is not permitted when INFLUXDB_WRITE_MODE is not '
            f'enabled. {_WRITE_MODE_HINT}'
        )
    if unsupported_node_types:
        raise ValueError(
            'Query contains Flux syntax that the read-only validation does not support: '
            f'{", ".join(sorted(unsupported_node_types))}. {_WRITE_MODE_HINT}'
        )


def validate_flux_query(query: str, client: InfluxDBClient) -> None:
    """Validate that a Flux query cannot write data or reach the network.

    When INFLUXDB_WRITE_MODE is enabled, the query is not checked.

    When INFLUXDB_WRITE_MODE is disabled (default), the query is parsed by the
    InfluxDB server that will run it (see `parse_flux_query`) and the AST is
    checked by `check_flux_ast`. If the query cannot be parsed, it is rejected.

    The check works on the parsed program, not on the query text. Comments,
    string literals, regular expression literals, and string-keyed member
    access (`experimental["to"]`) therefore cannot hide a call from it.

    This check does not replace a read-scoped InfluxDB token. Use a token that
    only has read permission for deployments that do not need writes.

    Args:
        query: The Flux query string to validate.
        client: The InfluxDB client for the server that will run the query.

    Raises:
        ValueError: If the query is rejected or cannot be parsed, and
            INFLUXDB_WRITE_MODE is not enabled.
    """
    if INFLUXDB_WRITE_MODE:
        return

    check_flux_ast(parse_flux_query(client, query))


@mcp.tool(
    name='CreateDbCluster', description='Create a new Timestream for InfluxDB database cluster.'
)
async def create_db_cluster(
    name: str = REQUIRED_FIELD_CLUSTER_NAME,
    db_instance_type: str = REQUIRED_FIELD_DB_INSTANCE_TYPE,
    password: str = REQUIRED_FIELD_PASSWORD,
    allocated_storage_gb: int = REQUIRED_FIELD_ALLOCATED_STORAGE_GB,
    vpc_security_group_ids: List[str] = REQUIRED_FIELD_VPC_SECURITY_GROUP_IDS,
    vpc_subnet_ids: List[str] = REQUIRED_FIELD_VPC_SUBNET_IDS,
    publicly_accessible: bool = OPTIONAL_FIELD_PUBLICLY_ACCESSIBLE,
    username: Optional[str] = OPTIONAL_FIELD_USERNAME,
    organization: Optional[str] = OPTIONAL_FIELD_ORGANIZATION,
    bucket: Optional[str] = OPTIONAL_FIELD_BUCKET,
    db_storage_type: Optional[str] = OPTIONAL_FIELD_DB_STORAGE_TYPE,
    deployment_type: Optional[str] = OPTIONAL_FIELD_DEPLOYMENT_TYPE_INSTANCE,
    networkType: Optional[str] = OPTIONAL_FIELD_NETWORK_TYPE,
    port: Optional[int] = OPTIONAL_FIELD_PORT,
    db_parameter_group_identifier: Optional[str] = OPTIONAL_FIELD_DB_PARAMETER_GROUP_ID,
    failover_mode: Optional[str] = OPTIONAL_FIELD_FAILOVER_MODE,
    tags: Optional[Dict[str, str]] = OPTIONAL_FIELD_TAGS,
    log_delivery_configuration: Optional[
        Dict[str, Any]
    ] = OPTIONAL_FIELD_LOG_DELIVERY_CONFIGURATION,
) -> Dict[str, Any]:
    """Create a new Timestream for InfluxDB database cluster.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_CreateDbCluster.html

    Returns:
        Details of the created DB cluster.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'CreateDbCluster is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    ts_influx_client = get_timestream_influxdb_client()

    # Required parameters
    params = {
        'name': name,
        'dbInstanceType': db_instance_type,
        'password': password,
        'vpcSecurityGroupIds': vpc_security_group_ids,
        'vpcSubnetIds': vpc_subnet_ids,
        'allocatedStorage': allocated_storage_gb,
        'publiclyAccessible': publicly_accessible,
    }

    # Add optional parameters if provided
    if db_parameter_group_identifier:
        params['dbParameterGroupIdentifier'] = db_parameter_group_identifier
    if username:
        params['username'] = username
    if organization:
        params['organization'] = organization
    if bucket:
        params['bucket'] = bucket
    if port:
        params['port'] = port
    if db_storage_type:
        params['dbStorageType'] = db_storage_type
    if deployment_type:
        params['deploymentType'] = deployment_type
    if networkType:
        params['networkType'] = networkType
    if failover_mode:
        params['failoverMode'] = failover_mode
    if log_delivery_configuration:
        params['logDeliveryConfiguration'] = str(log_delivery_configuration)

    if tags:
        tag_list = [{'Key': k, 'Value': v} for k, v in tags.items()]
        params['tags'] = str(tag_list)

    try:
        response = ts_influx_client.create_db_cluster(**params)
        return response
    except Exception as e:
        logger.error(f'Error creating DB cluster: {str(e)}')
        raise e


@mcp.tool(
    name='CreateDbInstance', description='Create a new Timestream for InfluxDB database instance'
)
async def create_db_instance(
    db_instance_name: str = REQUIRED_FIELD_DB_INSTANCE_NAME,
    db_instance_type: str = REQUIRED_FIELD_DB_INSTANCE_TYPE,
    password: str = REQUIRED_FIELD_PASSWORD,
    allocated_storage_gb: int = REQUIRED_FIELD_ALLOCATED_STORAGE_GB,
    vpc_security_group_ids: List[str] = REQUIRED_FIELD_VPC_SECURITY_GROUP_IDS,
    vpc_subnet_ids: List[str] = REQUIRED_FIELD_VPC_SUBNET_IDS,
    publicly_accessible: bool = OPTIONAL_FIELD_PUBLICLY_ACCESSIBLE,
    username: Optional[str] = OPTIONAL_FIELD_USERNAME,
    organization: Optional[str] = OPTIONAL_FIELD_ORGANIZATION,
    bucket: Optional[str] = OPTIONAL_FIELD_BUCKET,
    db_storage_type: Optional[str] = OPTIONAL_FIELD_DB_STORAGE_TYPE,
    deployment_type: Optional[str] = OPTIONAL_FIELD_DEPLOYMENT_TYPE_INSTANCE,
    networkType: Optional[str] = OPTIONAL_FIELD_NETWORK_TYPE,
    port: Optional[int] = OPTIONAL_FIELD_PORT,
    db_parameter_group_id: Optional[str] = OPTIONAL_FIELD_DB_PARAMETER_GROUP_ID,
    tags: Optional[Dict[str, str]] = OPTIONAL_FIELD_TAGS,
) -> Dict[str, Any]:
    """Create a new Timestream for InfluxDB database instance.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_CreateDbInstance.html#tsinfluxdb-CreateDbInstance-request-dbStorageType

    Returns:
        Details of the created DB instance.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'CreateDbInstance is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    ts_influx_client = get_timestream_influxdb_client()

    # Required parameters
    params = {
        'name': db_instance_name,
        'dbInstanceType': db_instance_type,
        'password': password,
        'vpcSecurityGroupIds': vpc_security_group_ids,
        'vpcSubnetIds': vpc_subnet_ids,
        'allocatedStorage': allocated_storage_gb,
        'publiclyAccessible': publicly_accessible,
    }

    # Add optional parameters if provided
    if db_parameter_group_id:
        params['dbParameterGroupIdentifier'] = db_parameter_group_id
    if username:
        params['username'] = username
    if organization:
        params['organization'] = organization
    if bucket:
        params['bucket'] = bucket
    if port:
        params['port'] = str(port)
    if username:
        params['username'] = username
    if db_storage_type:
        params['db_storage_type'] = db_storage_type
    if deployment_type:
        params['deployment_type'] = deployment_type
    if networkType:
        params['networkType'] = networkType

    if tags:
        tag_list = [{'Key': k, 'Value': v} for k, v in tags.items()]
        params['tags'] = str(tag_list)

    try:
        response = ts_influx_client.create_db_instance(**params)
        return response
    except Exception as e:
        logger.error(f'Error creating DB instance: {str(e)}')
        raise e


@mcp.tool(
    name='LsInstancesOfCluster',
    description='List all Timestream for InfluxDB instances belonging to a specific DB cluster.',
)
async def list_db_instances_for_cluster(
    db_cluster_id: str = REQUIRED_FIELD_DB_CLUSTER_ID,
    next_token: Optional[str] = OPTIONAL_FIELD_NEXT_TOKEN,
    max_results: Optional[int] = OPTIONAL_FIELD_MAX_RESULTS,
) -> Dict[str, Any]:
    """Returns a list of Timestream for InfluxDB DB instances belonging to a specific cluster.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_ListDbInstancesForCluster.html

    Returns:
        A list of Timestream for InfluxDB instance summaries belonging to the cluster.
    """
    ts_influx_client = get_timestream_influxdb_client()

    params = {'dbClusterId': db_cluster_id}

    if next_token:
        params['nextToken'] = next_token
    if max_results:
        params['maxResults'] = str(max_results)

    try:
        response = ts_influx_client.list_db_instances_for_cluster(**params)
        return response
    except Exception as e:
        logger.error(f'Error listing DB instances for cluster: {str(e)}')
        raise e


@mcp.tool(name='ListDbInstances', description='List all Timestream for InfluxDB DB instances')
async def list_db_instances(
    next_token: Optional[str] = OPTIONAL_FIELD_NEXT_TOKEN,
    max_results: Optional[int] = OPTIONAL_FIELD_MAX_RESULTS,
) -> Dict[str, Any]:
    """Returns a list of Timestream for InfluxDB DB instances.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_ListDbInstances.html

    Returns:
        A list of Timestream for InfluxDB DB instance summaries.
    """
    ts_influx_client = get_timestream_influxdb_client()

    params = {}
    if next_token:
        params['nextToken'] = next_token
    if max_results:
        params['maxResults'] = str(max_results)

    try:
        response = ts_influx_client.list_db_instances(**params)
        return response
    except Exception as e:
        logger.error(f'Error listing DB instances: {str(e)}')
        raise e


@mcp.tool(name='ListDbClusters', description='List all Timestream for InfluxDB DB clusters.')
async def list_db_clusters(
    next_token: Optional[str] = OPTIONAL_FIELD_NEXT_TOKEN,
    max_results: Optional[int] = OPTIONAL_FIELD_MAX_RESULTS,
) -> Dict[str, Any]:
    """Returns a list of Timestream for InfluxDB DB clusters.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_ListDbClusters.html

    Returns:
        A list of Timestream for InfluxDB cluster summaries.
    """
    ts_influx_client = get_timestream_influxdb_client()

    params = {}
    if next_token:
        params['nextToken'] = next_token
    if max_results:
        params['maxResults'] = str(max_results)

    try:
        response = ts_influx_client.list_db_clusters(**params)
        return response
    except Exception as e:
        logger.error(f'Error listing DB clusters: {str(e)}')
        raise e


@mcp.tool(
    name='GetDbParameterGroup',
    description='Get a Timestream for InfluxDB DB parameter group details for a db_parameter_group_id',
)
async def get_db_parameter_group(
    identifier: str = REQUIRED_FIELD_PARAMETER_GROUP_ID,
) -> Dict[str, Any]:
    """Returns a Timestream for InfluxDB DB parameter group.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_GetDbParameterGroup.html

    Returns:
        Details of the DB parameter group.
    """
    ts_influx_client = get_timestream_influxdb_client()

    try:
        response = ts_influx_client.get_db_parameter_group(identifier=identifier)
        return response
    except Exception as e:
        logger.error(f'Error getting DB parameter group: {str(e)}')
        raise e


@mcp.tool(
    name='GetDbInstance',
    description='Returns a Timestream for InfluxDB DB instance details by the instance-identifier',
)
async def get_db_instance(
    identifier: str = REQUIRED_FIELD_DB_INSTANCE_IDENTIFIER,
) -> Dict[str, Any]:
    """Returns a Timestream for InfluxDB DB instance.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_GetDbInstance.html

    Returns:
        Details of the DB instance.
    """
    ts_influx_client = get_timestream_influxdb_client()

    try:
        response = ts_influx_client.get_db_instance(identifier=identifier)
        return response
    except Exception as e:
        logger.error(f'Error getting DB instance: {str(e)}')
        raise e


@mcp.tool(
    name='GetDbCluster',
    description='Returns a Timestream for InfluxDB DB cluster details by the db_cluster_id',
)
async def get_db_cluster(
    db_cluster_id: str = REQUIRED_FIELD_DB_CLUSTER_ID,
) -> Dict[str, Any]:
    """Retrieves information about a Timestream for InfluxDB cluster.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_GetDbCluster.html

    Returns:
        Details of the DB cluster.
    """
    ts_influx_client = get_timestream_influxdb_client()

    try:
        response = ts_influx_client.get_db_cluster(dbClusterId=db_cluster_id)
        return response
    except Exception as e:
        logger.error(f'Error getting DB cluster: {str(e)}')
        raise e


@mcp.tool(
    name='DeleteDbInstance',
    description='Deletes a Timestream for InfluxDB DB instance by the instance-identifier',
)
async def delete_db_instance(
    identifier: str = REQUIRED_FIELD_DB_INSTANCE_IDENTIFIER,
) -> Dict[str, Any]:
    """Deletes a Timestream for InfluxDB DB instance.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_DeleteDbInstance.html

    Returns:
        Details of the deleted DB instance.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'DeleteDbInstance is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    ts_influx_client = get_timestream_influxdb_client()

    try:
        response = ts_influx_client.delete_db_instance(identifier=identifier)
        return response
    except Exception as e:
        logger.error(f'Error deleting DB instance: {str(e)}')
        raise e


@mcp.tool(
    name='DeleteDbCluster',
    description='Deletes a Timestream for InfluxDB cluster by the db_cluster_id',
)
async def delete_db_cluster(
    db_cluster_id: str = REQUIRED_FIELD_DB_CLUSTER_ID,
) -> Dict[str, Any]:
    """Deletes a Timestream for InfluxDB cluster.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_DeleteDbCluster.html

    Returns:
        Details of the deleted DB cluster.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'DeleteDbCluster is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    ts_influx_client = get_timestream_influxdb_client()

    try:
        response = ts_influx_client.delete_db_cluster(dbClusterId=db_cluster_id)
        return response
    except Exception as e:
        logger.error(f'Error deleting DB cluster: {str(e)}')
        raise e


@mcp.tool(
    name='ListDbParamGroups', description='List all Timestream for InfluxDB DB parameter groups.'
)
async def list_db_parameter_groups(
    next_token: Optional[str] = OPTIONAL_FIELD_NEXT_TOKEN,
    max_results: Optional[int] = OPTIONAL_FIELD_MAX_RESULTS,
) -> Dict[str, Any]:
    """Returns a list of Timestream for InfluxDB DB parameter groups.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_ListDbParameterGroups.html

    Returns:
        A list of Timestream for InfluxDB DB parameter group summaries.
    """
    ts_influx_client = get_timestream_influxdb_client()

    params = {}
    if next_token:
        params['nextToken'] = next_token
    if max_results:
        params['maxResults'] = str(max_results)

    try:
        response = ts_influx_client.list_db_parameter_groups(**params)
        return response
    except Exception as e:
        logger.error(f'Error listing DB parameter groups: {str(e)}')
        raise e


@mcp.tool(name='ListTagsForResource', description='A list of tags applied to the resource.')
async def list_tags_for_resource(
    resource_arn: str = REQUIRED_FIELD_RESOURCE_ARN,
) -> Dict[str, Any]:
    """A list of tags applied to the resource.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_ListTagsForResource.html

    Returns:
        A list of tags used to categorize and track resources.
    """
    ts_influx_client = get_timestream_influxdb_client()

    try:
        response = ts_influx_client.list_tags_for_resource(resourceArn=resource_arn)
        return response
    except Exception as e:
        logger.error(f'Error listing tags for resource: {str(e)}')
        raise e


@mcp.tool(
    name='TagResource',
    description='Tags are composed of a Key/Value pairs. Apply them to Timestream for InfluxDB resource.',
)
async def tag_resource(
    resource_arn: str = REQUIRED_FIELD_RESOURCE_ARN,
    tags: Dict[str, str] = REQUIRED_FIELD_TAGS_RESOURCE,
) -> Dict[str, Any]:
    """Tags are composed of a Key/Value pairs. You can use tags to categorize and track your Timestream for InfluxDB resources.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_TagResource.html

    Returns:
        Status of the tag operation.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'TagResource is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    ts_influx_client = get_timestream_influxdb_client()

    # Convert tags dictionary to list of Key/Value pairs
    tag_list = [{'Key': k, 'Value': v} for k, v in tags.items()]

    try:
        response = ts_influx_client.tag_resource(resourceArn=resource_arn, tags=tag_list)
        return response
    except Exception as e:
        logger.error(f'Error tagging resource: {str(e)}')
        raise e


@mcp.tool(
    name='UntagResource',
    description='Removes the tags, identified by the keys, from the specified resource.',
)
async def untag_resource(
    resource_arn: str = REQUIRED_FIELD_RESOURCE_ARN,
    tag_keys: List[str] = REQUIRED_FIELD_TAG_KEYS,
) -> Dict[str, Any]:
    """Removes the tag from the specified resource.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_UntagResource.html

    Returns:
        Status of the untag operation.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'UntagResource is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    ts_influx_client = get_timestream_influxdb_client()

    try:
        response = ts_influx_client.untag_resource(resourceArn=resource_arn, tagKeys=tag_keys)
        return response
    except Exception as e:
        logger.error(f'Error untagging resource: {str(e)}')
        raise e


@mcp.tool(name='UpdateDbCluster', description='Updates a Timestream for InfluxDB cluster.')
async def update_db_cluster(
    db_cluster_id: str = REQUIRED_FIELD_DB_CLUSTER_ID,
    db_instance_type: Optional[str] = OPTIONAL_FIELD_DB_INSTANCE_TYPE_CLUSTER_UPDATE,
    db_parameter_group_identifier: Optional[
        str
    ] = OPTIONAL_FIELD_DB_PARAMETER_GROUP_IDENTIFIER_UPDATE,
    port: Optional[int] = OPTIONAL_FIELD_PORT_UPDATE,
    failover_mode: Optional[str] = OPTIONAL_FIELD_FAILOVER_MODE_UPDATE,
    log_delivery_configuration: Optional[
        Dict[str, Any]
    ] = OPTIONAL_FIELD_LOG_DELIVERY_CONFIGURATION_UPDATE,
) -> Dict[str, Any]:
    """Updates a Timestream for InfluxDB cluster.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_UpdateDbCluster.html

    Returns:
        Details of the updated DB cluster.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'UpdateDbCluster is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    ts_influx_client = get_timestream_influxdb_client()

    # Required parameters
    params = {'dbClusterId': db_cluster_id}

    # Add optional parameters if provided
    if db_instance_type:
        params['dbInstanceType'] = db_instance_type
    if db_parameter_group_identifier:
        params['dbParameterGroupIdentifier'] = db_parameter_group_identifier
    if port:
        params['port'] = str(port)
    if failover_mode:
        params['failoverMode'] = failover_mode
    if log_delivery_configuration:
        params['logDeliveryConfiguration'] = str(log_delivery_configuration)

    try:
        response = ts_influx_client.update_db_cluster(**params)
        return response
    except Exception as e:
        logger.error(f'Error updating DB cluster: {str(e)}')
        raise e


@mcp.tool(name='UpdateDbInstance', description='Updates a Timestream for InfluxDB DB instance.')
async def update_db_instance(
    identifier: str = REQUIRED_FIELD_DB_INSTANCE_IDENTIFIER,
    db_instance_type: Optional[str] = OPTIONAL_FIELD_DB_INSTANCE_TYPE_CLUSTER_UPDATE,
    db_parameter_group_identifier: Optional[str] = OPTIONAL_FIELD_DB_PARAMETER_GROUP_ID,
    port: Optional[int] = OPTIONAL_FIELD_PORT,
    allocated_storage_gb: Optional[int] = OPTIONAL_FIELD_ALLOCATED_STORAGE_GB_OPTIONAL,
    db_storage_type: Optional[str] = OPTIONAL_FIELD_DB_STORAGE_TYPE,
    deployment_type: Optional[str] = OPTIONAL_FIELD_DEPLOYMENT_TYPE_INSTANCE,
    log_delivery_configuration: Optional[
        Dict[str, Any]
    ] = OPTIONAL_FIELD_LOG_DELIVERY_CONFIGURATION,
) -> Dict[str, Any]:
    """Updates a Timestream for InfluxDB DB instance.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_UpdateDbInstance.html

    Returns:
        Details of the updated DB instance.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'UpdateDbInstance is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    ts_influx_client = get_timestream_influxdb_client()

    # Required parameters
    params = {'identifier': identifier}

    # Add optional parameters if provided
    if db_instance_type:
        params['dbInstanceType'] = db_instance_type
    if db_parameter_group_identifier:
        params['dbParameterGroupIdentifier'] = db_parameter_group_identifier
    if port:
        params['port'] = str(port)
    if allocated_storage_gb:
        params['allocatedStorage'] = str(allocated_storage_gb)
    if db_storage_type:
        params['dbStorageType'] = db_storage_type
    if deployment_type:
        params['deploymentType'] = deployment_type
    if log_delivery_configuration:
        params['logDeliveryConfiguration'] = str(log_delivery_configuration)

    try:
        response = ts_influx_client.update_db_instance(**params)
        return response
    except Exception as e:
        logger.error(f'Error updating DB instance: {str(e)}')
        raise e


@mcp.tool(
    name='LsInstancesByStatus',
    description='Returns a list of Timestream for InfluxDB DB instances filtered by status (case-insensitive).',
)
async def list_db_instances_by_status(
    status: str = REQUIRED_FIELD_STATUS,
) -> Dict[str, Any]:
    """Returns a list of Timestream for InfluxDB DB instances filtered by status (case-insensitive).

    This tool paginates through all DB instances and filters them by the provided status
    in a case-insensitive manner.

    Returns:
        A list of Timestream for InfluxDB DB instance summaries matching the specified status.
    """
    ts_influx_client = get_timestream_influxdb_client()

    # Convert status to lowercase for case-insensitive comparison
    status_lower = status.lower()

    # Initialize variables for pagination
    next_token = None
    filtered_instances = []

    try:
        # Paginate through all instances
        while True:
            # Prepare parameters for the API call
            params = {}
            if next_token:
                params['nextToken'] = next_token

            # Call the ListDbInstances API
            response = ts_influx_client.list_db_instances(**params)

            # Filter instances by status (case-insensitive)
            if 'items' in response:
                for instance in response['items']:
                    if (
                        'status' in instance
                        and instance['status'] is not None
                        and instance['status'].lower() == status_lower
                    ):
                        filtered_instances.append(instance)

            # Check if there are more results to fetch
            if 'nextToken' in response and response['nextToken']:
                next_token = response['nextToken']
            else:
                # No more results to fetch
                break

        # Prepare the response
        result = {'items': filtered_instances, 'count': len(filtered_instances)}

        return result
    except Exception as e:
        logger.error(f'Error listing DB instances by status: {str(e)}')
        raise e


@mcp.tool(
    name='ListClustersByStatus',
    description='Returns a list of Timestream for InfluxDB DB clusters filtered by status (case-insensitive).',
)
async def list_db_clusters_by_status(
    status: str = REQUIRED_FIELD_STATUS_CLUSTER,
) -> Dict[str, Any]:
    """Returns a list of Timestream for InfluxDB DB clusters filtered by status (case-insensitive).

    This tool paginates through all DB clusters and filters them by the provided status
    in a case-insensitive manner.

    Returns:
        A list of Timestream for InfluxDB DB cluster summaries matching the specified status.
    """
    ts_influx_client = get_timestream_influxdb_client()

    # Convert status to lowercase for case-insensitive comparison
    status_lower = status.lower()

    # Initialize variables for pagination
    next_token = None
    filtered_clusters = []

    try:
        # Paginate through all clusters
        while True:
            # Prepare parameters for the API call
            params = {}
            if next_token:
                params['nextToken'] = next_token

            # Call the ListDbClusters API
            response = ts_influx_client.list_db_clusters(**params)

            # Filter clusters by status (case-insensitive)
            if 'items' in response:
                for cluster in response['items']:
                    if (
                        'status' in cluster
                        and cluster['status'] is not None
                        and cluster['status'].lower() == status_lower
                    ):
                        filtered_clusters.append(cluster)

            # Check if there are more results to fetch
            if 'nextToken' in response and response['nextToken']:
                next_token = response['nextToken']
            else:
                # No more results to fetch
                break

        # Prepare the response
        result = {'items': filtered_clusters, 'count': len(filtered_clusters)}

        return result
    except Exception as e:
        logger.error(f'Error listing DB clusters by status: {str(e)}')
        raise e


@mcp.tool(
    name='CreateDbParamGroup',
    description='Creates a new Timestream for InfluxDB DB parameter group to associate with DB instances.',
)
async def create_db_parameter_group(
    name: str = REQUIRED_FIELD_PARAM_GROUP_NAME,
    description: Optional[str] = OPTIONAL_FIELD_PARAM_GROUP_DESCRIPTION,
    parameters: Optional[Dict[str, Any]] = OPTIONAL_FIELD_PARAMETERS,
    tags: Optional[Dict[str, str]] = OPTIONAL_FIELD_TAGS,
) -> Dict[str, Any]:
    """Creates a new Timestream for InfluxDB DB parameter group to associate with DB instances.

    API reference: https://docs.aws.amazon.com/ts-influxdb/latest/ts-influxdb-api/API_CreateDbParameterGroup.html

    Returns:
        Details of the created DB parameter group.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'CreateDbParamGroup is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    ts_influx_client = get_timestream_influxdb_client()

    # Required parameters
    params = {'name': name}

    # Add optional parameters if provided
    if description:
        params['description'] = description
    if parameters:
        params['parameters'] = str(parameters)
    if tags:
        tag_list = [{'Key': k, 'Value': v} for k, v in tags.items()]
        params['tags'] = str(tag_list)

    try:
        response = ts_influx_client.create_db_parameter_group(**params)
        return response
    except Exception as e:
        logger.error(f'Error creating DB parameter group: {str(e)}')
        raise e


@mcp.tool(name='InfluxDBWritePoints', description='Write data points to InfluxDB endpoint.')
async def influxdb_write_points(
    url: Optional[str] = OPTIONAL_FIELD_URL,
    token: Optional[str] = OPTIONAL_FIELD_TOKEN,
    bucket: str = REQUIRED_FIELD_BUCKET_INFLUX,
    org: Optional[str] = OPTIONAL_FIELD_ORG,
    points: List[Dict[str, Any]] = REQUIRED_FIELD_POINTS,
    time_precision: str = OPTIONAL_FIELD_WRITE_PRECISION,
    sync_mode: Optional[str] = OPTIONAL_FIELD_SYNC_MODE,
    verify_ssl: bool = OPTIONAL_FIELD_VERIFY_SSL,
) -> Dict[str, Any]:
    """Write data points to InfluxDB.

        Example of points:
        [
           {
             "measurement": "my_measurement",
             "tags": {"location": "Prague"},
             "fields": {"temperature": 25.3}
             "time": "2025-06-06T19:00:00Z"
            }
        ]

    Returns:
        Status of the write operation.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'InfluxDBWritePoints is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    resolved_url, resolved_token, resolved_org = resolve_influxdb_config(url, token, org)

    try:
        client = get_influxdb_client(
            url=resolved_url, token=resolved_token, org=resolved_org, verify_ssl=verify_ssl
        )
        if sync_mode and sync_mode.lower() == 'synchronous':
            write_api = client.write_api(write_options=SYNCHRONOUS)
        else:
            write_api = client.write_api(write_options=ASYNCHRONOUS)

        write_precision = getattr(WritePrecision, time_precision.upper())

        # Convert dictionary points to Point objects
        influx_points = []
        for p in points:
            point = Point(p['measurement'])

            # Add tags
            if 'tags' in p:
                for tag_key, tag_value in p['tags'].items():
                    point = point.tag(tag_key, tag_value)

            # Add fields
            if 'fields' in p:
                for field_key, field_value in p['fields'].items():
                    point = point.field(field_key, field_value)

            # Add time if provided. A unix timestamp is in time_precision units, which the
            # Point has to carry: write() does not apply its write_precision to Point objects.
            # A date string is converted to nanoseconds, so none of its digits are dropped.
            if 'time' in p:
                is_unix_timestamp = isinstance(p['time'], int)
                point = point.time(
                    p['time'], write_precision if is_unix_timestamp else WritePrecision.NS
                )

            influx_points.append(point)

        # Write points
        write_api.write(
            bucket=bucket,
            org=resolved_org,
            record=influx_points,
            write_precision=write_precision,
            verify_ssl=verify_ssl,
        )

        # Close client
        client.close()

        return {
            'status': 'success',
            'message': f'Successfully wrote {len(points)} points to InfluxDB',
        }
    except Exception as e:
        logger.error(f'Error writing points to InfluxDB: {str(e)}')
        return {'status': 'error', 'message': str(e)}


@mcp.tool(name='InfluxDBWriteLP', description='Write data in Line Protocol format to InfluxDB.')
async def influxdb_write_line_protocol(
    url: Optional[str] = OPTIONAL_FIELD_URL,
    token: Optional[str] = OPTIONAL_FIELD_TOKEN,
    bucket: str = REQUIRED_FIELD_BUCKET_INFLUX,
    org: Optional[str] = OPTIONAL_FIELD_ORG,
    data_line_protocol: str = REQUIRED_FIELD_DATA_LINE_PROTOCOL,
    time_precision: str = OPTIONAL_FIELD_WRITE_PRECISION,
    sync_mode: str = OPTIONAL_FIELD_SYNC_MODE,
    verify_ssl: bool = OPTIONAL_FIELD_VERIFY_SSL,
) -> Dict[str, Any]:
    """Write data in Line Protocol format to InfluxDB.

    Returns:
        Status of the write operation.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'InfluxDBWriteLineProtocol is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    resolved_url, resolved_token, resolved_org = resolve_influxdb_config(url, token, org)

    try:
        client = get_influxdb_client(
            url=resolved_url, token=resolved_token, org=resolved_org, verify_ssl=verify_ssl
        )

        # Set write mode
        if sync_mode and sync_mode.lower() == 'synchronous':
            write_api = client.write_api(write_options=SYNCHRONOUS)
        else:
            write_api = client.write_api(write_options=ASYNCHRONOUS)

        # Write line protocol
        write_api.write(
            bucket=bucket,
            org=resolved_org,
            record=data_line_protocol,
            write_precision=getattr(WritePrecision, time_precision.upper()),
            verify_ssl=verify_ssl,
        )

        # Close client
        client.close()

        return {
            'status': 'success',
            'message': 'Successfully wrote line protocol data to InfluxDB',
        }
    except Exception as e:
        logger.error(f'Error writing line protocol to InfluxDB: {str(e)}')
        return {'status': 'error', 'message': str(e)}


@mcp.tool(name='InfluxDBQuery', description='Query data from InfluxDB using Flux query language.')
async def influxdb_query(
    url: Optional[str] = OPTIONAL_FIELD_URL,
    token: Optional[str] = OPTIONAL_FIELD_TOKEN,
    org: Optional[str] = OPTIONAL_FIELD_ORG,
    query: str = REQUIRED_FIELD_QUERY,
    verify_ssl: bool = OPTIONAL_FIELD_VERIFY_SSL,
) -> Dict[str, Any]:
    """Query data from InfluxDB using Flux query language.

    Returns:
        Query results in the specified format.
    """
    resolved_url, resolved_token, resolved_org = resolve_influxdb_config(url, token, org)

    try:
        client = get_influxdb_client(
            url=resolved_url, token=resolved_token, org=resolved_org, verify_ssl=verify_ssl
        )
    except Exception as e:
        logger.error(f'Error querying InfluxDB: {str(e)}')
        return {'status': 'error', 'message': str(e)}

    # The client is closed on every path, including a rejected query and an
    # unexpected error from the validation.
    try:
        # In read-only mode, parse the query on the server that will run it and
        # reject it before execution if it can write data or reach the network.
        # A ValueError from the validation is raised to the caller.
        validate_flux_query(query, client)

        try:
            query_api = client.query_api()

            # Return as JSON
            tables = query_api.query(org=resolved_org, query=query)

            # Process the tables into a more usable format
            # System keys that are not tags
            system_keys = {
                'result',
                'table',
                '_start',
                '_stop',
                '_time',
                '_value',
                '_field',
                '_measurement',
            }

            result = []
            for table in tables:
                for record in table.records:
                    values = record.values
                    # Extract tags by filtering out system keys
                    tags = {
                        k: v for k, v in values.items() if k not in system_keys and v is not None
                    }

                    # Read system columns with .get(): not every Flux result has
                    # them. For example, schema.measurements(), v1.measurements()
                    # and buckets() return no _measurement, _field, or _time column,
                    # and the FluxRecord getters raise KeyError for a missing column.
                    record_time = values.get('_time')
                    result.append(
                        {
                            'measurement': values.get('_measurement'),
                            'field': values.get('_field'),
                            'value': values.get('_value'),
                            'time': record_time.isoformat() if record_time else None,
                            'tags': tags,
                        }
                    )

            return {'status': 'success', 'result': result, 'format': 'json'}

        except Exception as e:
            logger.error(f'Error querying InfluxDB: {str(e)}')
            return {'status': 'error', 'message': str(e)}

    finally:
        client.close()


@mcp.tool(name='InfluxDBListBuckets', description='List all buckets in InfluxDB.')
async def influxdb_list_buckets(
    url: Optional[str] = OPTIONAL_FIELD_URL,
    token: Optional[str] = OPTIONAL_FIELD_TOKEN,
    org: Optional[str] = OPTIONAL_FIELD_ORG,
    verify_ssl: bool = OPTIONAL_FIELD_VERIFY_SSL,
) -> Dict[str, Any]:
    """List all buckets in InfluxDB.

    Returns:
        List of buckets with their details.
    """
    resolved_url, resolved_token, resolved_org = resolve_influxdb_config(url, token, org)

    try:
        client = get_influxdb_client(
            url=resolved_url, token=resolved_token, org=resolved_org, verify_ssl=verify_ssl
        )
        buckets_api = client.buckets_api()
        buckets = buckets_api.find_buckets().buckets

        result = []
        for bucket in buckets:
            result.append(
                {
                    'id': bucket.id,
                    'name': bucket.name,
                    'org_id': bucket.org_id,
                    'retention_period': bucket.retention_rules[0].every_seconds
                    if bucket.retention_rules
                    else None,
                    'created_at': bucket.created_at.isoformat() if bucket.created_at else None,
                    'updated_at': bucket.updated_at.isoformat() if bucket.updated_at else None,
                }
            )

        client.close()
        return {'status': 'success', 'buckets': result}

    except Exception as e:
        logger.error(f'Error listing InfluxDB buckets: {str(e)}')
        return {'status': 'error', 'message': str(e)}


@mcp.tool(name='InfluxDBCreateBucket', description='Create a new bucket in InfluxDB.')
async def influxdb_create_bucket(
    bucket_name: str = Field(..., description='The name of the bucket to create.'),
    url: Optional[str] = OPTIONAL_FIELD_URL,
    token: Optional[str] = OPTIONAL_FIELD_TOKEN,
    org: Optional[str] = OPTIONAL_FIELD_ORG,
    retention_seconds: Optional[int] = Field(
        None, description='Retention period in seconds. 0 or None means infinite retention.'
    ),
    description: Optional[str] = Field(None, description='Description of the bucket.'),
    verify_ssl: bool = OPTIONAL_FIELD_VERIFY_SSL,
) -> Dict[str, Any]:
    """Create a new bucket in InfluxDB.

    Returns:
        Details of the created bucket.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'InfluxDBCreateBucket is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    resolved_url, resolved_token, resolved_org = resolve_influxdb_config(url, token, org)

    try:
        client = get_influxdb_client(
            url=resolved_url, token=resolved_token, org=resolved_org, verify_ssl=verify_ssl
        )
        buckets_api = client.buckets_api()

        # Get org ID from org name
        orgs_api = client.organizations_api()
        orgs = orgs_api.find_organizations(org=resolved_org)
        if not orgs:
            raise ValueError(f'Organization "{resolved_org}" not found')
        org_id = orgs[0].id

        retention_rules = []
        if retention_seconds and retention_seconds > 0:
            retention_rules.append(
                BucketRetentionRules(type='expire', every_seconds=retention_seconds)
            )

        bucket = buckets_api.create_bucket(
            bucket_name=bucket_name,
            org_id=org_id,
            retention_rules=retention_rules,
            description=description,
        )

        client.close()
        return {
            'status': 'success',
            'bucket': {
                'id': bucket.id,
                'name': bucket.name,
                'org_id': bucket.org_id,
                'retention_period': bucket.retention_rules[0].every_seconds
                if bucket.retention_rules
                else None,
                'created_at': bucket.created_at.isoformat() if bucket.created_at else None,
            },
        }

    except Exception as e:
        logger.error(f'Error creating InfluxDB bucket: {str(e)}')
        return {'status': 'error', 'message': str(e)}


@mcp.tool(name='InfluxDBListOrgs', description='List all organizations in InfluxDB.')
async def influxdb_list_orgs(
    url: Optional[str] = OPTIONAL_FIELD_URL,
    token: Optional[str] = OPTIONAL_FIELD_TOKEN,
    verify_ssl: bool = OPTIONAL_FIELD_VERIFY_SSL,
) -> Dict[str, Any]:
    """List all organizations in InfluxDB.

    Returns:
        List of organizations with their details.
    """
    resolved_url, resolved_token, _ = resolve_influxdb_config(
        url, token, org=None, require_org=False
    )

    try:
        client = get_influxdb_client(url=resolved_url, token=resolved_token, verify_ssl=verify_ssl)
        orgs_api = client.organizations_api()
        orgs = orgs_api.find_organizations()

        result = []
        for org in orgs:
            result.append(
                {
                    'id': org.id,
                    'name': org.name,
                    'description': org.description,
                    'created_at': org.created_at.isoformat() if org.created_at else None,
                    'updated_at': org.updated_at.isoformat() if org.updated_at else None,
                }
            )

        client.close()
        return {'status': 'success', 'organizations': result}

    except Exception as e:
        logger.error(f'Error listing InfluxDB organizations: {str(e)}')
        return {'status': 'error', 'message': str(e)}


@mcp.tool(name='InfluxDBCreateOrg', description='Create a new organization in InfluxDB.')
async def influxdb_create_org(
    org_name: str = Field(..., description='The name of the organization to create.'),
    url: Optional[str] = OPTIONAL_FIELD_URL,
    token: Optional[str] = OPTIONAL_FIELD_TOKEN,
    verify_ssl: bool = OPTIONAL_FIELD_VERIFY_SSL,
) -> Dict[str, Any]:
    """Create a new organization in InfluxDB.

    Returns:
        Details of the created organization.
    """
    if not ALLOW_WRITE:
        raise Exception(
            'InfluxDBCreateOrg is a write operation and is disabled. '
            'The server operator must set ALLOW_WRITE=true to enable mutating tools.'
        )

    resolved_url, resolved_token, _ = resolve_influxdb_config(
        url, token, org=None, require_org=False
    )

    try:
        client = get_influxdb_client(url=resolved_url, token=resolved_token, verify_ssl=verify_ssl)
        orgs_api = client.organizations_api()

        org = orgs_api.create_organization(name=org_name)

        client.close()
        return {
            'status': 'success',
            'organization': {
                'id': org.id,
                'name': org.name,
                'created_at': org.created_at.isoformat() if org.created_at else None,
            },
        }

    except Exception as e:
        logger.error(f'Error creating InfluxDB organization: {str(e)}')
        return {'status': 'error', 'message': str(e)}


def main():
    """Main entry point for the MCP server application."""
    logger.info('Starting Timestream for InfluxDB MCP Server')
    mcp.run()


if __name__ == '__main__':
    main()

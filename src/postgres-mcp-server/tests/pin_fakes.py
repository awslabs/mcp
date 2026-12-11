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

"""Fakes at the AWS client boundary for the secret-pin tests.

The tests that use these drive the real server code: target resolution,
endpoint matching, express detection, secret selection, the connection map,
the privilege guardrail and the tools. Only AWS (RDS, Secrets Manager, the
RDS Data API) and the Postgres driver are replaced. Every ``boto3.client`` and
``boto3.Session().client`` call is routed to an in-memory fake; a service
without a fake fails the test, so no test can reach real AWS.
"""

import asyncio
import json
from awslabs.postgres_mcp_server import server as server_module
from awslabs.postgres_mcp_server.connection import cp_api_connection
from awslabs.postgres_mcp_server.connection.psycopg_pool_connection import PsycopgPoolConnection
from botocore.exceptions import ClientError
from typing import Any, Callable, Dict, List, Optional, Tuple


REGION = 'us-east-1'
ACCOUNT = '123456789012'
PRIVILEGE_QUERY = server_module.POSTGRES_PRIVILEGE_QUERY

# Role kinds a fake secret or IAM user can log in as.
SUPERUSER = 'superuser'
PLAIN = 'plain'


def secret_arn(name: str) -> str:
    """Build a Secrets Manager ARN in the fake account."""
    return f'arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:{name}'  # pragma: allowlist secret


def client_error(code: str, operation: str) -> ClientError:
    """Build a botocore ClientError with the given code."""
    return ClientError({'Error': {'Code': code, 'Message': code}}, operation)


class _Paginator:
    def __init__(self, pages: Callable[..., List[Dict[str, Any]]]):
        self._pages = pages

    def paginate(self, **kwargs):
        return self._pages(**kwargs)


class FakeRDS:
    """In-memory RDS control plane: clusters, instances and proxies."""

    def __init__(self) -> None:
        """Start with no clusters, instances or proxies."""
        self.clusters: Dict[str, Dict[str, Any]] = {}
        self.instances: List[Dict[str, Any]] = []
        self.proxies: List[Dict[str, Any]] = []
        self.proxy_targets: Dict[str, List[Dict[str, Any]]] = {}
        self.calls: List[Tuple[str, Dict[str, Any]]] = []

    # Builders -----------------------------------------------------------

    def add_aurora_cluster(
        self,
        cluster_id: str,
        *,
        data_api: bool = True,
        readers: int = 1,
        custom_endpoint: bool = True,
        port: int = 5432,
        master_secret: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Add a regular (VPC) Aurora PostgreSQL cluster with a writer and readers."""
        cid = cluster_id.lower()
        props = self._cluster(cid, 'aurora-postgresql', port, master_secret)
        props.update(
            HttpEndpointEnabled=data_api,
            InternetAccessGatewayEnabled=False,
            VPCNetworkingEnabled=True,
            IAMDatabaseAuthenticationEnabled=True,
            CustomEndpoints=[f'{cid}-custom.cluster-custom-abc.{REGION}.rds.amazonaws.com']
            if custom_endpoint
            else [],
        )
        self._add_members(props, 1 + readers, port)
        return props

    def add_express_cluster(self, cluster_id: str, *, port: int = 5432) -> Dict[str, Any]:
        """Add an Aurora express cluster: internet access gateway, no VPC, no secret."""
        cid = cluster_id.lower()
        props = self._cluster(cid, 'aurora-postgresql', port, master_secret=None)
        props.pop('MasterUserSecret', None)
        props.update(
            HttpEndpointEnabled=False,
            InternetAccessGatewayEnabled=True,
            VPCNetworkingEnabled=False,
            IAMDatabaseAuthenticationEnabled=True,
            CustomEndpoints=[],
        )
        self._add_members(props, 1, port)
        return props

    def add_multi_az_cluster(self, cluster_id: str, *, port: int = 5432) -> Dict[str, Any]:
        """Add an RDS Multi-AZ DB cluster (engine postgres, one writer, two readers)."""
        cid = cluster_id.lower()
        props = self._cluster(cid, 'postgres', port, master_secret=None)
        props.update(
            HttpEndpointEnabled=False,
            InternetAccessGatewayEnabled=False,
            VPCNetworkingEnabled=True,
            IAMDatabaseAuthenticationEnabled=True,
            CustomEndpoints=[],
        )
        self._add_members(props, 3, port)
        return props

    def add_instance(
        self,
        instance_id: str,
        *,
        port: int = 5432,
        cluster_id: Optional[str] = None,
        replica_of: Optional[str] = None,
        master_secret: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Add a DB instance (standalone unless ``cluster_id`` is given)."""
        iid = instance_id.lower()
        instance: Dict[str, Any] = {
            'DBInstanceIdentifier': iid,
            'DbiResourceId': f'db-{iid.upper()}',
            'Engine': 'postgres',
            'MasterUsername': 'postgres',
            'Endpoint': {'Address': f'{iid}.abc123.{REGION}.rds.amazonaws.com', 'Port': port},
        }
        if master_secret:
            instance['MasterUserSecret'] = {'SecretArn': master_secret}
        if cluster_id:
            instance['DBClusterIdentifier'] = cluster_id.lower()
        if replica_of:
            instance['ReadReplicaSourceDBInstanceIdentifier'] = replica_of
        self.instances.append(instance)
        return instance

    def add_instance_proxy(
        self, name: str, instance_id: str, *, secret: str = '', iam_auth: str = 'DISABLED'
    ) -> Dict[str, Any]:
        """Add an available RDS Proxy fronting one standalone instance."""
        proxy = {
            'DBProxyName': name,
            'Status': 'available',
            'EngineFamily': 'POSTGRESQL',
            'Endpoint': f'{name}.proxy-abc123.{REGION}.rds.amazonaws.com',
            'Auth': [{'SecretArn': secret, 'IAMAuth': iam_auth, 'UserName': 'app'}],
        }
        self.proxies.append(proxy)
        self.proxy_targets[name] = [
            {
                'Type': 'RDS_INSTANCE',
                'RdsResourceId': instance_id.lower(),
                'TargetHealth': {'State': 'AVAILABLE'},
            }
        ]
        return proxy

    def _cluster(
        self, cid: str, engine: str, port: int, master_secret: Optional[str]
    ) -> Dict[str, Any]:
        props: Dict[str, Any] = {
            'DBClusterIdentifier': cid,
            'DBClusterArn': f'arn:aws:rds:{REGION}:{ACCOUNT}:cluster:{cid}',
            'DbClusterResourceId': f'cluster-{cid.upper()}',
            'Engine': engine,
            'Status': 'available',
            'MasterUsername': 'postgres',
            'MasterUserSecret': {'SecretArn': master_secret or secret_arn(f'rds!cluster-{cid}')},
            'Endpoint': f'{cid}.cluster-abc123.{REGION}.rds.amazonaws.com',
            'ReaderEndpoint': f'{cid}.cluster-ro-abc123.{REGION}.rds.amazonaws.com',
            'Port': port,
            'DBClusterMembers': [],
        }
        self.clusters[cid] = props
        return props

    def _add_members(self, props: Dict[str, Any], count: int, port: int) -> None:
        cid = props['DBClusterIdentifier']
        for n in range(count):
            member = self.add_instance(f'{cid}-instance-{n + 1}', port=port, cluster_id=cid)
            props['DBClusterMembers'].append(
                {
                    'DBInstanceIdentifier': member['DBInstanceIdentifier'],
                    'IsClusterWriter': n == 0,
                }
            )

    def endpoint_of(self, instance_id: str) -> str:
        """Return the endpoint address of an instance added earlier."""
        for instance in self.instances:
            if instance['DBInstanceIdentifier'] == instance_id.lower():
                return instance['Endpoint']['Address']
        raise KeyError(instance_id)

    # boto3 RDS client surface ---------------------------------------------

    def describe_db_clusters(self, DBClusterIdentifier: str = '', **kwargs):  # noqa: N803
        """Return one cluster by identifier (case-insensitive), as RDS does."""
        self.calls.append(('describe_db_clusters', {'DBClusterIdentifier': DBClusterIdentifier}))
        props = self.clusters.get(DBClusterIdentifier.lower())
        if props is None:
            raise client_error('DBClusterNotFoundFault', 'DescribeDBClusters')
        return {'DBClusters': [json.loads(json.dumps(props))]}

    def describe_db_instances(self, DBInstanceIdentifier: str = '', **kwargs):  # noqa: N803
        """Return all instances, or the one named."""
        self.calls.append(
            ('describe_db_instances', {'DBInstanceIdentifier': DBInstanceIdentifier})
        )
        matches = [
            i
            for i in self.instances
            if not DBInstanceIdentifier
            or i['DBInstanceIdentifier'] == DBInstanceIdentifier.lower()
        ]
        if DBInstanceIdentifier and not matches:
            raise client_error('DBInstanceNotFound', 'DescribeDBInstances')
        return {'DBInstances': json.loads(json.dumps(matches))}

    def get_paginator(self, name: str) -> _Paginator:
        """Return a paginator for the RDS list calls the server uses."""
        self.calls.append((f'paginate:{name}', {}))
        if name == 'describe_db_instances':
            return _Paginator(lambda **kw: [self.describe_db_instances()])
        if name == 'describe_db_proxies':
            return _Paginator(lambda **kw: [{'DBProxies': json.loads(json.dumps(self.proxies))}])
        if name == 'describe_db_proxy_targets':
            return _Paginator(
                lambda DBProxyName='', **kw: [{'Targets': self.proxy_targets.get(DBProxyName, [])}]
            )
        if name == 'describe_db_proxy_endpoints':
            return _Paginator(lambda **kw: [{'DBProxyEndpoints': []}])
        raise AssertionError(f'FakeRDS has no paginator {name!r}')

    def proxy_calls(self) -> List[str]:
        """Names of the proxy-related calls made so far."""
        return [name for name, _ in self.calls if 'proxy' in name]


class FakeSecretsManager:
    """In-memory Secrets Manager. Unknown or unreadable ARNs raise AccessDenied."""

    def __init__(self) -> None:
        """Start with no secrets."""
        self.payloads: Dict[str, Dict[str, Any]] = {}
        self.calls: List[str] = []

    def add(
        self, arn: str, username: str, password: str = 'pw'
    ) -> str:  # pragma: allowlist secret
        """Store a username/password secret under ``arn``."""
        self.payloads[arn] = {'username': username, 'password': password}
        return arn

    def get_secret_value(self, SecretId: str, **kwargs):  # noqa: N803
        """Return the stored secret, or raise AccessDenied for an unknown ARN."""
        self.calls.append(SecretId)
        payload = self.payloads.get(SecretId)
        if payload is None:
            raise client_error('AccessDeniedException', 'GetSecretValue')
        return {'SecretString': json.dumps(payload)}


def _privilege_response(kind: str) -> Dict[str, Any]:
    superuser = kind == SUPERUSER
    return {
        'columnMetadata': [
            {'name': 'is_superuser'},
            {'name': 'is_bypassrls'},
            {'name': 'is_rds_superuser'},
        ],
        'records': [
            [
                {'booleanValue': False},
                {'booleanValue': False},
                {'booleanValue': superuser},
            ]
        ],
    }


_QUERY_RESPONSE = {'columnMetadata': [{'name': 'one'}], 'records': [[{'longValue': 1}]]}


class FakeDataAPI:
    """RDS Data API client. Privileges depend on the secret's user."""

    def __init__(self, secrets: FakeSecretsManager, privileges: Dict[str, str]) -> None:
        """Answer from the given secrets and Postgres privileges."""
        self._secrets = secrets
        self._privileges = privileges
        self.calls: List[Dict[str, Any]] = []

    def _kind(self, secret: str) -> str:
        user = self._secrets.payloads.get(secret, {}).get('username', '')
        return self._privileges.get(user, PLAIN)

    def execute_statement(self, **kwargs):
        """Answer the privilege probe for the secret's user; any other SQL returns one row."""
        self.calls.append(kwargs)
        if kwargs.get('sql') == PRIVILEGE_QUERY:
            return _privilege_response(self._kind(kwargs['secretArn']))
        return _QUERY_RESPONSE

    def begin_transaction(self, **kwargs):
        """Start a fake transaction."""
        self.calls.append({'begin_transaction': kwargs})
        return {'transactionId': 'tx-1'}

    def commit_transaction(self, **kwargs):
        """Commit a fake transaction."""
        return {}

    def rollback_transaction(self, **kwargs):
        """Roll back a fake transaction."""
        return {}


class FakePostgres:
    """Replaces PsycopgPoolConnection's pool and queries; keeps its constructor.

    Records which event loop opened each pool, so tests can tell a pool bound
    to a temporary loop from one opened on the serving loop.
    """

    def __init__(self, privileges: Dict[str, str]) -> None:
        """Answer the privilege probe from the given Postgres privileges."""
        self._privileges = privileges
        self.opened: List[Tuple[PsycopgPoolConnection, int]] = []
        self.queries: List[Tuple[PsycopgPoolConnection, str]] = []
        self.fail_connect: Optional[Exception] = None

    def install(self, monkeypatch) -> None:
        """Patch PsycopgPoolConnection so pools and queries stay in memory."""
        fake = self

        async def initialize_pool(conn: PsycopgPoolConnection) -> None:
            if fake.fail_connect is not None:
                raise fake.fail_connect
            if not conn.is_iam_auth:
                conn.user, _ = conn._get_credentials_from_secret(conn.secret_arn, conn.region)
            conn.pool = 'fake-pool'  # type: ignore[assignment]
            fake.opened.append((conn, id(asyncio.get_running_loop())))

        async def execute_query(conn: PsycopgPoolConnection, sql: str, parameters=None):
            if conn.pool is None:
                await initialize_pool(conn)
            fake.queries.append((conn, sql))
            if sql == PRIVILEGE_QUERY:
                return _privilege_response(fake._privileges.get(conn.user, PLAIN))
            return _QUERY_RESPONSE

        async def close(conn: PsycopgPoolConnection) -> None:
            conn.pool = None

        async def check_connection_health(conn: PsycopgPoolConnection) -> bool:
            if conn.pool is None:
                await initialize_pool(conn)
            return True

        monkeypatch.setattr(PsycopgPoolConnection, 'initialize_pool', initialize_pool)
        monkeypatch.setattr(PsycopgPoolConnection, 'execute_query', execute_query)
        monkeypatch.setattr(PsycopgPoolConnection, 'close', close)
        monkeypatch.setattr(
            PsycopgPoolConnection, 'check_connection_health', check_connection_health
        )


class FakeAWS:
    """Bundle of fakes installed for one test."""

    def __init__(self) -> None:
        """Create the fakes; the master user postgres is a superuser."""
        # Postgres user -> role kind; anything not listed is a plain role.
        self.privileges: Dict[str, str] = {'postgres': SUPERUSER}
        self.rds = FakeRDS()
        self.secrets = FakeSecretsManager()
        self.data_api = FakeDataAPI(self.secrets, self.privileges)
        self.pg = FakePostgres(self.privileges)

    def client(self, service: str, *args, **kwargs):
        """Return the fake client for an AWS service, or fail the test."""
        if service == 'rds':
            return self.rds
        if service == 'secretsmanager':
            return self.secrets
        if service == 'rds-data':
            return self.data_api
        raise AssertionError(f'test tried to create a real AWS {service!r} client')

    def install(self, monkeypatch) -> None:
        """Route boto3.client and boto3.Session().client to the fakes."""
        import boto3

        fake = self

        class _Session:
            def __init__(self, *args, **kwargs):
                pass

            def client(self, service_name: str = '', *args, **kwargs):
                return fake.client(service_name or (args[0] if args else ''))

        monkeypatch.setattr(boto3, 'client', fake.client)
        monkeypatch.setattr(boto3, 'Session', _Session)
        self.pg.install(monkeypatch)


def cached_connections() -> List[Any]:
    """The connections currently in the server's map (typed loosely for tests)."""
    return list(server_module.db_connection_map.list_connections())


def mark_created_here(rds: 'FakeRDS', cluster_id: str, region: str = REGION) -> None:
    """Record a fake cluster as created by this server process, as create_cluster does."""
    cid = cluster_id.lower()
    server_module.express_clusters_created[(region, cid)] = rds.clusters[cid][
        'DbClusterResourceId'
    ]


def reset_server_state() -> None:
    """Put the server's module-level state back to a clean default."""
    server_module.db_connection_map.map.clear()
    server_module.configured_secret_arns.clear()
    server_module.express_clusters_created.clear()
    server_module.privilege_check_policy = server_module.PRIVILEGE_CHECK_WARN
    server_module.readonly_query = True
    server_module.configured_rds_proxy_mode = server_module.RDS_PROXY_OFF
    server_module.async_job_status.clear()
    with cp_api_connection._proxy_lookup_cache_lock:
        cp_api_connection._proxy_lookup_cache.clear()

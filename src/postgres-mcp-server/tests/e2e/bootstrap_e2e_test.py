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

r"""End-to-end test for the create_cluster least-privilege bootstrap (T10).

Runs the REAL ``server.bootstrap_low_privilege_connection`` against an EXISTING
Aurora PostgreSQL cluster you specify. The bootstrap does not care whether the
cluster was just created or pre-existing: it provisions the ``mcp_app`` role,
stores its credentials in Secrets Manager, validates it, and caches only that
connection. This exercises the real provisioning, grant set, validation, and
secret handling against a live database, then tears down the role and secret it
created.

Not run in CI (it reads/writes real AWS resources). It asserts the functional
requirements of docs/design/create-cluster-least-privilege-bootstrap.md:

  FR1  mcp_app exists after bootstrap.
  FR2/FR3  the cached connection is mcp_app (SELECT current_user), not the master;
           the transient master connection is never placed in db_connection_map.
  FR4  mcp_app is read/write and DB-scoped only: CREATE/INSERT/SELECT/UPDATE/
       DELETE/DROP succeed, and pg_roles shows no server-level privilege.
  FR5/FR8  the low-priv connection passed validate_connection; a fresh master
           connection is still rejected under --privilege_check=enforce.
  FR6  the mcp/<cluster_identifier>/app secret exists in Secrets Manager.

The FR9 fail-closed path and FR7 no-password-in-logs are covered by the unit
tests in tests/test_create_cluster_bootstrap.py (the live suite cannot force a
bootstrap failure reliably, and log capture is a unit concern).

Prerequisites:
  * Live AWS credentials for the cluster's account and region.
  * connection-method ``pgwire``: network reachability to the DB on its port.
    connection-method ``RDS_API``: the cluster's Data API (HTTP endpoint) enabled;
    no DB network path required.

Example (the ken-apg17 cluster):

  python tests/e2e/bootstrap_e2e_test.py \\
    --region us-west-2 \\
    --cluster-identifier ken-apg17 \\
    --db-endpoint ken-apg17-instance-1.ctgfg6yyo9df.us-west-2.rds.amazonaws.com \\
    --database postgres \\
    --connection-method pgwire \\
    --master-secret-arn arn:aws:secretsmanager:us-west-2:617648927299:secret:rds!cluster-ef65bdad-7a22-42b5-873c-7a122d238a19-gkYv6k
"""

import argparse
import asyncio
import sys
import uuid
from awslabs.postgres_mcp_server import server
from awslabs.postgres_mcp_server.connection.db_connection_map import ConnectionMethod, DatabaseType
from awslabs.postgres_mcp_server.connection.psycopg_pool_connection import PsycopgPoolConnection
from awslabs.postgres_mcp_server.connection.rds_api_connection import RDSDataAPIConnection


_PASSED = []
_FAILED = []


def _sanitize_log_detail(detail: str) -> str:
    """Redact secret-related detail before printing test output."""
    if not detail:
        return detail

    lower_detail = detail.lower()
    if (
        'secret' in lower_detail
        or 'arn:aws:secretsmanager' in lower_detail
        or ('mcp/' in lower_detail and '/app' in lower_detail)
    ):
        return '[REDACTED]'

    return detail


def _check(name: str, ok: bool, detail: str = ''):
    """Record and print one assertion result."""
    (_PASSED if ok else _FAILED).append(name)
    safe_detail = _sanitize_log_detail(detail)
    print(f'  [{"PASS" if ok else "FAIL"}] {name}{" -- " + safe_detail if safe_detail else ""}')


async def _rows(conn, sql):
    """Run a query on a connection and return normalized list-of-dict rows."""
    return server.parse_execute_response(await conn.execute_query(sql))


def _build_master(args, master_secret_arn: str, cluster_props: dict):
    """Build a transient, write-capable master connection (never cached)."""
    if args.connection_method == 'RDS_API':
        return RDSDataAPIConnection(
            cluster_arn=cluster_props.get('DBClusterArn', ''),
            secret_arn=master_secret_arn,
            database=args.database,
            region=args.region,
            readonly=False,
        )
    return PsycopgPoolConnection(
        host=args.db_endpoint,
        port=args.port,
        database=args.database,
        readonly=False,
        secret_arn=master_secret_arn,
        db_user='',
        region=args.region,
        is_iam_auth=False,
        ca_bundle_path=server.configured_ca_bundle,
        sslmode=server.configured_sslmode,
    )


async def run(args):
    """Run the bootstrap e2e against the existing cluster and assert FR1-FR8."""
    # Low-priv connection must be write-capable so FR4 writes work; validate under
    # the strictest policy so FR5/FR8 are meaningful.
    server.readonly_query = False
    server.privilege_check_policy = 'enforce'
    server.configured_secret_arns = {}

    low_priv_method = (
        ConnectionMethod.RDS_API
        if args.connection_method == 'RDS_API'
        else ConnectionMethod.PG_WIRE_PROTOCOL
    )

    cluster_props = server.internal_get_cluster_properties(
        cluster_identifier=args.cluster_identifier, region=args.region
    )
    master_secret_arn = args.master_secret_arn or cluster_props.get('MasterUserSecret', {}).get(
        'SecretArn', ''
    )
    if not master_secret_arn:
        raise SystemExit('No master secret ARN provided or resolvable from the cluster.')

    secret_name = server._app_secret_name(args.cluster_identifier)
    low_priv = None
    print(f'Bootstrapping {server.LOW_PRIV_ROLE_NAME} on cluster {args.cluster_identifier} ...')
    try:
        master = _build_master(args, master_secret_arn, cluster_props)
        low_priv = await server.bootstrap_low_privilege_connection(
            region=args.region,
            database_type=DatabaseType.APG,
            low_priv_connection_method=low_priv_method,
            cluster_identifier=args.cluster_identifier,
            db_endpoint=args.db_endpoint,
            port=args.port,
            database=args.database,
            master_connection=master,
        )

        # FR1: role exists.
        rows = await _rows(low_priv, "SELECT 1 AS ok FROM pg_roles WHERE rolname = 'mcp_app'")
        _check('FR1 mcp_app role exists', bool(rows))

        # FR2/FR3: the cached connection is mcp_app, not the master; master not cached.
        rows = await _rows(low_priv, 'SELECT current_user AS u')
        current_user = rows[0]['u'] if rows else None
        _check(
            'FR2/FR3 cached connection is mcp_app',
            current_user == 'mcp_app',
            f'current_user={current_user}',
        )
        _check(
            'FR2 master connection not cached',
            master not in server.db_connection_map.list_connections(),
        )

        # FR4: read/write works and no server-level privilege.
        tmp = f'mcp_app_e2e_{uuid.uuid4().hex[:8]}'
        await low_priv.execute_query(f'CREATE TABLE {tmp} (id int)')
        await low_priv.execute_query(f'INSERT INTO {tmp} VALUES (1)')
        sel = await _rows(low_priv, f'SELECT id FROM {tmp}')
        await low_priv.execute_query(f'UPDATE {tmp} SET id = 2')
        await low_priv.execute_query(f'DELETE FROM {tmp}')
        await low_priv.execute_query(f'DROP TABLE {tmp}')
        _check(
            'FR4 read/write (create/insert/select/update/delete/drop)',
            bool(sel) and sel[0]['id'] == 1,
        )

        flags = await _rows(
            low_priv,
            'SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls '
            "FROM pg_roles WHERE rolname = 'mcp_app'",
        )
        f = flags[0] if flags else {}
        no_server_priv = f and not any(
            bool(f.get(k))
            for k in ('rolsuper', 'rolcreatedb', 'rolcreaterole', 'rolreplication', 'rolbypassrls')
        )
        _check('FR4 no server-level privilege', bool(no_server_priv), str(f))

        rds_member = await _rows(
            low_priv,
            "SELECT pg_has_role('mcp_app', 'rds_superuser', 'MEMBER') AS m "
            "WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rds_superuser')",
        )
        _check(
            'FR5 mcp_app is not an rds_superuser member',
            not rds_member or not rds_member[0].get('m'),
        )

        # FR8: bootstrap already validated low_priv (we got here). FR5: a fresh
        # master connection is still rejected under enforce.
        fresh_master = _build_master(args, master_secret_arn, cluster_props)
        if isinstance(fresh_master, PsycopgPoolConnection):
            await fresh_master.initialize_pool()
        master_rejected = False
        try:
            await server.validate_connection(fresh_master, 'enforce')
        except server.ConnectionValidationError:
            master_rejected = True
        finally:
            await fresh_master.close()
        _check('FR5/FR8 master rejected under enforce; low-priv accepted', master_rejected)

        # FR6: the app secret exists.
        try:
            server._secretsmanager_client(args.region).describe_secret(SecretId=secret_name)
            secret_ok = True
        except Exception:
            secret_ok = False
        _check('FR6 Secrets Manager secret mcp/<cluster>/app exists', secret_ok, secret_name)

    finally:
        # Teardown: drop the role and delete the secret this test created.
        print('Tearing down (drop mcp_app, delete secret) ...')
        try:
            cleanup_master = _build_master(args, master_secret_arn, cluster_props)
            if isinstance(cleanup_master, PsycopgPoolConnection):
                await cleanup_master.initialize_pool()
            for stmt in server._teardown_role_statements(args.database, server.LOW_PRIV_ROLE_NAME):
                try:
                    await cleanup_master.execute_query(stmt)
                except Exception as e:
                    print(f'  (teardown step skipped: {type(e).__name__})')
            await cleanup_master.close()
        except Exception as e:
            print(f'  (teardown master connection failed: {type(e).__name__}: {e})')
        server._best_effort_delete_app_secret(args.region, secret_name)
        if low_priv is not None:
            try:
                await low_priv.close()
            except Exception as e:
                print(f'  (low-priv close skipped: {type(e).__name__}: {e})')

    print(f'\n{len(_PASSED)} passed, {len(_FAILED)} failed')
    if _FAILED:
        print('FAILED: ' + ', '.join(_FAILED))
        sys.exit(1)


def parse_args():
    """Parse command-line arguments."""
    p = argparse.ArgumentParser(description='E2E for the create_cluster least-privilege bootstrap')
    p.add_argument('--region', required=True)
    p.add_argument('--cluster-identifier', dest='cluster_identifier', required=True)
    p.add_argument('--db-endpoint', dest='db_endpoint', required=True)
    p.add_argument('--port', type=int, default=5432)
    p.add_argument('--database', required=True)
    p.add_argument(
        '--connection-method',
        dest='connection_method',
        choices=['pgwire', 'RDS_API'],
        default='pgwire',
    )
    p.add_argument(
        '--master-secret-arn',
        dest='master_secret_arn',
        default='',
        help='Master secret ARN; if omitted, resolved from the cluster metadata.',
    )
    return p.parse_args()


if __name__ == '__main__':
    asyncio.run(run(parse_args()))

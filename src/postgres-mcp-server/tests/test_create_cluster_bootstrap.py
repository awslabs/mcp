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

"""Unit tests for the create_cluster least-privilege bootstrap.

Covers docs/design/create-cluster-least-privilege-bootstrap.md: the mcp_app role
is provisioned (FR1/FR4), only its validated connection is cached and the master
is never cached (FR2/FR3/FR8), credentials go through Secrets Manager (FR6), the
password never reaches the logs (FR7), and a bootstrap failure caches nothing and
cleans up (FR9). The live end-to-end coverage (T10) runs in tests/e2e; these tests
mock AWS and the DB to exercise the orchestration logic.
"""

import pytest
from awslabs.postgres_mcp_server import server
from awslabs.postgres_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
    DatabaseType,
    DBConnectionMap,
)
from loguru import logger


class _FakeMaster:
    """Stand-in for the transient master connection (not a PsycopgPoolConnection)."""

    def __init__(self):
        self.executed = []
        self.closed = False

    async def execute_query(self, sql, parameters=None):
        self.executed.append(sql)
        return {}

    async def close(self):
        self.closed = True


class _FakeLowPriv:
    """Stand-in for the cached low-privilege connection."""

    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


@pytest.fixture
def isolated_globals(monkeypatch):
    """Give each test a fresh connection map and secret-override dict."""
    fresh_map = DBConnectionMap()
    monkeypatch.setattr(server, 'db_connection_map', fresh_map)
    monkeypatch.setattr(server, 'configured_secret_arns', {})
    monkeypatch.setattr(server, 'privilege_check_policy', 'enforce')
    return fresh_map


# --- Pure helpers ----------------------------------------------------------


def test_app_secret_name_is_fixed_convention():
    """The secret name follows the fixed mcp/<cluster>/app convention (FR6)."""
    assert server._app_secret_name('my-cluster') == 'mcp/my-cluster/app'


def test_generated_password_is_strong_and_literal_safe():
    """Generated passwords are 32 alnum chars, unique, and SQL/JSON-literal safe (FR6)."""
    seen = set()
    for _ in range(200):
        pw = server._generate_role_password()
        assert len(pw) == 32
        # no single quote / double quote / backslash -> safe in SQL literal + JSON
        assert not (set(pw) & set('\'"\\'))
        assert pw.isalnum()
        seen.add(pw)
    assert len(seen) > 190  # effectively always unique


def test_scram_verifier_format_and_determinism():
    """The SCRAM-SHA-256 verifier matches PostgreSQL's format and is salt-driven.

    (Correctness against real PostgreSQL is validated out-of-band: a role created
    with this verifier authenticates with the plaintext over SCRAM.)
    """
    import base64

    salt = b'0123456789abcdef'  # 16 bytes
    v = server._scram_sha256_verifier('pw-123', salt=salt)
    assert v.startswith('SCRAM-SHA-256$')
    iter_salt, keys = v[len('SCRAM-SHA-256$') :].split('$', 1)
    iters, salt_b64 = iter_salt.split(':', 1)
    stored_b64, server_b64 = keys.split(':', 1)
    assert iters == '4096'
    assert base64.b64decode(salt_b64) == salt
    assert len(base64.b64decode(stored_b64)) == 32  # SHA-256 StoredKey
    assert len(base64.b64decode(server_b64)) == 32  # HMAC-SHA-256 ServerKey
    # deterministic for a fixed salt; a random salt differs; literal-safe
    assert server._scram_sha256_verifier('pw-123', salt=salt) == v
    assert server._scram_sha256_verifier('pw-123') != v
    assert "'" not in v and '\\' not in v


def test_scram_verifier_known_answer():
    """Regression anchor: fixed password+salt -> exact verifier.

    The value was produced by this helper and independently confirmed against real
    PostgreSQL 16.4 (a role created from it authenticates with the plaintext over
    SCRAM), so a future change to the key derivation that the format test would miss
    (e.g. swapping the Client/Server key labels) fails here.
    """
    expected = (
        'SCRAM-SHA-256$4096:MDEyMzQ1Njc4OWFiY2RlZg=='
        '$nQpbZ77WudtqufPwikHXGRt6g2QJ4zns8bZLw273DRM='
        ':jn2amWP1q1h+jgjy0YTO14S6/F02SV7taipOeB7ef20='
    )
    assert server._scram_sha256_verifier('pencil', salt=b'0123456789abcdef') == expected


def test_scram_verifier_rejects_non_ascii_password():
    """Non-ASCII passwords are rejected (SASLprep not applied -> would mismatch PG)."""
    with pytest.raises(ValueError):
        server._scram_sha256_verifier('p\u00e9ncil')


def test_bootstrap_statements_are_readwrite_db_scoped_only():
    """Provisioning DDL grants DB-scoped read/write and no server-level privilege (FR4/FR5)."""
    stmts = server._bootstrap_role_statements('mydb', 'mcp_app', 'PWD123')
    joined = '\n'.join(stmts)
    # idempotent create/rotate
    assert 'CREATE ROLE "mcp_app" LOGIN PASSWORD' in joined
    assert 'ALTER ROLE "mcp_app" LOGIN PASSWORD' in joined
    # the DDL carries a SCRAM verifier, never the plaintext password
    assert 'SCRAM-SHA-256$' in joined
    assert 'PWD123' not in joined
    # FR4 read/write, DB-scoped grants
    assert 'GRANT CONNECT ON DATABASE "mydb" TO "mcp_app"' in joined
    assert 'GRANT USAGE, CREATE ON SCHEMA public TO "mcp_app"' in joined
    assert 'SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public' in joined
    assert 'ALTER DEFAULT PRIVILEGES IN SCHEMA public' in joined
    # FR4/FR5: no server-level privilege of any kind
    for forbidden in ('SUPERUSER', 'CREATEDB', 'CREATEROLE', 'BYPASSRLS', 'REPLICATION'):
        assert forbidden not in joined.upper()
    assert 'rds_superuser' not in joined


# --- Orchestration: success path -------------------------------------------


async def test_bootstrap_success_caches_only_validated_low_priv(isolated_globals, monkeypatch):
    """Success path caches only the validated low-priv connection; master is closed, never cached."""
    master = _FakeMaster()
    low_priv = _FakeLowPriv()
    create_calls = {}
    validated = []

    def fake_create_connection(**kwargs):
        create_calls.update(kwargs)
        return (low_priv, '{}')

    async def fake_validate(conn, policy):
        validated.append((conn, policy))

    monkeypatch.setattr(server, 'internal_create_connection', fake_create_connection)
    monkeypatch.setattr(server, 'validate_connection', fake_validate)
    monkeypatch.setattr(
        server, '_create_or_update_app_secret', lambda *a, **k: 'arn:aws:secret:app'
    )

    result = await server.bootstrap_low_privilege_connection(
        region='us-west-2',
        database_type=DatabaseType.APG,
        low_priv_connection_method=ConnectionMethod.RDS_API,
        cluster_identifier='cl1',
        db_endpoint='cl1.endpoint',
        port=5432,
        database='mydb',
        master_connection=master,
    )

    assert result is low_priv
    # all provisioning DDL ran on the master
    assert any('CREATE ROLE "mcp_app"' in s for s in master.executed)
    assert len(master.executed) == 7
    # app secret registered so run_query resolves to it (precedence over master)
    assert server.configured_secret_arns['cl1'] == 'arn:aws:secret:app'
    # low-priv connection built with the requested method for this cluster
    assert create_calls['connection_method'] == ConnectionMethod.RDS_API
    assert create_calls['cluster_identifier'] == 'cl1'
    # the low-priv connection was validated
    assert validated and validated[0][0] is low_priv
    # master is bootstrap-only: closed, never cached
    assert master.closed is True
    assert master not in isolated_globals.list_connections()


async def test_bootstrap_does_not_log_the_password(isolated_globals, monkeypatch):
    """The generated role password never appears in logs (FR7)."""
    master = _FakeMaster()
    monkeypatch.setattr(server, '_generate_role_password', lambda length=32: 'SENTINELPW123')
    monkeypatch.setattr(server, 'internal_create_connection', lambda **k: (_FakeLowPriv(), '{}'))

    async def fake_validate(conn, policy):
        return None

    monkeypatch.setattr(server, 'validate_connection', fake_validate)
    monkeypatch.setattr(server, '_create_or_update_app_secret', lambda *a, **k: 'arn:x')

    captured = []
    sink_id = logger.add(lambda m: captured.append(str(m)), level='TRACE')
    try:
        await server.bootstrap_low_privilege_connection(
            region='us-west-2',
            database_type=DatabaseType.APG,
            low_priv_connection_method=ConnectionMethod.RDS_API,
            cluster_identifier='cl1',
            db_endpoint='cl1.endpoint',
            port=5432,
            database='mydb',
            master_connection=master,
        )
    finally:
        logger.remove(sink_id)

    assert 'SENTINELPW123' not in ''.join(captured)


# --- Orchestration: fail-closed path (FR9) ---------------------------------


async def test_bootstrap_failure_caches_nothing_and_cleans_up(isolated_globals, monkeypatch):
    """A bootstrap failure caches nothing and best-effort cleans up role + secret (FR9)."""
    master = _FakeMaster()
    low_priv = _FakeLowPriv()
    deleted = []

    monkeypatch.setattr(server, 'internal_create_connection', lambda **k: (low_priv, '{}'))
    monkeypatch.setattr(server, '_create_or_update_app_secret', lambda *a, **k: 'arn:x')
    monkeypatch.setattr(
        server, '_best_effort_delete_app_secret', lambda region, name: deleted.append(name)
    )

    async def failing_validate(conn, policy):
        raise server.ConnectionValidationError('over-privileged')

    monkeypatch.setattr(server, 'validate_connection', failing_validate)

    with pytest.raises(server.ConnectionValidationError):
        await server.bootstrap_low_privilege_connection(
            region='us-west-2',
            database_type=DatabaseType.APG,
            low_priv_connection_method=ConnectionMethod.RDS_API,
            cluster_identifier='cl1',
            db_endpoint='cl1.endpoint',
            port=5432,
            database='mydb',
            master_connection=master,
        )

    # master never cached, always closed (FR2)
    assert master.closed is True
    assert master not in isolated_globals.list_connections()
    # partial low-priv connection evicted and closed; secret entry rolled back
    assert low_priv.closed is True
    assert low_priv not in isolated_globals.list_connections()
    assert 'cl1' not in server.configured_secret_arns
    # best-effort cleanup: DROP ROLE attempted, secret deleted
    assert any('DROP ROLE IF EXISTS "mcp_app"' in s for s in master.executed)
    assert deleted == [server._app_secret_name('cl1')]


async def test_bootstrap_failure_restores_prior_operator_secret_arn(isolated_globals, monkeypatch):
    """A failure must not drop a pre-existing operator --secret_arn entry (restore it)."""
    server.configured_secret_arns['cl1'] = 'arn:operator:preexisting'
    master = _FakeMaster()
    monkeypatch.setattr(server, 'internal_create_connection', lambda **k: (_FakeLowPriv(), '{}'))
    monkeypatch.setattr(server, '_create_or_update_app_secret', lambda *a, **k: 'arn:app')
    monkeypatch.setattr(server, '_best_effort_delete_app_secret', lambda region, name: None)

    async def failing_validate(conn, policy):
        raise server.ConnectionValidationError('over-privileged')

    monkeypatch.setattr(server, 'validate_connection', failing_validate)

    with pytest.raises(server.ConnectionValidationError):
        await server.bootstrap_low_privilege_connection(
            region='us-west-2',
            database_type=DatabaseType.APG,
            low_priv_connection_method=ConnectionMethod.RDS_API,
            cluster_identifier='cl1',
            db_endpoint='cl1.endpoint',
            port=5432,
            database='mydb',
            master_connection=master,
        )

    # the operator's pre-existing entry is restored, not popped
    assert server.configured_secret_arns['cl1'] == 'arn:operator:preexisting'


async def test_bootstrap_success_caches_low_priv_role_not_master(isolated_globals, monkeypatch):
    """Documents the behavior change: after success the cached connection is mcp_app.

    The serverless create path intentionally caches a non-superuser role rather than
    the master, so run_query runs under least privilege (and master-level DDL via
    run_query no longer works -- see create_cluster's docstring / README).
    """
    master = _FakeMaster()
    low_priv = _FakeLowPriv()
    monkeypatch.setattr(server, 'internal_create_connection', lambda **k: (low_priv, '{}'))
    monkeypatch.setattr(server, '_create_or_update_app_secret', lambda *a, **k: 'arn:app')

    async def ok_validate(conn, policy):
        return None

    monkeypatch.setattr(server, 'validate_connection', ok_validate)

    result = await server.bootstrap_low_privilege_connection(
        region='us-west-2',
        database_type=DatabaseType.APG,
        low_priv_connection_method=ConnectionMethod.RDS_API,
        cluster_identifier='cl1',
        db_endpoint='cl1.endpoint',
        port=5432,
        database='mydb',
        master_connection=master,
    )
    # the cached/returned connection is the low-priv role, and the app secret takes
    # precedence for this target so later run_query resolves to mcp_app, not master
    assert result is low_priv
    assert master not in isolated_globals.list_connections()
    assert server.configured_secret_arns['cl1'] == 'arn:app'

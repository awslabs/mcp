# Design: create_cluster least-privilege bootstrap

Status: Draft
Branch: `fix/postgres-create-cluster-bootstrap-privilege` (proposed)
Component: `awslabs.postgres-mcp-server`

> **Decision summary.** `create_cluster` currently caches a connection as the
> cluster **master** (`postgres`, an `rds_superuser` member) and never runs the
> privilege guardrail on it, so under `--privilege_check=enforce` an
> over-privileged connection is cached and reused by `run_query`. The fix: during
> bootstrap, create a dedicated **non-superuser read/write role** (`mcp_app`),
> authenticate it through **Secrets Manager** (no IAM requirement), validate it,
> and make it the **only** cached connection. The master is used transiently and
> never cached. `--privilege_check` default stays `warn`.

## 1. Background and motivation

`create_cluster` → `create_cluster_worker` calls `internal_create_connection(...)`,
which seeds `db_connection_map` with a connection resolved to the cluster's
`MasterUserSecret.SecretArn` — i.e. the master role. The three guardrail call
sites (`validate_connection`) are startup PG-wire, `connect_to_database`'s
newly-created path, and `main` startup; the create_cluster path is not among
them, and `run_query` never checks `effective_is_over_privileged`. So:

- On a brand-new cluster the master is the only role, so the bootstrap connection
  is unavoidably over-privileged.
- Under `enforce` that connection is cached and reused anyway (the guardrail that
  would reject it is never run on this path).
- The cached entry has no TTL; it lives for the server-process lifetime (pool
  refresh at `pool_expiry_min` does not re-validate).

The `server.py` comment already calls this "the known create_cluster bootstrap
gap tracked as a follow-up (validate-on-create with a bootstrap exemption)." This
document is that follow-up.

## 2. Requirements

### Functional

- **FR1 — Always provision a low-privilege role.** On successful cluster creation,
  create_cluster MUST create a dedicated non-superuser login role before reporting
  success, on every create, under every `--privilege_check` policy.
- **FR2 — Master is bootstrap-only, never cached.** The master connection MAY be
  used transiently to create the cluster, the role, and the secret, MUST NOT be
  stored in `db_connection_map`, and MUST be closed after bootstrap. `run_query`
  MUST never be able to retrieve a master connection for a created cluster.
- **FR3 — Only the low-priv connection is cached.** After create_cluster the one
  connection in the pool for that cluster MUST be the low-privilege role.
- **FR4 — Role grants (read/write, DB-scoped only).** The role MUST receive exactly:
  `CONNECT` on the target database; `USAGE` and `CREATE` on schema `public`;
  `SELECT, INSERT, UPDATE, DELETE` on tables; `USAGE` on sequences; and default
  privileges so objects it later creates are usable by it. It MUST own what it
  creates. It MUST NOT receive any server-level privilege (no `CREATEDB`,
  `CREATEROLE`, `REPLICATION`, `BYPASSRLS`, superuser, or `rds_superuser`). Read-only
  is governed by the existing MCP-level read-only setting (`SET TRANSACTION READ
  ONLY` + SQL guard), not by restricting the role.
- **FR5 — Role is not over-privileged.** The role MUST pass `validate_connection`
  (not superuser / `rds_superuser` member / `BYPASSRLS`), so `enforce` accepts it.
- **FR6 — Credentials via Secrets Manager (no IAM).** create_cluster MUST generate a
  strong password, create the role with `CREATE ROLE ... LOGIN PASSWORD`, and store
  username+password in a Secrets Manager secret. The cached connection MUST
  authenticate as the low-priv role through the existing credential-manager path,
  and that secret MUST take precedence over the cluster master secret for this
  target. **Fixed naming:** role `mcp_app`; secret `mcp/<cluster_identifier>/app`.
  IAM DB auth is NOT required or enabled by this feature.
- **FR7 — No credential through the tool API.** The generated password MUST NOT
  appear in tool arguments, responses, or logs. It exists only in server memory
  during bootstrap and in Secrets Manager afterward.
- **FR8 — Validate the low-priv connection.** Before caching, run
  `validate_connection` on the low-priv connection with the server policy; it MUST
  pass (sets `effective_is_over_privileged = False`), preserving the invariant that
  `run_query` only ever uses a validated connection.
- **FR9 — Fail closed on bootstrap failure.** If role creation, grant, secret
  creation, connection, or validation fails, create_cluster MUST report failure,
  cache **no** connection, and MUST NOT fall back to caching the master. It MUST
  make a best-effort cleanup of the partially created role and secret.
- **FR10 — Policy unchanged.** `--privilege_check` default stays `warn` and remains
  server-wide. With FR1–FR8 the create path has no over-privileged cached
  connection under `warn`, `enforce`, or `off`.
- **FR11 — Express is excluded (IAM/PAM-only).** The express path MUST NOT run the
  bootstrap. Express Aurora clusters authenticate only through PAM/IAM — their
  `pg_hba` rejects native password logins (verified: a password login for a
  provisioned role fails with `PAM authentication failed`), so the Secrets Manager
  credential model this feature uses cannot authenticate a provisioned role on
  express, and an express cluster has no role other than its IAM master
  (`postgres`, an rds_superuser member). Express therefore keeps its existing
  behavior: cache the master IAM connection. Consequence: under
  `--privilege_check=enforce` the express create path still connects as the
  over-privileged master — the create_cluster gap is closed for the **serverless
  path only**. Operators who need least privilege on express must connect with a
  dedicated role via `connect_to_database`. (Least privilege on express would
  require IAM — `GRANT rds_iam` plus an `rds-db:connect` policy — which this
  feature deliberately does not use.)

### Non-functional / security

- **NFR1 — No credential in the model or logs** (FR7); secret handled server-side only.
- **NFR2 — TLS.** Any PG-wire connection uses the server's existing `verify-full` posture.
- **NFR3 — Least blast radius on partial failure.** A failed bootstrap leaves no
  usable cached connection and no half-provisioned role reachable via the MCP.

### Non-goals

- True per-table/application-scoped least privilege (DB-level non-superuser read/write role).
- Changing the default policy or making `--privilege_check` per-cluster.
- IAM database authentication.
- Least privilege on the express create path — express is IAM/PAM-only, so this
  feature excludes it and express keeps caching the master IAM connection (FR11).
- Cluster rollback when bootstrap fails after the cluster exists; auto-deletion of
  the secret on normal cluster deletion.

## 3. Current flow (what exists)

**Serverless / normal** (`create_cluster_worker`):
1. `internal_create_serverless_cluster(...)` → cluster with `ManageMasterUserPassword=True`;
   returns `MasterUsername`, `Endpoint`, `DbClusterResourceId`, master secret.
2. `setup_aurora_iam_policy_for_current_user(db_user=MasterUsername, …)`.
3. `internal_create_connection(..., connection_method=RDS_API)` → resolves the
   **master** secret and **caches** the connection. ← the gap.

**Express** (`create_cluster`, inline): create express cluster → get properties →
IAM policy → `internal_create_connection(..., PG_WIRE_IAM_PROTOCOL)` caches the
master connection. (Express sets `connection_method` from
`with_express_configuration`, never from `enable_iam_auth`.)

## 4. Target flow

Only the **serverless** path runs the bootstrap. Express is excluded (FR11:
IAM/PAM-only, no password auth) and keeps its existing behavior — it still caches
the master IAM connection via `internal_create_connection(..., PG_WIRE_IAM_PROTOCOL)`.

The serverless path runs one bootstrap routine, `bootstrap_low_privilege_connection(...)`,
after the cluster exists and its endpoint is connectable:

1. **Open a transient master connection — not cached.** Resolve the master secret
   (`MasterUserSecret.SecretArn` via describe) and build a connection object
   **without** inserting it into `db_connection_map`, with `readonly_query=False`
   (so DDL runs regardless of the server's read-only setting). See §5.1.
2. **Generate a strong password** (§5.4) for `mcp_app`.
3. **Provision the role as master** (§5.2), idempotently (role may already exist on
   a re-run): create/alter `mcp_app` with the generated password and the FR4 grants.
4. **Create or update the Secrets Manager secret** `mcp/<cluster_identifier>/app`
   (§5.3) holding `{username: mcp_app, password, engine, host, port, dbname}`.
5. **Register the secret for this target** so connection resolution picks it over
   the master secret: set `configured_secret_arns[<target key>] = <app secret arn>`
   (resolution priority step 1 — see `internal_create_connection` docstring).
6. **Create the low-priv connection** via `internal_create_connection(...)` using the
   same transport as the path (serverless → `RDS_API`/Data API; express →
   `PG_WIRE_PROTOCOL` with the secret, **not** IAM), with `readonly_query` following
   the server setting. This caches the low-priv connection.
7. **Validate** it with `validate_connection(conn, privilege_check_policy)` (FR8).
8. **Close the transient master connection.**

On **any** failure in 1–7: do not cache a master connection (remove by object
identity if one leaked in); best-effort `DROP ROLE mcp_app` and delete the app
secret; close any open connections; mark the job failed (FR9).

## 5. Components / changes

### 5.1 Non-caching master connection
`internal_create_connection` currently builds **and** caches (`db_connection_map.set`).
Add a way to obtain a connection object without caching — either a `cache: bool =
True` parameter, or a lower-level builder the caching path also calls. The master
bootstrap uses the non-caching form; the low-priv connection uses the caching form.
The master handle is local, closed in step 8, and never reachable by `run_query`.

### 5.2 Bootstrap SQL (run as master, write-capable)
Executed on the transient master connection (bypasses the `run_query` SQL guard by
construction — this is server-authored bootstrap, not caller input):

```
-- idempotent role create (no CREATE ROLE IF NOT EXISTS in PG): catch the
-- duplicate and rotate the password, so the role name is only ever a quoted
-- identifier, never a string literal. '<verifier>' is the SCRAM-SHA-256 verifier.
DO $$ BEGIN
  CREATE ROLE "mcp_app" LOGIN PASSWORD '<verifier>';
EXCEPTION WHEN duplicate_object THEN
  ALTER ROLE "mcp_app" LOGIN PASSWORD '<verifier>';
END $$;
GRANT CONNECT ON DATABASE <db> TO mcp_app;
GRANT USAGE, CREATE ON SCHEMA public TO mcp_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO mcp_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO mcp_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO mcp_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT USAGE ON SEQUENCES TO mcp_app;
```

Role passwords cannot be bound parameters, so the SCRAM verifier is interpolated
as a single-quoted literal; it is base64 plus a fixed prefix and cannot contain a
quote. The role name must match `[a-z_][a-z0-9_]{0,62}`, because quoting it as an
identifier does not stop a `$$` from ending the `DO` body; the database name goes
through identifier quoting. The provisioning statements MUST NOT be logged (§5.5).

### 5.3 Secrets Manager secret
Create `mcp/<cluster_identifier>/app` with the standard RDS secret shape the
connector reads (`username`, `password`, plus `engine`/`host`/`port`/`dbname`). If
the secret already exists (re-run), update its value rather than failing. Record
the returned ARN for step 5.

### 5.4 Password generation
Generate with the `secrets` module, length ≥ 24, from a charset that is valid in a
PG password and safe in a SQL string literal and JSON (avoid quotes/backslash). Meet
RDS password constraints. The value lives only in memory and in Secrets Manager.

### 5.5 Logging / secret hygiene
The bootstrap DDL in §5.2 and the secret payload MUST never be logged. Log role
creation as a fixed message (`provisioned low-privilege role mcp_app`) with no SQL
text and no password. Confirm no DEBUG path echoes the bootstrap SQL.

### 5.6 Read/write vs read-only
- Master bootstrap connection: `readonly_query=False` (DDL must run even when the
  server is in read-only mode).
- Low-priv cached connection: `readonly_query` follows the server setting, so
  `run_query` enforces read-only exactly as for any other connection (the role is
  read/write-capable per FR4, but a read-only server still blocks writes via
  `SET TRANSACTION READ ONLY` + the SQL guard).

### 5.7 Idempotency
Re-running create_cluster for the same cluster must not hard-fail on an existing
role or secret: role create is guarded (§5.2); secret create falls back to update
(§5.3). Password is rotated to the freshly generated value on each run, and the
secret is updated to match.

## 6. Failure handling (FR9)

Wrap bootstrap in try/except. On failure: remove any leaked connection from the map
by object identity, close open connections (master and any partial low-priv),
best-effort `DROP ROLE mcp_app` (if the master connection is still usable) and
best-effort delete the app secret, set the job state to `failed` with a
non-sensitive message. Never cache the master. The cluster itself is left as-is
(cluster rollback is out of scope).

## 7. Security considerations

- No credential crosses the tool boundary or the logs (FR7/NFR1/§5.5).
- Low-priv role passes the guardrail, so `run_query` runs under least privilege;
  the master is never reachable from `run_query` (FR2).
- TLS unchanged (`verify-full`); Data API path preserved for serverless (no new
  network or IAM-write requirement).
- The guardrail only checks superuser/`rds_superuser`/`BYPASSRLS`; FR4 grants are a
  DB-level read/write role, deliberately not a task-scoped minimal role — this is a
  stated non-goal, not an oversight.
- `mcp_app` cannot escalate: it has no `CREATEROLE`/`CREATEDB`/membership, so a
  `SECURITY DEFINER` function it creates runs as `mcp_app`, not a superior role.
- **Plaintext password never appears in the DDL (SCRAM pre-hash).** Role passwords
  cannot be bound parameters, so the naive form would send `CREATE ROLE mcp_app LOGIN
  PASSWORD '<plaintext>'` as the `sql` field of `rds-data:ExecuteStatement`, where
  request logging could capture it. Instead, `_scram_sha256_verifier` computes a
  PostgreSQL `SCRAM-SHA-256` verifier in the server and the DDL carries only that
  (non-reversible) verifier; Postgres stores it verbatim, and the client still
  authenticates with the plaintext from the Secrets Manager secret, so behavior is
  unchanged (Postgres already stores passwords as SCRAM verifiers). Validated against
  real PostgreSQL 16.4: a role created from the verifier authenticates with the
  plaintext over SCRAM, and a wrong password is rejected. The generated password is
  in server memory and Secrets Manager only — never in the SQL.
- **Residual — the fix is path-specific.** `run_query` still does not itself check
  `effective_is_over_privileged`; the gap is closed by ensuring the *cached*
  connection is the validated low-priv one. A future seeding path that caches an
  over-privileged connection would still be reused. A universal fix (run_query
  refusing an unvalidated/over-privileged connection) is out of scope here.
- **Residual — the `mcp_app` secret is static/unmanaged.** No rotation, no resource
  policy; any principal with `secretsmanager` access in the account can read it, and
  the password changes only on a `create_cluster` re-run. Operators own its lifecycle.

## 8. Testing strategy

- **Unit (mocked AWS + DB):** master connection is created non-cached and closed;
  after success only the `mcp_app` connection is in `db_connection_map`;
  `validate_connection` is invoked on it; bootstrap failure caches nothing and
  triggers best-effort cleanup (FR9); password/secret never appear in logs (capture
  and assert); re-run updates rather than fails (idempotency).
- **End-to-end (live) — every FR is covered here.** The live suite
  `tests/e2e/e2e_integration_test.py` (via `tests/e2e/run_e2e.sh`) creates, exercises,
  and tears down real Aurora clusters. A new
  bootstrap section asserts one check per functional requirement (FR1–FR8, FR10),
  across both cluster kinds and under `--privilege_check` = `off` / `warn` / `enforce`,
  and the teardown additionally deletes the `mcp/<cluster_identifier>/app` secret so no
  orphan remains. The exact FR→assertion mapping is listed as task T10. The one
  exception is the **FR9 bootstrap-failure negative path**, which the live suite cannot
  force reliably against real AWS; it is covered by the T7 unit tests with injected
  failures (noted as task T11).

## 9. Docs / CHANGELOG impact

- README: document that create_cluster provisions `mcp_app` and the
  `mcp/<cluster_identifier>/app` secret, that the secret is **not** auto-deleted when
  the cluster is deleted out of band (operator cleans it up), and that the connection
  used after create_cluster is the low-privilege role.
- CHANGELOG: Security entry describing the closed bootstrap gap.

## 10. Open implementation risks

- **Cluster readiness timing:** bootstrap must wait until the endpoint is
  connectable; reuse any existing waiter in `internal_create_serverless_cluster`
  rather than connecting immediately.
- **Express remains over-privileged (resolved as excluded, FR11):** express is
  IAM/PAM-only, so password auth for a provisioned role fails; express keeps
  caching the master IAM connection and the gap stays open there. Documented, not
  fixed. Closing it would require IAM, which this feature does not use.
- **Secret resolution precedence:** registering `configured_secret_arns[<target>]`
  at runtime must key on the same target identity the connection path uses
  (AWS-resolved endpoint/port), or the low-priv secret won't be picked up.
- **Fresh-serverless live run not exercised (accepted).** The live e2e ran the
  bootstrap against a *pre-existing* provisioned cluster over the Data API; the
  serverless `create_cluster_worker` path on a *freshly created* cluster is covered
  only by unit tests. The prerequisites are verified by code reading
  (`internal_create_serverless_cluster` sets `EnableHttpEndpoint: True` and
  `DatabaseName`, so the Data API master connection works and the target DB exists),
  so this gap is accepted rather than closed with a ~30-minute create/teardown.

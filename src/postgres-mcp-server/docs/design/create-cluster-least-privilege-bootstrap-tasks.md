# Implementation tasks: create_cluster least-privilege bootstrap

Tracks the implementation of `docs/design/create-cluster-least-privilege-bootstrap.md`
on branch `fix/postgres-create-cluster-bootstrap-privilege` (proposed). Each task
lists its scope, the design section it implements, and how it is verified. Check off
as completed.

## T1 — Non-caching connection builder
Implements §5.1. Let bootstrap obtain a master connection without seeding the map.
- [ ] Add a non-caching path to `internal_create_connection` (e.g. `cache: bool = True`)
      or extract a lower-level builder the caching path also calls.
- [ ] Caller can request `readonly_query=False` for the returned connection.
- Verify: unit test — non-caching call returns a connection and `db_connection_map`
  is unchanged; caching call still seeds the map as before.

## T2 — Password generation
Implements §5.4.
- [ ] Helper using `secrets`, length ≥ 24, charset valid in PG password + SQL string
      literal + JSON (no quotes/backslash), meeting RDS constraints.
- Verify: unit test — length/charset; never equal across calls.

## T3 — Bootstrap SQL + role provisioning
Implements §5.2, FR1/FR4/FR5, §5.7 (idempotency).
- [ ] `bootstrap_low_privilege_role(...)` runs the §5.2 DDL on the transient master
      connection (write-capable): idempotent `mcp_app` create/alter + FR4 grants +
      default privileges.
- [ ] No server-level privileges granted (assert the grant set is exactly FR4).
- Verify: unit test (mocked DB) asserts the exact statements issued; re-run path
  takes the ALTER branch, not CREATE.

## T4 — Secrets Manager secret
Implements §5.3, FR6, §5.7.
- [ ] Create `mcp/<cluster_identifier>/app` with the connector's expected shape;
      update the value if the secret already exists.
- [ ] Return/record the ARN.
- Verify: unit test (mocked Secrets Manager) — create on first run, update on re-run;
  payload shape matches what the connector reads.

## T5 — Wire bootstrap into the serverless create path (express excluded)
Implements §4, FR2/FR3/FR6/FR11.
- [x] `create_cluster_worker` (serverless): after cluster create, run bootstrap; open
      master **non-cached** (Data API); create low-priv connection (`RDS_API`) via the
      app secret (register `configured_secret_arns[<target>]`); close master; do not
      cache master.
- [x] Express path in `create_cluster`: **not** bootstrapped — express is IAM/PAM-only
      (password auth impossible), so it keeps caching the master IAM connection. FR11.
- [x] `readonly_query` on the cached low-priv connection follows the server setting;
      master bootstrap connection is `readonly_query=False`.
- Verify: unit test — after success, the only cached connection for the cluster is
  `mcp_app`; no master connection is retrievable via `db_connection_map.get`.

## T6 — Validate the low-priv connection
Implements §4 step 7, FR8.
- [ ] Call `validate_connection(low_priv_conn, privilege_check_policy)` before the
      tool reports success; on failure go to the T7 cleanup path.
- Verify: unit test — `validate_connection` is invoked on the low-priv connection and
  passes for a non-over-privileged role; under `enforce`, create → `run_query` works
  as `mcp_app`.

## T7 — Fail-closed cleanup
Implements §6, FR9/NFR3.
- [ ] On any bootstrap failure: remove any leaked connection by object identity, close
      open connections, best-effort `DROP ROLE mcp_app` and delete the app secret,
      mark the job failed; never cache the master.
- Verify: unit test — inject failures at role/secret/connect/validate; assert nothing
  is cached, cleanup is attempted, job state is `failed`.

## T8 — Secret / logging hygiene
Implements §5.5, FR7/NFR1.
- [ ] Bootstrap DDL carrying the password and the secret payload are never logged;
      role provisioning logs a fixed message with no SQL and no password.
- Verify: unit test captures logs during bootstrap and asserts the password and secret
  value never appear at any level.

## T9 — Docs + CHANGELOG
Implements §9.
- [ ] README: `mcp_app` role, `mcp/<cluster_identifier>/app` secret, secret not
      auto-deleted on cluster deletion (operator cleans up), low-priv connection used
      after create.
- [ ] CHANGELOG: Security entry for the closed bootstrap gap.
- Verify: docs render; CHANGELOG entry present under Unreleased.

## T10 — End-to-end tests covering every FR
Implements §8. Delivered as `tests/e2e/bootstrap_e2e_test.py`, which runs the real
`bootstrap_low_privilege_connection` against an existing Aurora cluster you specify
(the "existing cluster" model of `e2e_test_sql_injection.py`; the bootstrap behaves
identically whether the cluster was just created or pre-existing). It maps one
assertion to each functional requirement and tears down the role and secret it
created. Every FR has a corresponding e2e check except the inject-failure negative
path (FR9) and the no-password-in-logs check (FR7), which the live suite cannot force
reliably and which the T7/T11 unit tests own. The serverless path was validated green against a real Aurora PostgreSQL 17.9
cluster over the Data API (RDS_API). Express is excluded (FR11). A follow-up may
fold the same assertions into the full-lifecycle `e2e_integration_test.py`.

Per-FR e2e coverage (asserted after bootstrap completes, against the real cluster):

- [x] **FR1** — query `pg_roles`: role `mcp_app` exists.
- [x] **FR2 / FR3** — `run_query('SELECT current_user')` returns `mcp_app` (the cached
      connection is the low-priv role, not the master); a master login is never the one
      `run_query` uses.
- [x] **FR4** — as `mcp_app` via `run_query`: `CREATE TABLE` + `INSERT`/`SELECT`/`UPDATE`/
      `DELETE` succeed (read/write, `CREATE` on `public`); and `pg_roles` for `mcp_app`
      shows `rolsuper=false, rolcreatedb=false, rolcreaterole=false, rolreplication=false,
      rolbypassrls=false` and no `rds_superuser` membership (no server-level privilege).
- [x] **FR5 / FR8** — under `--privilege_check=enforce`: the low-priv connection passed
      `validate_connection`; a fresh master connection is still rejected by the guardrail.
- [x] **FR6** — Secrets Manager has a secret named `mcp/<cluster_identifier>/app`; the
      connection works through it with IAM DB auth **not** required/enabled by the feature.
- [ ] **FR7** — no-password-in-logs: owned by the T8 unit test (log capture is a unit concern).
- [x] **FR10** — asserted under `--privilege_check=enforce`, the security-relevant case
      (if the low-priv connection is accepted and the master rejected under `enforce`, the
      looser `warn`/`off` are safe by construction).
- [x] **FR11** — express is excluded (IAM/PAM-only); the integration run confirmed express
      keeps caching the master and is not bootstrapped. The serverless low-priv path is
      validated via `RDS_API` (Data API).
- [x] **Teardown** — the script revokes grants, `DROP OWNED`, and `DROP ROLE`, and deletes
      the `mcp/<cluster_identifier>/app` secret it created, so a run leaves no orphaned role
      or secret (verified: role and secret gone after a real run).

Verify: `tests/e2e/bootstrap_e2e_test.py --connection-method RDS_API` passes 8/8 against a
real cluster; no password/secret value in the output; no leftover role or secret after
teardown. (Validated green against Aurora PostgreSQL 17.9.)

## T11 — Unit-only coverage note (FR9 negative path)
Implements §6/§8.
- [ ] Document in the PR that the FR9 bootstrap-failure path (cache nothing, best-effort
      cleanup, never cache master) is covered by the T7 unit tests with injected failures,
      because it cannot be forced reliably in the live e2e suite.
- Verify: T7 unit tests present and green; note included in the PR description.

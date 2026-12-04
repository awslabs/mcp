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

## T5 — Wire bootstrap into both create paths
Implements §4, FR2/FR3/FR6/FR11.
- [ ] `create_cluster_worker` (serverless): after cluster create, run bootstrap; open
      master **non-cached**; create low-priv connection (`RDS_API`) via the app secret
      (register `configured_secret_arns[<target>]`); close master; do not cache master.
- [ ] Express path in `create_cluster`: same bootstrap; low-priv connection via
      `PG_WIRE_PROTOCOL` + secret (not IAM).
- [ ] `readonly_query` on the cached low-priv connection follows the server setting;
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
Implements §8. Extends the live suite `tests/e2e/e2e_integration_test.py` (driven by
`tests/e2e/run_e2e.sh`), which already creates, exercises, and tears down real Aurora
clusters for both the **express** and **serverless** create paths. Add a bootstrap
section that runs for **both** paths and under each `--privilege_check` value, mapping
one assertion to each functional requirement. Every FR MUST have a corresponding e2e
check; none may be left to unit tests alone except the inject-failure negative path
(FR9), which the live suite cannot reliably force against real AWS and which T7 owns.

Per-FR e2e coverage (asserted after `create_cluster` completes, against the real cluster):

- [ ] **FR1** — query `pg_roles`: role `mcp_app` exists.
- [ ] **FR2 / FR3** — `run_query('SELECT current_user')` returns `mcp_app` (the cached
      connection is the low-priv role, not the master); a master login is never the one
      `run_query` uses.
- [ ] **FR4** — as `mcp_app` via `run_query`: `CREATE TABLE` + `INSERT`/`SELECT`/`UPDATE`/
      `DELETE` succeed (read/write, `CREATE` on `public`); and `pg_roles` for `mcp_app`
      shows `rolsuper=false, rolcreatedb=false, rolcreaterole=false, rolreplication=false,
      rolbypassrls=false` and no `rds_superuser` membership (no server-level privilege).
- [ ] **FR5 / FR8** — run the harness with the server under `--privilege_check=enforce`:
      `create_cluster` then `run_query` succeed (the low-priv connection passed
      `validate_connection`); a direct master connection is still rejected by the guardrail.
- [ ] **FR6** — Secrets Manager has a secret named `mcp/<cluster_identifier>/app`; the
      connection works through it with IAM DB auth **not** required/enabled by the feature.
- [ ] **FR7** — capture tool responses and server logs during `create_cluster`; assert the
      generated password and the secret value never appear.
- [ ] **FR10** — run the bootstrap assertions under `off`, `warn`, and `enforce`; all three
      succeed and none leaves an over-privileged cached connection (`SELECT current_user`
      is `mcp_app` in every case).
- [ ] **FR11** — run the full set above for **both** the express and serverless create
      paths (reuse the harness's existing dual-path creation).
- [ ] **Teardown** — the suite MUST delete the `mcp/<cluster_identifier>/app` secret it
      created, in addition to the cluster it already tears down (so e2e runs leave no
      orphaned secret).

Verify: `tests/e2e/run_e2e.sh` passes end to end; the run log shows each FR check above
as PASS for both cluster kinds and all three policy values; no password/secret value in
the captured output; no leftover cluster or secret after teardown.

## T11 — Unit-only coverage note (FR9 negative path)
Implements §6/§8.
- [ ] Document in the PR that the FR9 bootstrap-failure path (cache nothing, best-effort
      cleanup, never cache master) is covered by the T7 unit tests with injected failures,
      because it cannot be forced reliably in the live e2e suite.
- Verify: T7 unit tests present and green; note included in the PR description.

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Breaking

Behavior changes in this release that can break an existing caller or
deployment. Each is intentional; they are collected here because the remedy is
not always obvious from the entries below.

- **The server connects only to targets you pin with `--secret_arn`, and never
  falls back.** Previously the secret, and so the database user, came from a
  per-target `--secret_arn`, else a bare default `--secret_arn`, else the
  target's own master secret (or master user name for IAM). The AI chooses the
  target, so it could reach the master user of any cluster the server's AWS
  identity could read. Now `--secret_arn` must be `<target>=<secret ARN>`, where
  the target is a cluster identifier (Aurora or RDS Multi-AZ DB cluster) or a
  standalone instance's endpoint address; a target without a pin is refused. The
  only exception is an Aurora express cluster that this server process created
  with `create_cluster`, which connects over `pgwire_iam` as its master user,
  subject to `--privilege_check`, until the server restarts. Express clusters
  created any other way, including those restored from a snapshot (which can look
  like express clusters), need a pin, and so does an express cluster given as the
  startup target. A bare `--secret_arn <arn>` now stops the server at startup. Remedy: add one `--secret_arn
  <target>=<secret ARN>` per target, preferably a least-privilege role's secret
  (the master secret still works under `--privilege_check warn`). Pins are read
  at startup, so a change needs a restart. See "Choosing the database user" in
  the README.
- **A pin's secret must be in the target's region.** A pin whose secret ARN
  names another region than the target is refused. An `rdsapi` connection is
  saved under the cluster name alone, so once one is saved, an `rdsapi`
  connection to a same-named cluster in another region is refused until the
  server restarts. Remedy: pin a secret from the target's region, and run one
  server per region when the same cluster names exist in several.
- **Serverless `create_cluster` no longer saves a connection.** The job result
  gives the writer endpoint, the master secret ARN and the steps to pin a secret
  and restart. Express `create_cluster` saves its master IAM connection only
  after the privilege check allows it, so not under `--privilege_check enforce`.
- **`rdsapi` refuses parameters it does not use.** `connect_to_database`,
  `run_query` and `get_table_schema` refuse a non-empty `db_endpoint` for
  `rdsapi`, and `connect_to_database` refuses `port` and `rds_proxy` for it;
  leave them out. `rdsapi` also refuses a cluster whose Data API is off, and
  anything other than Aurora PostgreSQL. At startup, `--port` or `--db_endpoint`
  with `--connection_method RDS_API` stops the server.
- **Tool parameters:** `db_endpoint` is optional (empty by default) and
  `connect_to_database.port` is optional. A `port` that differs from the one AWS
  reports is refused with the real port, instead of being silently replaced.
  `--port` no longer defaults to 5432.
- **An instance that belongs to a cluster is refused as a standalone (`RPG`)
  target.** Connect with the cluster's identifier and pass the instance endpoint
  as `db_endpoint`.
- **`is_database_connected` with an empty `db_endpoint` checks only for an
  `rdsapi` connection;** pass the endpoint to check a `pgwire` connection.
- **Rejection error strings changed.** A blocked query previously returned one
  of two fixed strings — `Your MCP tool only allows readonly query. …` or
  `Your query contains risky injection patterns` — regardless of what was
  actually wrong. It now returns the guard's own message naming the specific
  violation (for example `Exactly one SQL statement is allowed`,
  `Statement type not allowed in read-only mode: InsertStmt`, or
  `Dangerous function call not allowed: dblink_connect`). The messages are more
  actionable but are not a stable API. Callers that branch on the previous two
  strings must update; treat any non-empty `error` as a rejection rather than
  matching text.
- **Direct (psycopg / PG Wire) connections now default to
  `sslmode=verify-full`,** which verifies the server hostname against the
  certificate. Deployments that connect to an IP address, through an SSH tunnel
  or port-forward, or via a CNAME that does not match the certificate will fail
  to connect where they previously succeeded (libpq's old default, `prefer`,
  verified nothing). Remedy: pass `--sslmode=verify-ca` to keep certificate
  verification without the hostname check, or `--ca_bundle <path>` / `--ca_bundle
  system` for a private trust store. Encryption cannot be disabled; plaintext
  modes are not offered. To make the migration self-service, a TLS verification
  failure while opening the pool now logs the specific remediation (hostname
  mismatch → `--sslmode=verify-ca`; untrusted chain or self-signed certificate →
  `--ca_bundle`; unreadable CA file → check the `--ca_bundle` path) instead of
  leaving the operator with raw OpenSSL text. Unrelated failures — unreachable
  host, bad password, pool timeout — are unaffected and produce no TLS advice.

### Fixed

- With `--connection_method PG_WIRE_IAM_PROTOCOL` and in lazy-connect mode
  (omitted `--connection_method`), a `--secret_arn` secret that contains only a
  `username` is now accepted at startup. The IAM auth token is the password, so
  the IAM connection path and startup probe only need a username.
  The startup probe uses `get_username_from_secret` for IAM and lazy mode,
  deferring password validation until connect time when a password-based method
  is used. `PG_WIRE_PROTOCOL` and `RDS_API` startup still require a password (#4824).

- `create_cluster` no longer saves an unchecked master connection, which let
  later queries run as an `rds_superuser` member even under `--privilege_check
  enforce`.
- `connect_to_database` saves a new connection only after the privilege check
  passes. Before, a query sent at the same time could run on a connection the
  check was about to reject.
- `create_cluster` no longer fails with `AttributeError` when the caller lacks
  IAM permissions to attach the IAM database-access policy (the IAM client has
  no `AccessDeniedException`); access denied is handled, and a failure after the
  cluster exists reports that the cluster was created.
- Starting with `--db_type RPG --db_endpoint …` and no `--db_cluster_arn` no
  longer crashes.
- `create_cluster` handles access denied on attaching the IAM database-access
  policy the same way for IAM users as for roles, and a failure listing policies
  after a successful attach is no longer reported as an attach failure.
- When `create_cluster` fails after AWS accepted the create (for example the
  wait for the cluster times out, or the writer instance cannot be created), the
  result says the cluster exists and is still running.
- Express `create_cluster` retries the master's login while new IAM access takes
  effect, instead of giving up on the first failure. A privilege rejection is not
  retried.
- An explicit `rds_proxy` on reconnect is compared with whether the saved
  connection actually uses a proxy: `off` is refused only for a proxied
  connection, and `auto` only for one made without proxy detection. A call that
  loses a race to save the same target also has its region, port and `rds_proxy`
  checked, and a failure closing its unused connection no longer fails the call.
- Reconnecting to a saved target no longer reads its secret, looks up a proxy or
  builds a new connection; only the lookup that identifies the target is repeated.
- `get_database_connection_info` reports the target's real port (it always showed
  5432) and its region.
- An invalid `--db_type` or `--connection_method`, or `--db_type` without
  `--connection_method`, stops the server with exit code 2 and names the flag and
  its accepted values. An unexpected startup error is logged with its traceback.
- Each pinned secret is checked at startup in its own region rather than
  `--region`.
- Cluster identifiers and endpoints are matched case-insensitively everywhere,
  including saved connections, and a saved connection is never overwritten.
- Errors say what to do next: a lookup miss lists the saved endpoints or says to
  call `connect_to_database`, and a refused startup connection names the flag to
  change.
- A query using both an array slice and `query_parameters` no longer fails at
  execution on the direct (psycopg / PG Wire) path. The SQL policy guard and the
  psycopg executor each carried their own rule for deciding which `:name`
  sequences are parameter placeholders, and the executor's was looser: it
  rewrote the slice in `SELECT tags[1:limit_idx] FROM items` — which the guard
  correctly leaves alone — into the unparseable
  `SELECT tags[1%(limit_idx)s] FROM items`, so a statement the guard had already
  approved failed at the database. The looser rule also rewrote `:word`
  sequences preceded by a word character inside string literals (`'a:b'`). The
  matching rule now lives once in `named_params` and both layers import it; only
  the replacement text differs (`$1` for parsing, `%(name)s` for binding).

### Added

- **RDS Proxy auto-detection for RDS and Aurora PostgreSQL, behind `--rds_proxy`.**
  With `--rds_proxy auto`, connecting checks whether an available RDS Proxy fronts
  the target and connects through it when a usable one is found. The default is
  `off`, which behaves exactly as before. `connect_to_database` also accepts an
  `rds_proxy` parameter that overrides the startup setting per connection, since
  the MCP config file is not the only way connections are established.

  Covers both standalone RDS instances and Aurora clusters. Aurora needs more than
  the identifier match: a proxy fronts the *cluster* (reported as a
  `TRACKED_CLUSTER` target that carries no health of its own, so usability comes
  from the member entries), and its default endpoint is read/write. A cluster
  reader endpoint is therefore routed to a `READ_ONLY` proxy endpoint when one is
  available and left direct otherwise, rather than silently serving reads from the
  writer. A custom endpoint or a specific member instance endpoint is always left
  direct, because a proxy picks its own backend and cannot honor that request.

  Opt-in rather than automatic because a proxy that fronts an instance is not
  necessarily one the server can use: the proxy only accepts users whose secrets
  are registered in its `Auth` configuration, each entry independently allows or
  requires IAM auth, a `pgwire_iam` policy must authorize the proxy resource
  (`prx-*`) rather than the instance, and the proxy may be unreachable from a host
  that can reach the instance. Enabling it automatically would have turned working
  direct connections into failures on upgrade.

  Under `auto`, a proxy is used only when its `Auth` configuration accepts the
  connection method and secret in use, and only when its target for the instance
  reports `TargetHealth.State == AVAILABLE` — an `available` proxy can have an
  unusable target. An incompatible or unhealthy proxy is skipped with a logged
  reason and the connection goes direct. Discovery is best-effort: a missing
  `rds:DescribeDBProxies` / `rds:DescribeDBProxyTargets` permission, or any API
  failure, logs a warning and connects directly. Results are cached briefly per
  instance, so repeated connects do not re-query.

  Routing is transparent to callers: the instance endpoint stays the target's
  identity, and only the connection's host and port change. `db_endpoint` continues
  to key the per-target `--secret_arn` override map and the connection cache, and is
  what `connect_to_database` echoes back. A proxied connection adds a
  `proxy_endpoint` field to that response — and to `get_database_connection_info` —
  with the key absent entirely for a direct connection.

  The proxy is dialed on port 5432 rather than the instance's port: RDS Proxy for
  PostgreSQL always listens on the engine default and exposes no port to read, and
  that port also determines which port a `pgwire_iam` token is signed for. The
  reported `port` remains the instance's own.

- `create_cluster` gains an optional `enable_iam_auth` flag (default `False`)
  that enables IAM database authentication (`EnableIAMDatabaseAuthentication`)
  on serverless Aurora clusters it creates. It only permits IAM token auth in
  addition to password auth (nothing is disabled) and is a capability toggle —
  a DB role still needs `GRANT rds_iam` and an `rds-db:connect` IAM policy to
  connect via IAM. Ignored for express clusters, which enable IAM auth via
  their express configuration.
- Initial project setup

### Security

- Block dynamic SQL-string executors in the parser-based SQL guard, closing a
  denylist bypass. Functions that take a SQL statement as a text argument and
  run it through SPI — `query_to_xml`, `query_to_xmlschema`,
  `query_to_xml_and_xmlschema`, `ts_stat`, and `ts_rewrite` in core, plus
  `crosstab`, `connectby` (contrib `tablefunc`) and `xpath_table` (contrib
  `xml2`) when installed — previously let a denylisted call hidden in that
  argument (for example `query_to_xml('SELECT pg_read_file(''/etc/passwd'')', …)`)
  pass the guard in both read-only and write mode, because the inner statement
  is an opaque string literal the node-based checks never inspect. They are now
  in `DANGEROUS_FUNCTIONS` and rejected in both modes. As defense-in-depth this
  remains a denylist: an unlisted or user-defined executor is still gated only
  by the least-privilege database role, which stays the authoritative control.
- Enforce strict TLS on direct (psycopg / PG Wire) connections: the server now
  connects with `sslmode=verify-full`, closing an opportunistic-TLS downgrade
  and missing-certificate-verification gap (libpq previously defaulted to
  `sslmode=prefer`, which allows silent plaintext fallback and does not verify
  the server certificate). Credentials — an IAM auth token or a Secrets Manager
  password — are therefore always encrypted on the wire, and both the server
  certificate chain and hostname are verified. To make this work out of the box
  across Aurora/RDS PostgreSQL, the wheel ships a combined CA bundle (assembled
  at build time) containing both certificate families these endpoints present:
  the Amazon RDS private CAs (`rds-ca-*-g1`, used by direct instance/cluster
  endpoints) and the public Amazon Trust Services roots (`Amazon Root CA 1`–`4`,
  used by ACM-issued certs on RDS Proxy / Aurora Serverless v1). A new
  `--ca_bundle <path>` flag overrides it for self-hosted PostgreSQL or a private
  trust store.
- Add a `--sslmode` option for direct (psycopg / PG Wire) connections, limited
  to encrypted modes `require` / `verify-ca` / `verify-full` (default
  `verify-full`); plaintext modes are intentionally not offered, so credentials
  are always encrypted. This lets deployments opt down to a looser posture for
  endpoints the default can't verify — `verify-ca` skips the hostname check (for
  IP/tunnel/CNAME endpoints), `require` skips certificate verification (for
  self-signed certs) — without ever disabling encryption. A reduced posture is
  logged at startup. `--ca_bundle` also accepts the sentinel `system` to select
  the OS trust store.

- Replaced the regex-based read-only / dangerous-SQL detector with a
  parser-based guard built on `pglast` (libpg_query — PostgreSQL's own parser).
  Statements are now classified from the parse tree, closing the
  Unicode-escaped-identifier bypass (e.g. `U&"pg_read_fil\0065"` resolving to
  `pg_read_file`) that let dangerous functions slip past text matching in both
  read-only and write mode. Scope: this hardening lands in **postgres-mcp-server
  only**. The `mysql`, `mssql`, `oracle`, and `aurora-dsql` MCP servers still
  ship the regex-based `mutable_sql_detector` and remain exposed to the same
  Unicode-escape class; migrating them is tracked separately and is not part of
  this change.
- Read-only mode now rejects several statements the previous keyword list missed,
  including `SELECT … INTO`, `REASSIGN OWNED`, `CHECKPOINT`, `COMMIT PREPARED`,
  `UNLISTEN`, `DEALLOCATE`, and transaction-control statements.
- Defined semantic read-only behavior for function calls and audited PostgreSQL
  core through PG18 plus selected PostgreSQL-supplied/common RDS extensions.
  Known calls that intentionally change sequence, statistics, WAL/backup,
  replication slot/origin, BRIN/GIN index, large-object, catalog, session, or
  scheduled-job state are rejected in read-only mode even when expressed as a
  `SELECT`. Ordinary reads/calculations remain allowed despite incidental engine
  statistics/cache/snapshot/lock bookkeeping. Severe recovery/server control,
  corruption helpers, buffer-cache eviction, PG18 `pg_ls_summariesdir`, and
  bulk session resets (`RESET ALL` / `DISCARD ALL`) that include
  security-sensitive GUCs are blocked in both modes.
- Extended the always-blocked dangerous-function set with the `pg_ls_dir` family,
  the `adminpack` file functions (e.g. `pg_file_write`), and the Aurora-native
  `aws_lambda.invoke` / `aws_s3.query_export_to_s3` / `aws_s3.table_import_from_s3`.

### Changed

- Read-only mode now rejects cursor statements (`DECLARE`/`FETCH`/`MOVE`/`CLOSE`);
  these are unreliable across the tool's stateless, pooled connections.
- `EXPLAIN ANALYZE SELECT …` is now allowed in read-only mode (it executes a pure
  read); `EXPLAIN [ANALYZE]` of a write is still rejected.
- Dropped the SQL-injection pattern heuristics. Valid reads containing
  `OR 1=1` / `UNION SELECT` / trailing comments are no longer false-positived,
  and `DROP`/`TRUNCATE`/`GRANT` are now permitted **in write mode**
  (`--allow_write_query`) where the old heuristic blocked them in all modes.
  Read-only behavior is unchanged for those write statements (still rejected).

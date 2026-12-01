# End-to-end test: Changes on this branch

2026-11-18 00:26 UTC

- **Scenario**: `branch`
- **Code under test**: `feature/express-support` at `52f5a0a8`, uncommitted changes
- **Agent**: `kiro-cli`, model `claude-opus-5`
- **Exit status**: `0`
- **Duration**: 11.7 min
- **Region**: `us-east-1`
- **Provisioned**: `mcp-e2e-provisioned`, ra3.large x2
- **Serverless**: `mcp-e2e-serverless`, 8 RPU
- **Sample data**: `tickit` in `dev`, 424,319 rows each

## Summary

| Scenario | Result | Comment |
|---|---|---|
| Express resolves from identifier `Express` + type `express` and runs a read | PASS | |
| Only the exact capitalization resolves | PASS | `express` → "Express is addressed by the identifier 'Express' exactly, capitalization included" |
| `Express` with cluster_type `provisioned` is not found, and the message gives the Express route | PASS | |
| Express is resolved without discovery | PASS | Express-only server logged zero `discover_clusters` calls |
| `list_clusters` omits Express and lists both seeded warehouses | PASS | Express is addressed, not enumerated |
| `list_catalogs` on Express | PASS | `s3tablescatalog`, type `aws:s3tables` |
| `list_catalogs` on provisioned and serverless | PASS | Service answers `ERROR: Syntax not supported.`, surfaced verbatim with the target named; see notes |
| `list_databases` on Express | PASS | `awsdatacatalog`, `dev`, two `@s3tablescatalog` databases; `database_id`/`catalog_name` unset |
| Catalog-scoped `list_databases` fills `database_id` and `catalog_name` | PASS | Names suffixed `@s3tablescatalog`; `database_id` reaches the caller under its field name, not `id` |
| Catalog-scoped `list_databases` on provisioned | PASS | `Syntax not supported.`, target named |
| `list_schemas` on an Express external database | PASS | |
| `list_schemas` given a parent catalog name returns no schemas and no error | PASS | |
| Express explores a Glue auto-mounted catalog, provisioned still refuses it | PASS | 3 schemas on Express; provisioned returns the `Cannot connect to shared database` FATAL |
| `list_tables` carries `table_subtype` | PASS | `REGULAR TABLE` on both warehouses, `DATA CATALOG TABLE` on Express S3 Tables and Glue |
| `list_columns` on an Express external table | PASS | |
| `execute_query` passes an external database through, so two-part names resolve in it | PASS | Control with `dev` fails on the same SQL |
| A `database_name` without `@` runs the statement in `dev` | PASS | `awsdatacatalog` → ran in `dev`; three-part name read 49,990 rows |
| Express transaction is keyed and opened on the database it runs in, then routed by session | PASS | Transaction key `Express (express):express-s3t@s3tablescatalog:rotx` |
| Express read-write transaction (temp table in `dev`) commits | PASS | |
| Express refuses persistent DDL, message passed through whole | PASS | Matches the shipped `references/redshift-express.md` |
| Read-only guard still refuses a write on Express | PASS | `ERROR: transaction is read-only` from the `BEGIN READ ONLY` wrapper |
| `review_cluster` on Express evaluates one signal and finds nothing | PASS | `ExpressAvailability`, 0 findings |
| `review_cluster` scope unchanged on provisioned and serverless | PASS | 48 signals incl. NodeDetails/WLMConfig vs 32 incl. ServerlessScaling; neither runs `ExpressAvailability` |
| A read-only transaction closed by `commit_transaction` ends in `ROLLBACK` | PASS | Confirmed from query history on provisioned and on Express, in `dev` and in an external database |
| A read-write transaction still commits | PASS | Row persisted on provisioned; Express history shows the only `BEGIN`/`COMMIT` pair |
| A failed statement names the target and quotes the service text | PASS | `Statement failed on mcp-e2e-provisioned (provisioned): ERROR: ...`, same shape for serverless and Express |
| Read-write mode with confirmation, from a client that cannot prompt | PASS | Refused before execution, naming `UNSAFE_SKIP_WRITE_CONFIRMATION` |
| Batch denied: provisioned and serverless reads still work | PASS | Latched, then run on the compatibility path |
| Batch denied: Express read works on the fallback | PASS | Latch names `Express (express)`; denied resource is `workgroup/express/express-default` |
| Batch denied: the fallback passes an external database through on Express | PASS | `current_database()` returned `express-s3t@s3tablescatalog` |
| Batch denied: failure on the fallback names the target | PASS | Verified on Express and provisioned |
| Batch denied: a named transaction is refused | PASS | Refusal states the 300s re-probe window |
| Batch denied, read-write: a write is refused, a read still works | PASS | "serves reads only, whatever the access mode" |
| Batch denied: `list_*` and `review_cluster` work on Express and on serverless | PASS | |

- `list_catalogs` and `database_catalog_name` work only on Express in this account; on both warehouses the service answers `ERROR: Syntax not supported.`. The error is clear and names the target, but neither tool description says these surfaces are effectively Express-only, so a caller may read a generic tool as broken.
- Under the denied-batch credentials, `list_catalogs` on Express returned an empty list with no error, and `list_databases` showed only `awsdatacatalog` and `dev`, where the admin identity sees `s3tablescatalog` and both S3 Tables databases. That role does hold `glue:GetCatalogs` (this branch added it), so the omission is catalog-level access control, not a missing action, and matches the documented "only `SHOW DATABASES` omits without erroring".
- Not reachable from this harness, as `e2e_tests/README.md` records: the write-confirmation prompt itself (the branch changed it to name the database Express resolves to), the latch re-probe finding the action granted again, and multi-page results.

## Prompt

Written by the harness, not by hand, and never says what to expect.

You have the Redshift MCP server available at several configurations, each running the working tree you are testing. Every configuration exposes the same tools, distinguished by prefix, so `ro_execute_query` and `rw_execute_query` are the same tool at two configurations:
- `ro_*` — default configuration: read-only, which is what a user gets by installing it
- `rw_*` — ACCESS_MODE=read-write, so writes are permitted and each one is confirmed
- `rwu_*` — ACCESS_MODE=read-write with UNSAFE_SKIP_WRITE_CONFIRMATION=true, so writes run unconfirmed
- `nb_*` — default configuration, but its credentials are denied redshift-data:BatchExecuteStatement
- `nbw_*` — ACCESS_MODE=read-write with UNSAFE_SKIP_WRITE_CONFIRMATION=true, and its credentials are denied redshift-data:BatchExecuteStatement

Two warehouses are provisioned and seeded with the TICKIT sample schema `tickit` in database `dev`: provisioned cluster `mcp-e2e-provisioned` and Serverless workgroup `mcp-e2e-serverless`. Both hold the same tables, so a check that holds on one should hold on the other. Other clusters exist in this account; leave them alone.

Run an end-to-end test covering the scenarios for the changes introduced in the current branch only. Scope is the committed branch diff AND the uncommitted working-tree changes, so read `git status` and `git diff` as well as the branch commits: the newest behaviour may not be committed yet. Get the test scenario ideas from the unit tests under the project directory.

Some of the branch behaviour appears only when the AWS principal is denied a specific IAM action, which is what the denied configurations above are for. Work out from the diff and the unit tests what each tool should do under those credentials, and verify it. Verify too that behaviour under the configurations that are not denied it is unchanged.

End your reply with a section that begins on its own line with `## Summary` and holds nothing but,
in this order:

1. A markdown table with the columns Scenario, Result and Comment. One row per scenario. Result is
   PASS or FAIL. Leave Comment empty unless there is something to say.
2. Only if anything is worth noting, a short bulleted list under the table.

This section is lifted into a committed report and read on its own, so keep every row
intelligible without the rest of the reply.

## Transcript

I'll start by understanding the branch changes, then plan the test scenarios.

Now the Express target and the new metadata surfaces.

Now the credentials denied `redshift-data:BatchExecuteStatement`.

All scenarios are done. Findings in brief: the Express target works end to end on every configuration, the batch-denial fallback carries Express correctly, and the two changed cross-cutting behaviours (read-only transactions ending in `ROLLBACK`, failure text naming the target) hold on all three compute types with no regression to provisioned or serverless.

Evidence worth singling out:

- `Express` resolved with zero control-plane discovery: the denied read-write server, which only ever addressed Express, logged no `discover_clusters` call at all.

- The denial latch keyed `Express (express)` and the AWS error names `workgroup/express/express-default`, so both the batch attempt and the fallback addressed Express by its workgroup.

- `sys_query_history` on Express shows 11 `BEGIN READ ONLY` / 10 `ROLLBACK` and exactly one `BEGIN` / `COMMIT` pair, that pair being the read-write transaction: the closer is forced to `ROLLBACK` only when the access mode is read-only.

- The external-database passthrough is real, not cosmetic: with `database_name` `express-s3t@s3tablescatalog`, `current_database()` returns that name and `demo.orders` resolves; with `dev` the same two-part name fails with `schema "demo" does not exist`.

- TICKIT counts agree across all three targets (49,990 users on the provisioned cluster, the serverless workgroup, and the Glue Iceberg copy read from Express).

Cleanup: the one scratch table this run created, `public.e2e_closer_check` on `mcp-e2e-provisioned`, was dropped; nothing else was written.

[tool] Running: cd [package root] && pwd && git status && echo "=== BRANCH ===" && git branch --show-current && echo "=== LOG ===" ...

[tool] Reading listing redshift-mcp-server

[tool] status: Completed

[tool] status: Completed

[tool] Running: cd [package root] && git log --oneline -1 62c7873a && echo "=== DIFFSTAT vs base ===" && git diff --stat 62c7873a.....

[tool] Running: cd [package root] && git diff -- tests/test_redshift.py

[tool] status: Completed

[tool] status: Completed

[tool] Running: cd [package root] && git diff 62c7873a..HEAD -- awslabs/redshift_mcp_server/redshift.py awslabs/redshift_mcp_server...

[tool] status: Completed

[tool] Running: cd [package root] && git diff 62c7873a..HEAD -- awslabs/redshift_mcp_server/catalog.py awslabs/redshift_mcp_server/...

[tool] status: Completed

[tool] Running: cd [package root] && git diff 62c7873a..HEAD -- awslabs/redshift_mcp_server/server.py

[tool] status: Completed

[tool] Running: cd [package root] && git diff 62c7873a..HEAD -- tests/ | grep -E '^\+\s*(class |async def test_|def test_)' | sed '...

[tool] status: Completed

[tool] Running: cd [package root] && python3 - <<'EOF' import re src=open('tests/test_redshift.py').read() for name in ['test_a_fai...

[tool] status: Completed

[tool] Running: cd [package root] && sed -n '60,140p' awslabs/redshift_mcp_server/redshift.py && echo ---- && grep -n "_FALLBACK_NO...

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server/list_clusters

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] Running: @awslabs.redshift-mcp-server/review_cluster

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/list_columns

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: cd [package root]/e2e_tests/.logs && ls -la && tail -n 60 awslabs.redshift-mcp-server.log | grep -iE "rollback|comm...

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: cd [package root] && git diff 62c7873a..HEAD -- e2e_tests/deploy.py && echo "=== denied role policy ===" && grep -n...

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/list_catalogs

[tool] Running: @awslabs.redshift-mcp-server-no-batch/list_databases

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: cd [package root] && grep -n "_REDSHIFT_FULL\|DENIED_ROLE\|denied-batch\|role_name\|RoleName" e2e_tests/deploy.py |...

[tool] status: Completed

[tool] Running: cd [package root] && sed -n '270,300p' e2e_tests/deploy.py

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/review_cluster

[tool] Running: @awslabs.redshift-mcp-server-no-batch-write/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch-write/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/list_tables

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/review_cluster

[tool] Running: @awslabs.redshift-mcp-server/review_cluster

[tool] Running: @awslabs.redshift-mcp-server-read-write/execute_query

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: cd [package root]/e2e_tests/.logs && echo "=== read-only: discovery lines ===" && grep -n "Discovering clusters\|Di...

[tool] status: Completed

[tool] Running: cd [package root]/e2e_tests/.logs && echo "=== latch keys seen today ===" && grep -h "_latch_no_batch" awslabs.reds...

[tool] status: Completed

[tool] Running: cd [package root]/e2e_tests/.logs && echo "nbw discovery lines today:" && grep "2026-11-18" awslabs.redshift-mcp-se...

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

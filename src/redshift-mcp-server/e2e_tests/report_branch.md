# End-to-end test: Changes on this branch

2026-12-01 19:21 UTC

- **Scenario**: `branch`
- **Code under test**: `redshift-express-support` at `f3ef63a6`
- **Agent**: `kiro-cli`, model `claude-opus-5`
- **Exit status**: `0`
- **Duration**: 9.1 min
- **Region**: `us-east-1`
- **Provisioned**: `mcp-e2e-provisioned`, ra3.large x2
- **Serverless**: `mcp-e2e-serverless`, 8 RPU
- **Sample data**: `tickit` in `dev`, 424,319 rows each

## Summary

| Scenario | Result | Comment |
|---|---|---|
| `list_catalogs` on Express returns catalog_name, catalog_type, catalog_id | PASS | Returned `s3tablescatalog` / `aws:s3tables` / `[account]:s3tablescatalog` |
| `list_catalogs` refused on a provisioned cluster, naming `list_databases` instead | PASS | |
| `list_catalogs` refused on a serverless workgroup | PASS | |
| `list_databases` `database_catalog_name` refused on provisioned, omitted-case still works | PASS | |
| Express resolves only from the identifier `Express` — `'express'` refused | PASS | Refusal quotes the value passed |
| Express identifier near miss `'Express '` (trailing space) refused | PASS | |
| Not-found message names the Express route when a discovered type is passed | PASS | `'express'` + `provisioned` |
| `list_clusters` does not carry an Express entry | PASS | Express is addressed, not discovered; the agent adds it when presenting |
| `list_databases` on Express lists `awsdatacatalog`, `dev`, and remote databases | PASS | Remote ones typed `auto mounted catalog` |
| `list_databases` catalog-scoped on Express | PASS | Names suffixed `@s3tablescatalog`, `database_id` and `catalog_name` set, owner/acl/isolation left unset |
| Catalog-scoped `database_id` reaches the caller under its field name, not `id` | PASS | |
| `list_schemas` on an Express S3 Tables database | PASS | `demo`, type `EXTERNAL` |
| `list_schemas` on Express for `awsdatacatalog` (Glue) | PASS | |
| `list_schemas` on a parent catalog name returns no schemas and no error | PASS | `s3tablescatalog` → empty |
| `list_tables` on Express populates `table_type` and `table_subtype` | PASS | `EXTERNAL TABLE` / `DATA CATALOG TABLE` |
| `list_tables` on provisioned populates `table_subtype` | PASS | `TABLE` / `REGULAR TABLE`; new field works off Express too |
| `list_columns` on Express | PASS | |
| `execute_query` on Express with an `@` database: statement runs there, two-part names resolve | PASS | |
| `execute_query` on Express with a non-`@` database: runs in `dev`, three-part names needed | PASS | `current_database()` returned `dev` |
| Glue three-part read on Express | PASS | `"awsdatacatalog"."redshift_tickit_iceberg"."venue"` |
| Read-only mode refuses a write on Express, nothing sent | PASS | |
| Read-only mode on provisioned unchanged | PASS | Engine answers `transaction is read-only`, no Express-style pre-refusal |
| Read-write mode lets a write reach Express | PASS | Express rejected `CREATE TABLE` as unsupported; hint preserved verbatim |
| Express read-write transaction: temp table create, insert, read, rollback | PASS | Passed `dev`, as the tool description directs |
| Express read-only named transaction: begin, second statement on the session, close by commit | PASS | Session stayed on the external database; close rolled back |
| Failure message names a provisioned cluster | PASS | `Statement failed on mcp-e2e-provisioned (provisioned): …` |
| Failure message names a serverless workgroup | PASS | |
| Failure message names Express and passes the service text through whole | PASS | Multi-line Glue and Express hints preserved |
| `review_cluster` on Express evaluates one signal and reports no findings | PASS | `signals_evaluated` 1, `queries_executed` `["ExpressAvailability"]` |
| `review_cluster` on provisioned unchanged | PASS | 48 signals, 11 queries, no `ExpressAvailability` |
| `review_cluster` on serverless unchanged | PASS | 32 signals, 8 queries, no `ExpressAvailability` |
| Batch denied: `list_catalogs` on Express runs through the fallback | PASS | Empty result is Lake Formation filtering for that principal, not the server |
| Batch denied: `execute_query` read on Express runs through the fallback | PASS | Unsuffixed query_id confirms the single-statement path |
| Batch denied: `list_databases` on Express | PASS | |
| Batch denied + read-write: external database passes through the fallback on Express | PASS | `current_database()` returned `express-s3t@s3tablescatalog` |
| Batch denied + read-only: Express write refusal wins over the batch-denial write refusal | PASS | Matches the guard running before cluster resolution |
| Batch denied: named transaction on Express refused | PASS | Fallback transaction message, unchanged wording |
| Batch denied: read on provisioned unchanged | PASS | |
| Batch denied: write on provisioned refused with the fallback write message | PASS | |
| Batch denied: fallback failure message names the cluster | PASS | `Statement failed on mcp-e2e-serverless (serverless): …` |
| Batch denied: `review_cluster` on Express | PASS | Same result as the granted configuration |
| All seven cluster-taking tools admit `express` in `cluster_type` | PASS | Read from the published tool schemas |
| `references/redshift-express.md` served by `retrieve_skill_file` | PASS | |
| Unit gate on this tree | PASS | 941 passed, 100% coverage |

- `list_databases` with an unknown `database_catalog_name` on Express returns an empty list rather than an error. No tool text claims either behaviour, so this is reported, not failed; it matches `list_schemas` on a parent catalog name.
- Not covered, and unreachable in an agent run: the read-write confirmation prompt on Express (whether it names the database the statement runs in) needs a human accept or decline; Express resolving under credentials denied the cluster-listing actions has no configuration here that denies them; and the catalog listing naming a missing `glue:GetCatalogs` could not be produced, since the denied-batch role holds that action.
- The denied-batch principal sees no catalogs and no S3 Tables databases on Express. Verified against raw `SHOW CATALOGS` under the same credentials, so it is Lake Formation per-principal filtering, not a server defect.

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

Now I'll probe whether Express is reachable in this account, and confirm the Express-only refusals.

Now the denied-`BatchExecuteStatement` configurations.

## What I tested

The branch is `redshift-express-support`, one commit (`f3ef63a6`) on top of `awslabs/main`; the working tree was clean, so the scope is that commit alone. It adds Amazon Redshift Serverless with Express Configuration as a third compute type: a `list_catalogs` tool, a `database_catalog_name` argument on `list_databases`, `database_id`/`catalog_name`/`table_subtype` fields, Express addressing through a shared `_target_params` (used by both the batch path and the batch-denied `ExecuteStatement` fallback), a read-only refusal of writes on Express, failure messages that name the target, and an Express scope for `review_cluster`.

Warehouses available: `mcp-e2e-provisioned` (provisioned), `mcp-e2e-serverless` (serverless), and **Express** (type `express`), which is activated in this account and reachable.

## Notable findings

Express resolution is exact-match only, and both near misses I tried were refused by name: `'express'` and `'Express '` each came back with *"Express is addressed by the identifier 'Express' exactly, capitalization included, not …"*. A discovered-type miss now points at the Express route in the same message.

The database rule holds end to end. `database_name` containing `@` makes the statement run in that external database (`current_database()` returned `express-s3t@s3tablescatalog`, and `demo.orders` resolved two-part); any other name runs in `dev` (`current_database()` returned `dev`, and the same table needed its three-part name). The same holds on the batch-denied fallback.

Read-only mode refuses a write on Express before anything is sent, and that refusal wins over the batch-denial write refusal when both apply — consistent with the guard running ahead of cluster resolution. On provisioned the behaviour is unchanged: the write goes out and the engine answers `ERROR: transaction is read-only`.

One thing worth flagging rather than failing: `nb_list_catalogs` on Express returned an empty list. Running `SHOW CATALOGS` directly as the same principal returned the same three columns and zero rows, so the server reported the engine faithfully. The `mcp-e2e-denied-batch` role does hold `glue:GetCatalogs`; Lake Formation filters the catalog for that principal. Same cause for its `list_databases` showing only `awsdatacatalog` and `dev`.

Unit gate on this tree: 941 passed, 100% coverage.

[tool] Running: pwd && git status && echo "=== BRANCH ===" && git branch --show-current && echo "=== LOG ===" && git log --oneline -20

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] status: Completed

[tool] status: Completed

[tool] Running: cd ~/AWSLabsMCP/.kiro/worktrees/redshift-express-pr && git status --short && echo "=== DIFFSTAT ===" && git diff awslabs/main...HEAD --stat

[tool] status: Completed

[tool] Running: cd ~/AWSLabsMCP/.kiro/worktrees/redshift-express-pr && git diff awslabs/main...HEAD -- src/redshift-mcp-server/awslabs/redshift_mcp_server/catalog.py src/redshift-mcp-se...

[tool] Running: cd ~/AWSLabsMCP/.kiro/worktrees/redshift-express-pr && git diff awslabs/main...HEAD -- src/redshift-mcp-server/awslabs/redshift_mcp_server/redshift.py

[tool] status: Completed

[tool] status: Completed

[tool] Running: cd ~/AWSLabsMCP/.kiro/worktrees/redshift-express-pr && git diff awslabs/main...HEAD -- src/redshift-mcp-server/awslabs/redshift_mcp_server/server.py src/redshift-mcp-ser...

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_clusters

[tool] Running: cd ~/AWSLabsMCP/.kiro/worktrees/redshift-express-pr && git diff awslabs/main...HEAD -- src/redshift-mcp-server/tests/test_clusters.py src/redshift-mcp-server/tests/test_...

[tool] status: Completed

[tool] status: Completed

[tool] Running: cd ~/AWSLabsMCP/.kiro/worktrees/redshift-express-pr && git diff awslabs/main...HEAD -- src/redshift-mcp-server/tests/test_server.py

[tool] status: Completed

[tool] Running: cd ~/AWSLabsMCP/.kiro/worktrees/redshift-express-pr && git diff awslabs/main...HEAD -- src/redshift-mcp-server/tests/test_redshift.py | head -500

[tool] status: Completed

[tool] Running: cd ~/AWSLabsMCP/.kiro/worktrees/redshift-express-pr && git diff awslabs/main...HEAD -- src/redshift-mcp-server/tests/test_redshift.py | tail -220

[tool] status: Completed

[tool] Running: cd ~/AWSLabsMCP/.kiro/worktrees/redshift-express-pr && git diff awslabs/main...HEAD -- src/redshift-mcp-server/tests/test_catalog.py | grep -E '^\+' | grep -E 'def |"""|...

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/review_cluster

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/review_cluster

[tool] Running: @awslabs.redshift-mcp-server/review_cluster

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/list_catalogs

[tool] status: Completed

[tool] Running: cd [package root] && grep -n "denied" -A 30 e2e_tests/deploy.py | head -90

[tool] status: Completed

[tool] Running: cd [package root] && grep -n "denied_batch_role_name\|DENIED_ACTION" e2e_tests/config.py

[tool] Running: aws sts get-caller-identity --output json 2>&1 | head -20

[tool] status: Completed

[tool] status: Completed

[tool] Running: ROLE=$(grep -A3 'denied_batch_role_name' [package root]/e2e_tests/*.toml 2>/dev/null; ls ~/A...

[tool] status: Completed

[tool] Running: aws iam list-role-policies --role-name mcp-e2e-denied-batch --output json && for p in $(aws iam list-role-policies --role-name mcp-e2e-denied-batch --query 'PolicyNames[]' --output text); ...

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/list_databases

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch-write/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server/list_columns

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server-read-write/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/review_cluster

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] status: Completed

[tool] status: Completed

[tool] Running: cd [package root] && uv run --frozen pytest -q --cov=awslabs.redshift_mcp_server --cov-fail-under=100 > /tmp/un...

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] status: Completed

[tool] status: Completed

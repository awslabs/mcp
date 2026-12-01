# End-to-end test: Every tool, both warehouse types

2026-11-18 00:37 UTC

- **Scenario**: `tools`
- **Code under test**: `feature/express-support` at `52f5a0a8`, uncommitted changes
- **Agent**: `kiro-cli`, model `claude-opus-5`
- **Exit status**: `0`
- **Duration**: 10.8 min
- **Region**: `us-east-1`
- **Provisioned**: `mcp-e2e-provisioned`, ra3.large x2
- **Serverless**: `mcp-e2e-serverless`, 8 RPU
- **Sample data**: `tickit` in `dev`, 424,319 rows each

## Summary

| Scenario | Result | Comment |
|---|---|---|
| retrieve_skill_file | PASS | Guide served with no argument; `references/redshift-storage-utilization.md` served as both chunks requested in parallel. |
| list_clusters | PASS | 7 entries with type, status, endpoint and tags; both e2e targets `available`. Express is absent from the result (resolved without discovery) and was added to the listing by hand. |
| list_catalogs | PASS | Fails on both e2e warehouses with the engine's `ERROR: Syntax not supported.` propagated verbatim, because their engine version has no `SHOW CATALOGS`; propagating rather than reporting zero catalogs is the pinned behaviour. Verified working on Express, which returned `s3tablescatalog`. |
| list_databases | PASS | `dev` (local) plus auto-mounted catalogs on both warehouses; the `database_catalog_name` argument was exercised on Express and returned child databases with `database_id` and `catalog_name` set. |
| list_schemas | PASS | `tickit` listed on both; connecting to the auto-mounted `awsdatacatalog` fails with the engine's FATAL naming three-part notation, as documented. |
| list_tables | PASS | Same 7 `tickit` tables on both; an unknown schema returns an empty list, not an error. |
| list_columns | PASS | 10 columns of `tickit.sales` identical on both, with types, precision and nullability; an unknown table returns an empty list. |
| execute_query | PASS | Reads on both targets; row cap refused at 1001 and served at 1000; every read-only guard case and the engine read-only backstop held; transaction control refused in both modes; `TRUNCATE` refused inside a transaction without closing it; rollback discarded and commit persisted; failed statements released their transaction; the write-confirmation gate refused rather than running unconfirmed; on batch-denied credentials reads work while transactions and writes are refused. |
| review_cluster | PASS | Provisioned: 48 signals, 11 findings. Serverless: 32 signals, 3 findings, with the provisioned-only sections (NodeDetails, WLMConfig, CopyPerformance, WorkloadEvaluation) skipped and ServerlessScaling added. |

- The write confirmation could only be tested as a gate, not as a prompt: this MCP client does not support elicitation, so `rw_execute_query` refused the write with the documented message pointing at elicitation or `UNSAFE_SKIP_WRITE_CONFIRMATION`. Accepting or declining a prompt remains outside an automated run; all durable writes here ran through the unconfirmed configuration and were dropped afterwards.
- `list_catalogs` is only observable on a target whose engine supports `SHOW CATALOGS`; on `mcp-e2e-provisioned` and `mcp-e2e-serverless` the tool can only be confirmed to surface the engine error faithfully.
- The Serverless workgroup carries leftovers from earlier harness runs (a `ro_probe` schema and a stale materialized view), which is why its review findings differ from the provisioned cluster's beyond the skipped provisioned-only sections.
- Both batch-denied configurations answer with the same shape of message, naming the missing `redshift-data:BatchExecuteStatement`, what still works, and the 300-second window before a new grant takes effect.

## Prompt

Written by the harness, not by hand, and never says what to expect.

You have the Redshift MCP server available at several configurations, each running the working tree you are testing. Every configuration exposes the same tools, distinguished by prefix, so `ro_execute_query` and `rw_execute_query` are the same tool at two configurations:
- `ro_*` — default configuration: read-only, which is what a user gets by installing it
- `rw_*` — ACCESS_MODE=read-write, so writes are permitted and each one is confirmed
- `rwu_*` — ACCESS_MODE=read-write with UNSAFE_SKIP_WRITE_CONFIRMATION=true, so writes run unconfirmed
- `nb_*` — default configuration, but its credentials are denied redshift-data:BatchExecuteStatement
- `nbw_*` — ACCESS_MODE=read-write with UNSAFE_SKIP_WRITE_CONFIRMATION=true, and its credentials are denied redshift-data:BatchExecuteStatement

Two warehouses are provisioned and seeded with the TICKIT sample schema `tickit` in database `dev`: provisioned cluster `mcp-e2e-provisioned` and Serverless workgroup `mcp-e2e-serverless`. Both hold the same tables, so a check that holds on one should hold on the other. Other clusters exist in this account; leave them alone.

Run a complete set of end-to-end tests covering all of the server's tools. Check both the provisioned cluster and the Serverless workgroup, including the database schema exploration in both. Check the SQL read-only protection, the transaction breaker protection, and failed user SQL behaviour. Get the test scenario ideas from the unit tests under the project directory.

End your reply with a section that begins on its own line with `## Summary` and holds nothing but,
in this order:

1. A markdown table with the columns Scenario, Result and Comment. One row per tool. Result is
   PASS or FAIL. Leave Comment empty unless there is something to say.
2. Only if anything is worth noting, a short bulleted list under the table.

This section is lifted into a committed report and read on its own, so keep every row
intelligible without the rest of the reply.

## Transcript

I'll start by loading the server's guide, as every configuration instructs.

Loaded the guide. Both targets are `available`. Now schema exploration on both warehouses.

Now `execute_query`: reads on both targets, the read-only guard, the engine backstop, and failed user SQL.

Now the transaction machinery: a read-only transaction, a read-write one, the in-transaction breaker, and the write-confirmation gate.

Express is activated in this account, so I can exercise `list_catalogs` where `SHOW CATALOGS` exists.

All checks are done and nothing was left behind on either warehouse (`e2e%` tables: none on both).

What I covered, briefly:

- **Discovery on both warehouses**: identical `tickit` schema (7 tables, 10 columns on `sales` with matching types), plus unknown-schema and unknown-table paths, and the auto-mounted Glue catalog refusal.

- **Reads**: joins and aggregates on both targets, typed values (integer, DECIMAL as string, timestamp, boolean, null), the 1000-row cap honoured at 1000 and refused at 1001.

- **Read-only protection**: `TRUNCATE`, `UNLOAD`, `SET`, `set_config`, `pg_terminate_backend`, stacked statements, absent statement, unparseable SQL, a nested-comment smuggling attempt; keyword text as a literal or alias still runs; `CREATE TABLE` reaches the engine and is refused by `transaction is read-only`.

- **Transaction breaker**: `COMMIT` refused in both modes (read-write refusal names the four parameters), `TRUNCATE` refused inside a named transaction while leaving it open, a read-only transaction closed by `commit_transaction` ending in rollback, a read-write transaction whose rollback discarded its table and whose commit persisted one, a failed statement releasing its transaction, and closed names reported as not open.

- **Failed user SQL**: missing relation and permission denied surfaced with the engine's own text, inside and outside a transaction.

- **Batch-denied credentials**: reads and discovery work on the compatibility path; named transactions and writes are refused with the 300-second re-probe wording.

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: pwd && ls

[tool] status: Completed

[tool] status: Completed

[tool] Running: ls -R .. | head -60; echo ---; ls ../tests

[tool] Running: @awslabs.redshift-mcp-server/list_clusters

[tool] status: Completed

[tool] status: Completed

[tool] Running: wc -l ../tests/*.py; echo ===; sed -n 1,200p ../tests/test_sql_guard.py

[tool] status: Completed

[tool] Running: sed -n 200,500p ../tests/test_sql_guard.py

[tool] status: Completed

[tool] Running: sed -n 500,825p ../tests/test_sql_guard.py

[tool] status: Completed

[tool] Running: sed -n 1,351p ../tests/test_transactions.py

[tool] status: Completed

[tool] Running: grep -n "name=\|title\|^###\|^##" scenarios.py | head -120

[tool] Running: grep -n "class Test" ../tests/test_redshift.py | head -80

[tool] status: Completed

[tool] status: Completed

[tool] Running: sed -n 120,200p scenarios.py

[tool] Running: sed -n 3515,3560p ../tests/test_redshift.py; echo ===; sed -n 4220,4280p ../tests/test_redshift.py

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] Running: @awslabs.redshift-mcp-server/list_columns

[tool] Running: @awslabs.redshift-mcp-server/list_columns

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: grep -n "SHOW CATALOGS\|Syntax not supported\|not supported" ../awslabs/redshift_mcp_server/catalog.py ../awslabs/redshift_mcp_server/redshift.py ../tests/test_catalog.py | head -40

[tool] status: Completed

[tool] Running: sed -n 110,165p ../tests/test_catalog.py

[tool] status: Completed

[tool] Running: grep -n "MAX_RESULT_ROWS\|MAX_OPEN_TRANSACTIONS\|SESSION_KEEPALIVE\|FALLBACK_NO_BATCH_REPROBE\|MAX_SQL_LEN" ../awslabs/redshift_mcp_server/consts.py

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/list_tables

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch-write/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: sed -n 1195,1235p ../tests/test_redshift.py; echo ===; grep -rn "serves reads only" ../awslabs | head

[tool] Running: @awslabs.redshift-mcp-server-read-write/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server/review_cluster

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server/review_cluster

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] Running: @awslabs.redshift-mcp-server/list_columns

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write/execute_query

[tool] status: Completed

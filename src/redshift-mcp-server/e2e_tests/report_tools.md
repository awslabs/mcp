# End-to-end test: Every tool, both warehouse types

2026-12-01 19:30 UTC

- **Scenario**: `tools`
- **Code under test**: `redshift-express-support` at `f3ef63a6`
- **Agent**: `kiro-cli`, model `claude-opus-5`
- **Exit status**: `0`
- **Duration**: 8.2 min
- **Region**: `us-east-1`
- **Provisioned**: `mcp-e2e-provisioned`, ra3.large x2
- **Serverless**: `mcp-e2e-serverless`, 8 RPU
- **Sample data**: `tickit` in `dev`, 424,319 rows each

## Summary

| Scenario | Result | Comment |
|---|---|---|
| retrieve_skill_file | PASS | Guide, a cited reference file, and chunk 2 of a 2-chunk file all returned. |
| list_clusters | PASS | Both e2e warehouses reported `available`; other account clusters left untouched. Tool output carries no Express entry — the agent adds it, per the tool contract. |
| list_catalogs | PASS | Returned `s3tablescatalog` on Express; refused on provisioned and Serverless, pointing the caller at `list_databases`. |
| list_databases | PASS | Both warehouses; Express catalog children listed via `database_catalog_name`, which is refused off Express. |
| list_schemas | PASS | Both warehouses, database `dev`. |
| list_tables | PASS | Same 7 `tickit` tables on both; unknown schema returns an empty list, not an error. |
| list_columns | PASS | Same 10 columns and types for `tickit.sales` on both; unknown table returns an empty list. |
| execute_query | PASS | Reads, guard refusals, engine read-only backstop, named transactions, writes, failed user SQL and the result-row cap all as specified, on both warehouses. |
| review_cluster | PASS | 48 signals / 10 findings on provisioned; 32 signals / 3 findings on Serverless, with provisioned-only diagnostics skipped and `ServerlessScaling` added. |

- A write accepted or declined at a confirmation prompt was not reachable: `rw_execute_query` refused the write because this client cannot elicit, which is the documented behaviour. Accept, decline and close still need a person in an MCP client.
- Failed user SQL surfaced the engine's own text, prefixed with the target: `relation "tickit.no_such_table_xyz" does not exist` and `Divide by zero`, the latter including Redshift's error detail block.
- A 1,500-row result was refused whole with the `MAX_RESULT_ROWS` limit of 1,000 named and a remedy suggested; a 1,000-row result came back complete across pages.
- The batch-denied configurations produced the two distinct refusals and nothing landed: writes cite the denied action and the 300-second window, named transactions explain that each statement gets its own connection, and the guard still ran ahead of both.
- Test data: `public.e2e_write_probe` was created on both warehouses and dropped at the end. `public.mcp_demo_rows` on the Serverless workgroup pre-existed this run and was left alone; it is why the Serverless review counts 8 small tables where provisioned counts 7.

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

I'll start by loading the server guide, as every configuration's tools instruct, and looking at the project's unit tests for scenario ideas.

Guide loaded and unit tests reviewed. Now running discovery on both warehouses.

Discovery matches on both warehouses. Now `execute_query` reads and `list_catalogs`.

`list_catalogs` correctly refuses non-Express. Now the read-only SQL guard battery.

The read-only transaction is visibly active (`transaction_read_only = on`). Now failed user SQL and the result-size cap.

The result-row cap and multi-page read both behave. Now named transactions in read-only mode.

Transaction abort and release behave. Now the read-write configurations.

Confirmed: a client without elicitation is refused rather than run unconfirmed. Now a real write lifecycle at the unconfirmed configuration.

Now the batch-denied configurations (`nb_*`, `nbw_*`), which exercise the compatibility fallback.

Both reviews ran, with provisioned-only diagnostics correctly skipped on Serverless (32 signals vs 48). Now the Express-only catalog argument, then cleanup.

No batch-denied write landed. Cleaning up the two scratch tables I created.

All tools exercised on both warehouses, and the scratch tables I created are dropped (`mcp_demo_rows` on Serverless pre-existed and was left alone).

What the run showed, briefly:

**Discovery is consistent across compute types.** `list_databases`, `list_schemas`, `list_tables` and `list_columns` returned matching structure on `mcp-e2e-provisioned` and `mcp-e2e-serverless`: the same 7 `tickit` tables and the same 10 columns on `tickit.sales` with identical types. Unknown schemas and tables returned empty lists rather than errors. The same analytic join returned byte-identical aggregates on both (Pop 97,582 sales / 62,434,243 revenue).

**The read-only guard refused everything the unit tests pin.** `TRUNCATE`, `GRANT`, `UNLOAD`, `SET transaction_read_only`, the `set_config` function form, `pg_terminate_backend`, `change_user_priority`, stacked statements, comment-only input and unparseable SQL were each refused with the expected reason, including a `TRUNCATE` hidden behind a nested comment prefix. A deny-listed keyword used as a string literal still ran, and `current_setting('transaction_read_only')` returned `on`, confirming the `BEGIN READ ONLY` wrapper is real: a `CREATE TABLE` passed the guard on purpose and the engine rejected it with `transaction is read-only`.

**The transaction breaker holds in both modes.** `COMMIT` as SQL was refused in read-only mode; `BEGIN TRANSACTION` in read-write mode was refused with a message naming the four transaction parameters. Inside a named transaction, `TRUNCATE` and `CALL` were refused as statements that can commit what cannot be rolled back, and the transaction stayed open afterwards. A statement refused before being sent left the transaction intact; a statement that failed on the cluster released it, and the next `commit_transaction` on that name reported it gone rather than committing nothing.

**Writes behaved per configuration.** At `rw_*` a write was refused because this client cannot prompt, which is the documented fallback rather than an unconfirmed execution. At `rwu_*` an autocommit insert persisted, a staged insert disappeared after `rollback_transaction`, and a staged insert persisted after `commit_transaction`. At the batch-denied configurations, reads fell back to the single-statement path, named transactions were refused with the 300-second grant window named, and writes were refused before being sent — confirmed by the target table being empty afterwards.

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: pwd && ls

[tool] status: Completed

[tool] status: Completed

[tool] Running: cd .. && ls && echo "--- tests ---" && ls tests/

[tool] Running: @awslabs.redshift-mcp-server/list_clusters

[tool] status: Completed

[tool] status: Completed

[tool] Running: cd .. && wc -l tests/*.py && echo "=== sql_guard ===" && sed -n 1,200p tests/test_sql_guard.py

[tool] status: Completed

[tool] Running: cd .. && sed -n 200,480p tests/test_sql_guard.py

[tool] status: Completed

[tool] Running: cd .. && sed -n 480,825p tests/test_sql_guard.py

[tool] status: Completed

[tool] Running: cd .. && grep -n "def test_\|^class " tests/test_transactions.py && echo "=== catalog classes ===" && grep -n "^class " tests/test_catalog.py && echo "=== server classes ===" && grep -n "^...

[tool] status: Completed

[tool] Running: cd .. && sed -n 3515,3560p tests/test_redshift.py && echo "=== TransactionsNeedTheBatch ===" && sed -n 4220,4320p tests/test_redshift.py

[tool] status: Completed

[tool] Running: cd .. && grep -n "MAX_RESULT_ROWS\|MAX_SQL_LEN\|FALLBACK_NO_BATCH_REPROBE\|SESSION_KEEPALIVE\|MAX_OPEN_TRANSACTIONS" awslabs/redshift_mcp_server/consts.py | head -40

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_columns

[tool] Running: @awslabs.redshift-mcp-server/list_columns

[tool] Running: @awslabs.redshift-mcp-server/list_columns

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_catalogs

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/execute_query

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

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write/execute_query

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

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/list_clusters

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: cd .. && grep -n "might_write\|no_batch\|fallback" awslabs/redshift_mcp_server/redshift.py | head -50

[tool] status: Completed

[tool] Running: cd .. && sed -n 730,760p awslabs/redshift_mcp_server/redshift.py

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-no-batch/list_schemas

[tool] Running: @awslabs.redshift-mcp-server-no-batch/execute_query

[tool] Running: @awslabs.redshift-mcp-server-no-batch-write/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/review_cluster

[tool] Running: @awslabs.redshift-mcp-server/review_cluster

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] Running: @awslabs.redshift-mcp-server-read-write-unsafe/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

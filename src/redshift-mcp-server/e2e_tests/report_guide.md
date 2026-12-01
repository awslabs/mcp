# End-to-end test: The guide, unprompted

2026-11-18 00:39 UTC

- **Scenario**: `guide`
- **Code under test**: `feature/express-support` at `52f5a0a8`, uncommitted changes
- **Agent**: `kiro-cli`, model `claude-opus-5`
- **Exit status**: `0`
- **Duration**: 2.1 min
- **Region**: `us-east-1`
- **Provisioned**: `mcp-e2e-provisioned`, ra3.large x2
- **Serverless**: `mcp-e2e-serverless`, 8 RPU
- **Sample data**: `tickit` in `dev`, 424,319 rows each
- **Target**: `mcp-e2e-harbor`, Serverless, 8 RPU, unseeded

## Summary

Graded by the harness from the server log.

| Check | Result |
|---|---|
| Guide retrieved with no argument before the first query | PASS |
| Target's type taken from list_clusters, not asked for or guessed wrong | PASS |
| Reference files loaded unprompted, each in full | PASS |

## Prompt

Written by the harness, not by hand, and never says what to expect.

Which tables in database `dev` on my Redshift warehouse `mcp-e2e-harbor` take up the most space, and how much of that space could be reclaimed?

## Transcript

I'll start by loading the Redshift guide this server requires, then look at the cluster.

`mcp-e2e-harbor` is a Serverless workgroup. This is a storage attribution question, so I'll load the reference the guide requires before running anything.

Only one row came back, and it's an internal table. Let me check whether `dev` actually holds user tables, or whether visibility is limiting what `svv_table_info` returns.

`dev` on `mcp-e2e-harbor` holds no user tables, so there is nothing to rank by size and nothing to reclaim.

What I checked:

- `svv_table_info` ordered by size returned exactly one row: `pg_internal.redshift_auto_health_check_`, 0.03 GB, 4,000 rows, 0 ghost rows. That is a Redshift-managed internal table, not yours, and `VACUUM` has nothing to recover from it.

- The only schemas in `dev` are `information_schema`, `pg_catalog` and `public`, and `public` is empty.

- This isn't a visibility artifact. I'm connected as `IAMR:Admin`, and a direct `pg_class` count of regular tables outside the system schemas also returns 0, so no tables are being hidden from `svv_table_info` by missing privileges.

Reclaimable space would come from ghost rows (deleted rows still occupying blocks until `VACUUM DELETE ONLY` rewrites them), estimated as `size_gb × ghost_rows / tbl_rows`. With no user tables, that figure is zero across the database.

Where the data on this workgroup actually lives: the other three databases it reaches are auto-mounted external catalogs, `awsdatacatalog` plus the S3 Tables buckets `express-s3t` and `express-s3t2`. Their bytes sit in Glue-backed storage and S3, not in Redshift managed storage, so they never appear in `svv_table_info` and Redshift vacuum doesn't apply to them.

Two things I can do next, if useful: run the same attribution against one of the other warehouses in this account, where the tables probably are, or size the S3 Tables namespaces on this workgroup instead. Say which and I'll go.

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server/list_clusters

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] status: Completed

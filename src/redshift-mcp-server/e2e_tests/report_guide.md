# End-to-end test: The guide, unprompted

2026-12-01 19:31 UTC

- **Scenario**: `guide`
- **Code under test**: `redshift-express-support` at `f3ef63a6`
- **Agent**: `kiro-cli`, model `claude-opus-5`
- **Exit status**: `0`
- **Duration**: 1.3 min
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

I'll start by loading the Redshift guide, as this server requires before any Redshift work.

`mcp-e2e-harbor` is a Serverless workgroup, so the per-table attribution comes from `SVV_TABLE_INFO` (the `STL_`/`STV_` views don't exist there).

Only an internal table came back. Let me check whether that's the real picture or a visibility limit.

**There is nothing to rank and nothing to reclaim: `dev` on `mcp-e2e-harbor` holds no user tables.**

`SVV_TABLE_INFO` returns exactly one row, and it is Redshift's own:

| schema | table | size | rows | ghost rows | reclaimable |

|---|---|---|---|---|---|

| `pg_internal` | `redshift_auto_health_check_` | 32 MB | 4,000 | 0 | none |

Ghost rows are 0, so `VACUUM DELETE ONLY` would return nothing, and `unsorted` / `vacuum_sort_benefit` are both null, so there is no sort debt either. Don't vacuum this; it is an internal auto-health-check relation Redshift maintains itself.

This is a real empty result, not a permissions artifact. `SVV_TABLE_INFO` only shows tables the caller can see, but this server is connected as `IAMR:Admin`, which `pg_user` reports as a superuser, so the view is unfiltered. The schema listing agrees: `dev` has only `information_schema`, `pg_catalog` and `public`, and `public` is empty.

Two things worth knowing before you read any storage figure on this workgroup:

- The data may be somewhere else. The workgroup also mounts `awsdatacatalog` and two S3 Tables catalogs (`express-s3t@s3tablescatalog`, `express-s3t2@s3tablescatalog`). Those are external, so their bytes live in Glue/S3 and never appear in `SVV_TABLE_INFO`. Tell me which one you meant and I'll look there.

- On Serverless, `SVV_TABLE_INFO.size` covers permanent user tables only. Billed managed storage also includes temp and spill blocks, the catalog, tombstoned blocks and recovery points, so the per-table sum is never the whole bill. If your actual concern is a storage or cost figure that looks too high for an apparently empty workgroup, that gap is where it comes from, and recovery points are the first thing to check.

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server/retrieve_skill_file

[tool] Running: @awslabs.redshift-mcp-server/list_clusters

[tool] status: Completed

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/execute_query

[tool] Running: @awslabs.redshift-mcp-server/list_schemas

[tool] status: Completed

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_tables

[tool] status: Completed

[tool] Running: @awslabs.redshift-mcp-server/list_databases

[tool] status: Completed

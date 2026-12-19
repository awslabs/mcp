# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.1.0] - 2026-04-07

### Changed

- **BREAKING CHANGE:** Connection-based managed mode in `source_db_analyzer` now requires the Secrets Manager secret to contain a `host` field. If your secret only has `username` and `password`, add the `host` field matching your database endpoint before upgrading. RDS-managed secrets already include this field. RDS Data API mode and self-service mode are not affected.

### Added

- Hostname validation against Secrets Manager secret for connection-based managed mode, ensuring credentials are only used with the intended database host.

## [2.0.4] - 2025-11-21

### Added

- **DynamoDB Command Execution:** Added `execute_dynamodb_command` tool that integrates with [AWS API MCP Server](https://github.com/awslabs/mcp/tree/main/src/aws-api-mcp-server) to execute DynamoDB operations directly without requiring separate AWS API MCP Server configuration.

## [2.0.0] - 2025-09-11

### Removed

- **BREAKING CHANGE:** DynamoDB Native API functions have been removed in favour of the [AWS API MCP Server](https://github.com/awslabs/mcp/tree/main/src/aws-api-mcp-server).

- The following functionality has been removed:
  - Table Operations
  - Item Operations
  - Query and Scan Operations
  - Backup and Recovery Operations
  - Time to Live Operations
  - Export Operations
  - Tags and Resource Policies Operations
  - Miscellaneous Operations (describe endpoints and describe limits)

- **Migration:** Regenerate existing data access layers. Query results parsed by the base repository still include items whose key fields already contain a delimiter. `create`, `update` and `delete_entity` raise for those items when a checked main-table key field holds a delimiter, and so do `get` and `delete` when called with keys from the generated lookup builders. GSI key fields are checked only by the generated `build_gsi_*` methods, not on write. Rewrite affected field values without the delimiter before using the regenerated code on them.

## [1.0.0] - 2025-05-26

### Removed

- **BREAKING CHANGE:** Server Sent Events (SSE) support has been removed in accordance with the Model Context Protocol specification's [backwards compatibility guidelines](https://modelcontextprotocol.io/specification/2025-03-26/basic/transports#backwards-compatibility)
- This change prepares for future support of [Streamable HTTP](https://modelcontextprotocol.io/specification/draft/basic/transports#streamable-http) transport

## Unreleased

### Changed

- **BREAKING CHANGE:** Generated Python data access layers now raise `ValueError` when a key field value contains a delimiter from its key template, so a delimiter inside a value can no longer make two different sets of field values build the same key and overwrite each other's item. The delimiter is taken from the template (for example `#` in `{a}#{b}`, `|` in `{a}|{b}`). Checked: main-table keys that join two or more fields, main-table key fields in a table shared by several entities when another entity's template in the same key position could produce the same text (delimiters taken from that key position), and GSI key strings that join two or more fields. Not checked: a single-entity table's bare `{field}` key or single field behind a static prefix, multi-attribute GSI keys, bare `{field}` GSI templates, and templates whose fields are adjacent (`{a}{b}`) or separated only by letters or digits, and format specs that drop information (`{a:.1}`, `{a:.1f}`).
- **Migration:** Regenerate existing data access layers. Queries still return items whose key fields already contain a delimiter, but `create`, `get`, `update` and `delete` on them raise, and so do the generated GSI key builders when a checked GSI field holds one. Rewrite those field values without the delimiter before using the regenerated code on them.

### Security

- **CVE-2025-65896** — `asyncmy` (pulled in through `awslabs.mysql-mcp-server`)
  0.2.11 and earlier exposed an `escape_dict` path through which dict keys could
  reach SQL unescaped (GHSA-qhqw-rrw9-25rm, critical). Added a direct
  `asyncmy>=0.2.12` floor and relocked to 0.3.0.

### Added

- Initial project setup

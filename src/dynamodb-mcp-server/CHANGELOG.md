# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Fixed

- `generate_data_access_layer` printed the generation summary (and template warnings) to stdout. The server runs on the stdio transport, where stdout is the JSON-RPC channel, so those lines were sent to the MCP client as protocol data. They now go to the logger, which writes to stderr.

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

- **Migration:** Use the AWS API MCP Server to perform these operations going forward.

## [1.0.0] - 2025-05-26

### Removed

- **BREAKING CHANGE:** Server Sent Events (SSE) support has been removed in accordance with the Model Context Protocol specification's [backwards compatibility guidelines](https://modelcontextprotocol.io/specification/2025-03-26/basic/transports#backwards-compatibility)
- This change prepares for future support of [Streamable HTTP](https://modelcontextprotocol.io/specification/draft/basic/transports#streamable-http) transport

## Unreleased

### Security

- **CVE-2025-65896** — `asyncmy` (pulled in through `awslabs.mysql-mcp-server`)
  0.2.11 and earlier exposed an `escape_dict` path through which dict keys could
  reach SQL unescaped (GHSA-qhqw-rrw9-25rm, critical). Added a direct
  `asyncmy>=0.2.12` floor and relocked to 0.3.0.

### Added

- Initial project setup

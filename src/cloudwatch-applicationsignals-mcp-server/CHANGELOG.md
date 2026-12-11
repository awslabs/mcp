# Changelog

## [Unreleased]

### Added
- Dynamic instrumentation tools for interactively debugging live
  Application Signals services without redeploying:
  - `create_instrumentation`, `list_instrumentations`, `get_instrumentation`,
    `delete_instrumentation`, `batch_delete_instrumentations_by_scope`,
    `batch_delete_instrumentations_by_arns` for managing instrumentation
    configurations.
  - `get_instrumentation_configuration_status`, `check_instrumentation_status`
    for status inspection.
  - `search_snapshots_for_status_event`, `get_sample_snapshot_for_breakpoint`
    for analyzing captured snapshots from CloudWatch Logs.
  - Calls the public `application-signals` dynamic instrumentation operations
    (`boto3` >= 1.43.35).

### Fixed
- The SLI report used by `list_slis` and the group health audit now asks
  CloudWatch for the last `period_in_hours` hours in UTC. It was built from the
  host's local time and sent as UTC, so on a host outside UTC the window was
  shifted by the host's offset and recent SLO breaches could be missed.

## [0.1.0] - 2025-01-18

### Added
- Initial release of CloudWatch Application Signals MCP Server
- `list_monitored_services` tool for listing all monitored services
- `get_service_detail` tool for detailed service information
- Support for AWS Application Signals monitoring
- Integration with Claude Desktop and Amazon Q

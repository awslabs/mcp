# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Fixed

- The query check no longer rejects a valid PromQL query whose string literal contains a URL or a path, such as `probe_success{instance="https://example.com"}` or `node_filesystem_avail_bytes{mountpoint="/var/log"}`. The patterns are matched against the query with its string literals blanked out, and the query parameter in `make_request` is checked the same way

## [0.2.0] - 2024-06-01

### Changed

- Refactored to use workspace-based configuration model
- Added GetAvailableWorkspaces tool to list available Prometheus workspaces
- Modified all tools to require workspace_id parameter
- Removed requirement for Prometheus URL at startup
- Added per-request workspace configuration

## [0.1.1] - 2024-05-15

### Added

- Initial project setup

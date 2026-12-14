# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.0.2] - 2025-06-13

### Changed

- Certs directory and 'env' connection configure file should be located in
`$HOME/.keyspaces-mcp`
- README.md updates

## Unreleased

### Added

- Initial project setup

### Fixed

- `describeTable` now reports the table's partition key and clustering columns, and
  `analyzeQueryPerformance` uses them to detect full table scans and missing key filters

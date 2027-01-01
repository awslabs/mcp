# Changelog

All notable changes to the AWS HealthImaging MCP Server will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- `get_study_primary_image_sets`, `get_series_primary_image_set` and the DICOMweb study search returned no primary image sets: they compared the integer `version` with the string `'1'`. They now use the service's `isPrimary` flag.
- The same three tools asked `SearchImageSets` for 100 results (the service limit is 50) and read only the first page. They now ask for 50 and follow `nextToken`.
- The DICOMweb study search now decompresses gzipped image set metadata and returns the attributes under `Study.DICOM`. None of these changes has been tried against a live data store, and the study search is not confirmed to work end to end.

### Added
- Initial release of AWS HealthImaging MCP Server
- Data store management tools (list, get)
- Image set search and retrieval tools
- DICOM metadata access
- Image frame information retrieval
- Comprehensive documentation and examples
- Unit tests with pytest
- Development tooling (black, ruff, mypy)

## [0.1.0] - 2024-12-10

### Added
- Initial project structure
- Core MCP server implementation
- Basic HealthImaging API integration
- README with usage instructions
- Contributing guidelines
- Apache 2.0 license

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Added

- Initial project setup

### Fixed

- `list_computation_model_data_binding_usages` now reads and returns `dataBindingUsageSummaries`, the field the SiteWise `ListComputationModelDataBindingUsages` API actually returns. It previously read `computationModelSummaries`, so the tool always returned an empty list even when computation models used the filtered resource.

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Added

- Initial project setup

### Fixed

- `describe_default_encryption_configuration` and
  `put_default_encryption_configuration` now return the KMS key ARN from the
  API's `kmsKeyArn` response field as `kms_key_arn`. They previously read
  `kmsKeyId` from the response, which the API does not return, so
  `kms_key_id` was always empty. The `kms_key_id` input parameter is unchanged.
- `describe_asset_model` no longer returns `asset_model_version_description`:
  the `DescribeAssetModel` response has no such field. The model description
  and version are still returned from `assetModelDescription` and
  `assetModelVersion`.
- `execute_query` now returns only the fields the `ExecuteQuery` API sends
  (`columns`, `rows`, `next_token`). It previously returned `query_statistics`
  (always `{}`) and `query_status` (always `'COMPLETED'`) from response fields
  the API does not return; query status and execution statistics are not part
  of `ExecuteQuery`.

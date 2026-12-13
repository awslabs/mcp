# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Added

- Initial project setup

### Fixed

- `get_eni_details` no longer lists every security group in the region for a network interface that has none, such as a NAT gateway's. It called `DescribeSecurityGroups` with an empty `GroupIds` list, which returns all security groups.

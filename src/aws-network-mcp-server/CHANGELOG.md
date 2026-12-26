# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Added

- Initial project setup

### Fixed

- The VPC, Transit Gateway and Network Firewall flow-log tools now use `profile_name` when they read CloudWatch Logs, and the Network Firewall tool uses it to build the firewall ARN. Before, they read logs from the default profile's account.

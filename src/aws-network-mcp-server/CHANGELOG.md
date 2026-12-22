# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Added

- Initial project setup

### Fixed

- The Cloud WAN route tools (`get_all_cwan_routes`, `get_cwan_routes`) now
  return every route in a route table. Both made a single `GetNetworkRoutes`
  call, which returns one page and puts the rest behind `NextToken`, so a
  route table larger than one page was reported as if it were the whole one.

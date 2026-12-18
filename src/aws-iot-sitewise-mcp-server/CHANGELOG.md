# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Added

- Initial project setup

### Fixed

- Input validators now check the whole value. A value with a trailing newline (for example `us-east-1\n` or `P5D\n`) used to pass the regex checks, because `$` also matches before a final newline. `validate_client_token` also accepted any text after the first 36 non-space characters.

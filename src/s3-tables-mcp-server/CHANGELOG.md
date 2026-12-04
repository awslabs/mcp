# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Security

- The tool-call log is now off by default. Pass `--enable-logging` to turn it on; `MCP_SERVER_DISABLE_LOGGING=1` still turns it off, including the startup entry.
- The tool-call log no longer records tool argument values, tool responses, error messages or tracebacks. It records the tool name, argument names, the number of positional arguments, duration, and the exception class on errors. The startup entry no longer records the command line.
- On macOS and Linux, the log file and its backup are mode 0600 and existing log files are narrowed to 0600. A log directory the server creates is mode 0700; existing directories keep their permissions. On Windows, the files inherit the log directory's ACL.

### Changed

- The log file is rotated to a single `.1` backup at 10 MB.
- A failure to write the log prints a warning to stderr instead of exiting the server.
- The `--log-dir` help text now lists the actual default directories.

### Added

- Initial project setup, including core S3 Tables MCP server functionality, project structure, and essential dependencies.

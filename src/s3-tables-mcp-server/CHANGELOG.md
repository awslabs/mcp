# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Security

- The tool-call log is now off by default. Pass `--enable-logging` to turn it on; `MCP_SERVER_DISABLE_LOGGING` set to any non-empty value still turns it off, including the startup entry.
- Earlier versions logged full tool arguments and responses by default, to a file that may be readable by other users. If you used an earlier version, delete `mcp-server-awslabs.s3-tables-mcp-server.log*` from the log directory. Logging stays off unless `--enable-logging` is passed, so the server does not clean up or narrow old files itself.
- The tool-call log no longer records tool argument values, tool responses, error messages or tracebacks. It records the tool name, argument names, the number of positional arguments, duration, and the exception class on errors. The startup entry no longer records the command line.
- On macOS and Linux, the log file and its backup are mode 0600 and existing log files are narrowed to 0600. A log directory the server creates is mode 0700; existing directories keep their permissions. On Windows, the files inherit the log directory's ACL.
- On macOS and Linux, the server does not follow a symlink at the log file path, and writes no log to a directory that is not owned by the current user or is writable by group or others.

### Fixed

- `import_csv_to_table` and `import_parquet_to_table` no longer change values that do not fit the table's column type. A value like `1.9` for an integer column or `3000000000` for an int32 column used to be stored as `1` or a wrapped-around number, with a success response. The import now fails with an error that names the column, and no rows are written. Timestamps are still converted to the table's microsecond precision.
- Importing a file whose columns are in a different order than the table no longer fails with "Target schema's field names are not matching the table's field names". Columns are matched by name, and a nullable column the file leaves out is filled with nulls.

### Changed

- The log file is rotated to a single `.1` backup at 10 MB.
- A failure to write the log prints a warning to stderr instead of exiting the server.
- The `--log-dir` help text now lists the actual default directories.
- **Breaking:** `query_database`, `import_csv_to_table`, `import_parquet_to_table` and `append_rows_to_table` no longer accept `uri`, `rest_signing_name` or `rest_sigv4_enabled`. The catalog endpoint and signing settings are resolved from `region` through the same boto3 path as the server's other S3 Tables calls, so `AWS_USE_FIPS_ENDPOINT`, `AWS_USE_DUALSTACK_ENDPOINT`, `AWS_ENDPOINT_URL_S3TABLES` and their profile equivalents apply consistently. MCP clients that still send these fields continue to validate, and the fields are ignored. Direct Python callers must remove the keyword arguments.

### Added

- Initial project setup, including core S3 Tables MCP server functionality, project structure, and essential dependencies.

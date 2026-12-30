# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

- **Run batch tools send the API's parameter names**: `GetAHOBatch`, `ListAHORunsInBatch`, `CancelAHORunBatch`, `DeleteAHORunBatch` and `DeleteAHOBatch` send the batch ID as `batchId` instead of `id`, and `ListAHOBatches` and `ListAHORunsInBatch` send `max_results` as `maxItems` instead of `maxResults`; before, botocore rejected every call to these six tools with a parameter validation error. `ListAHORunsInBatch` now reads the runs from the response's `runs` list instead of `items`. `GetAHOBatch` returns `submittedTime`, `processedTime` and `failedTime` instead of `startTime` and `stopTime`, and each `ListAHOBatches` entry returns `createdAt`, `totalRuns` and `workflowId` instead of `arn`, `creationTime`, `startTime` and `stopTime`: the API returns none of the replaced fields, so they were always null
- **ZIP entry names checked (all transports)**: `PackageAHOWorkflow` rejects a `main_file_name` or `additional_files` key that is absolute or contains `..`, a backslash, any of `<` `>` `:` `"` `|` `?` `*`, a control, line-break, surrogate or Unicode format character, or a look-alike of `/`, `\`, `.` or `:`, or that has an empty or `.` folder or file name, a name ending in a dot or space, a name Windows reserves (such as `CON`, `NUL.txt` or `COM1`) or a name longer than 255 bytes in UTF-8. Names that differ only in letter case or Unicode form, and a name used both as a file and a folder, are refused. Spaces inside names are allowed
- **Timeline SVG line breaks escaped (all transports)**: `GenerateAHORunTimeline` writes every line break in task names and other text (`\n`, `\r`, U+0085, U+2028, U+2029) as a character reference, so text from a run cannot start a new line in the file
- **Breaking for stdio: local file paths are confined to allowed folders**: over `stdio`, tool arguments that name a local path (`PackageAHOWorkflow` `main_file_content`, `additional_files` and `output_path`; `CreateAHOWorkflow` and `CreateAHOWorkflowVersion` `definition_source` and `readme`; `GenerateAHORunTimeline` `output_path`; the lint tools' inputs) must resolve inside `~/.aws-healthomics-mcp/workdir` (created with mode `0700` on the first write), or inside the folders in the new `HEALTHOMICS_ALLOWED_LOCAL_DIRS` (a file system root is ignored). With only the default folder, relative paths (including any one-line value with `/` or a file name ending such as `nextflow.config`) are refused; with `HEALTHOMICS_ALLOWED_LOCAL_DIRS` set they resolve against its first folder instead of the working directory, and a missing one is `File not found`. A value with a `..` segment that looks like a path by the same rule (`../x/helper.py`) is refused, not used as text. A value that starts with two slashes or backslashes (a Windows network path) is refused before any filesystem call. A path is checked against the folders as written before it is resolved, then symlinks (and symlink loops) are checked on the resolved path, and nothing outside is opened, read or written. The refusal names the allowed folders and `HEALTHOMICS_ALLOWED_LOCAL_DIRS`, and not the requested path. `HEALTHOMICS_LOCAL_FILE_ACCESS=unrestricted` turns the folder check off (the output suffix and no-overwrite rules below still apply); `no-access` refuses local paths; any other value also refuses local paths and says which value is wrong. Network transports still refuse all local paths
- **Local output files**: `PackageAHOWorkflow` writes only `.zip` files and `GenerateAHORunTimeline` only `.svg` files, created without overwriting an existing file

- **Workflow linting process isolation**: Linters now run in an empty directory (with `-P` on Python 3.11+) to prevent workflow files from shadowing linter modules. WDL linting adds `--no-outside-imports` to prevent workflows from importing files outside their directory
- **Breaking for network transports: local file paths are stdio-only**: over `streamable-http` and `sse` (single- or multi-tenant), tools no longer read or write caller-selected paths on the server host. This covers `PackageAHOWorkflow` `main_file_content`, `additional_files`, and `output_path`; `CreateAHOWorkflow` and `CreateAHOWorkflowVersion` `definition_source` and `readme`; and `GenerateAHORunTimeline` `output_path`. Network callers send inline content or S3 URIs for input, and use an S3 `output_path` or the response for output. A single-line absolute path, or a whitespace-free relative path ending in `.md`, `.wdl`, `.nf`, `.cwl`, `.zip`, `.json`, `.yml`, `.yaml`, or `.config`, is rejected with an error without checking the filesystem. For `stdio`, see the confinement entries above
- **Breaking for network transports: workflow linting is stdio-only**: over `streamable-http` and `sse`, `LintAHOWorkflowDefinition` and `LintAHOWorkflowBundle` return `{"status": "error", "format": ..., "message": ...}` without linting, because miniwdl and cwltool resolve workflow imports from the local filesystem or the network. Linting over `stdio` is unchanged by this entry; what lint may load from inside a workflow is changed separately (lint confinement)
- **StartAHORunBatch default run settings**: `StartAHORunBatch` now accepts `networking_mode` and `configuration_name` (for VPC runs; batches otherwise use RESTRICTED networking), `log_level`, `engine_settings` (for example Nextflow profiles), `workflow_owner_id` and `output_bucket_owner_id` (cross-account), `priority`, `run_name` (a default run name), and `run_tags`, all forwarded in `defaultRunSetting`. `run_tags` tags each run; the existing `tags` parameter tags only the batch resource, and runs do not inherit it. Networking mode, configuration name, log level and `workflow_type` are checked locally before the API call. `workflow_type` is now documented and checked as the real API values (`PRIVATE` or `READY2RUN`), not workflow languages, and the tool description lists which settings per-run entries in `batch_run_settings` can override
- **Breaking for stdio: workflow lint loads only the submitted files**: `LintAHOWorkflowDefinition` and `LintAHOWorkflowBundle` run cwltool with a document fetcher that loads `$include`, `$import`, `$mixin` and `run:` references only from the temporary folder that holds the submitted workflow or bundle, and refuses every other reference, including URLs of any scheme, without reading or requesting it. `$schemas` documents are skipped (`--skip-schemas`). WDL lint refuses every import with a URI scheme, `http(s)` included, and opens a local import only if it is inside the temporary folder that holds the submitted files; single-file WDL lint now has its own temporary folder

## [0.1.7] - 2026-11-09

- **Output path layout for runs**: `StartAHORun` accepts an optional `output_uri_prefix_mode` (`SERVICE_DEFINED` or `NONE_WITH_OVERWRITE`). `SERVICE_DEFINED`, the HealthOmics default, writes outputs under `<output_uri>/<runId>/out/`; `NONE_WITH_OVERWRITE` writes them directly under `output_uri`, with logs still under `logs/<runId>/`, and overwrites same-named files from earlier runs without warning. The value is checked locally and sent only when provided, and `GetAHORun` now returns `outputUriPrefixMode`. Requires boto3/botocore >= 1.43.123

## [0.1.6] - 2026-10-27

- **ListAHORuns date filters**: `created_after` and `created_before` values without a UTC offset, such as `2024-01-01` or `2024-01-01T10:00`, are now treated as UTC instead of failing with "can't compare offset-naive and offset-aware datetimes"

## [0.1.5] - 2026-10-12

- **Session policies for runs**: `StartAHORun` and `StartAHORunBatch` accept an optional `session_policy` (inline IAM policy as a JSON string or object, max 2048 characters) that scopes down the run role; its shape and length are checked locally and it is sent minified, and `GetAHORun` now returns `sessionPolicy`. Requires boto3/botocore >= 1.43.90
- **StartAHORun tags**: `StartAHORun` now accepts an optional `tags` map that is applied to the run at start

## [0.1.1] - 2026-09-01

- **Remote Transport & Multi-Tenant Credential Resolution**: Added network transport selection and request-scoped, multi-tenant credential resolution
  - **Phase 1 (transport + credential seam)**: Selectable transport (`stdio`, `streamable-http`, `sse`) via `--transport` / `MCP_TRANSPORT`, with network bind configuration (`--host`/`--port`/`--path` and `MCP_HOST`/`MCP_PORT`/`MCP_PATH`); secure-by-default loopback binding with a startup warning (and no inbound auth) for non-loopback exposure; and an internal `CredentialResolver` seam in `utils/aws_utils.py` routing every tool's `boto3.Session` through a single choke point with no behavior change by default
  - **Phase 2 (multi-tenant)**: Opt-in multi-tenant mode via `--multi-tenant` / `MCP_MULTI_TENANT` (network transport only), selecting inbound identity mechanisms with `--inbound-auth` / `MCP_INBOUND_AUTH`. Three mechanisms with deterministic precedence (`sigv4` > `jwt` > `explicit`): forwarded-SigV4, JWT-to-STS exchange with ABAC session tags (`MCP_JWT_ROLE_ARN`), and explicit-credential headers. Credentials are derived fresh per request via an ASGI `IdentityMiddleware`, `aws_profile` is non-authoritative, partition caching is keyed and bounded per caller identity, and credential material is never logged

- **Remote-Deployment Integration Test Harness**: Added an opt-in `integration/` harness that provisions live AWS infrastructure to verify the server's `streamable-http` transport and multi-tenant credential resolution end-to-end behind real fronting layers, then tears it down
  - Zero-setup **AgentCore Runtime** deployment that auto-provisions the tenant IAM roles, the execution role, a Cognito identity provider (minting caller tokens), the DynamoDB role registry, the ECR image, and the AgentCore Runtime, with a one-shot `e2e` CLI that provisions, runs the tests, and tears everything down; plus an **API Gateway** deployment
  - `--inbound explicit` workaround to run the suite end-to-end in accounts whose SCPs deny `sts:TagSession`
  - Fully offline-testable (constructs no AWS client and opens no network connection when the opt-in signal is absent), including a boto-model smoke test that validates the AgentCore request shapes against the botocore service model
- **Multi-tenant pricing-client isolation fix**: The AWS Pricing client is now built per request instead of cached on the class, so multi-tenant cost analysis no longer reuses the first caller's credentials across requests (the public price values remain cached)

## [0.0.34] - 2026-04-02

- **Configuration Management Tools**: Added four new MCP tools for managing HealthOmics configurations
  - **CreateAHOConfiguration**: Create a new configuration with optional run settings, description, and tags
  - **GetAHOConfiguration**: Retrieve detailed configuration information including run settings and status
  - **ListAHOConfigurations**: List available configurations with pagination support
  - **DeleteAHOConfiguration**: Delete a configuration
- **Start Run VPC Networking Support**: Added `networking_mode` and `configuration_name` parameters to **StartAHORun** for launching workflow runs with VPC connectivity using a named configuration

## [0.0.30] - 2026-03-13

- **File Path & S3 URI Content Resolution**: Added shared content resolution utility enabling MCP tools to accept local file paths and S3 URIs as alternatives to inline content
  - New `content_resolver.py` utility with automatic detection of input type (local file, S3 URI, or inline content)
  - `lint_workflow_definition` and `lint_workflow_bundle` now accept local file paths and S3 URIs
  - `package_workflow` now accepts local file paths and S3 URIs for main file and additional files
  - New `definition_source` parameter in `create_workflow` and `create_workflow_version` replacing deprecated `definition_zip_base64`
  - `definition_zip_base64` retained as deprecated alias for backward compatibility
  - Security hardening: path traversal rejection, S3 URI format validation, configurable file size limits

## [0.0.29] - 2026-03-06

- **Sequence Store Management Tools**: Added 15 new MCP tools for managing HealthOmics Sequence Stores
  - **CreateAHOSequenceStore**: Create sequence stores with optional encryption, description, fallback location, and tags
  - **ListAHOSequenceStores**: List and filter sequence stores with pagination support
  - **GetAHOSequenceStore**: Retrieve detailed sequence store configuration and metadata
  - **UpdateAHOSequenceStore**: Update sequence store name, description, or fallback location with internal ETag management
  - **ListAHOReadSets**: List and filter read sets by sample ID, subject ID, reference ARN, status, file type, and date range
  - **GetAHOReadSetMetadata**: Retrieve detailed read set metadata including sequence information and file details
  - **StartAHOReadSetImportJob**: Import genomic files from S3 into a sequence store
  - **GetAHOReadSetImportJob**: Get import job status with per-source statuses
  - **ListAHOReadSetImportJobs**: List import jobs with pagination
  - **StartAHOReadSetExportJob**: Export read sets to S3
  - **GetAHOReadSetExportJob**: Get export job status
  - **ListAHOReadSetExportJobs**: List export jobs with pagination
  - **ActivateAHOReadSets**: Activate archived read sets
- **Reference Store Management Tools**: Added 10 new MCP tools for managing HealthOmics Reference Stores
  - **ListAHOReferenceStores**: List and filter reference stores with pagination support
  - **GetAHOReferenceStore**: Retrieve detailed reference store configuration and metadata
  - **ListAHOReferences**: List and filter references by name and status
  - **GetAHOReferenceMetadata**: Retrieve detailed reference metadata including file information
  - **StartAHOReferenceImportJob**: Import reference files from S3 into a reference store
  - **GetAHOReferenceImportJob**: Get import job status with per-source statuses
  - **ListAHOReferenceImportJobs**: List import jobs with pagination

## [0.0.27] - 2026-03-04

- **Run Cache Management Tools**: Added four new MCP tools for managing HealthOmics Run Caches
  - **CreateAHORunCache**: Create run caches with S3 URI validation and configurable cache behavior (CACHE_ALWAYS or CACHE_ON_FAILURE)
  - **GetAHORunCache**: Retrieve detailed run cache configuration and metadata with ISO 8601 datetime serialization
  - **ListAHORunCaches**: List and filter run caches by name, status, or cache behavior with pagination support
  - **UpdateAHORunCache**: Update run cache behavior, name, or description

- **Run Group Management Tools**: Added four new MCP tools for managing HealthOmics Run Groups
  - **CreateAHORunGroup**: Create run groups with configurable resource limits (CPUs, GPUs, duration, concurrent runs)
  - **GetAHORunGroup**: Retrieve detailed run group configuration and metadata
  - **ListAHORunGroups**: List and filter run groups with pagination support
  - **UpdateAHORunGroup**: Update run group resource limits and configuration
  - Added optional `run_group_id` parameter to **StartAHORun** for associating runs with a run group
  - Added optional `run_group_id` parameter to **ListAHORuns** for filtering runs by run group

## [0.0.26] - 2026-02-12

- **Agent Identification**: Added support for an `AGENT` environment variable that appends `agent/<value>` to the User-Agent string on all boto3 API calls, enabling traceability and attribution of requests to specific AI agents via CloudTrail and AWS service logs
  - New `AGENT_ENV` constant in `consts.py`
  - New `get_agent_value()` function with input sanitization (visible ASCII only)
  - Agent value appended to `user_agent_extra` on the botocore session as `agent/<lowercased_value>`
  - All service clients automatically inherit the user-agent suffix from the shared session

## [0.0.23] - 2026-02-04

- **ListECRRepositories**: List ECR repositories with HealthOmics accessibility status
- **CheckContainerAvailability**: Check if a container image is available in ECR and accessible by HealthOmics
- **CloneContaienrToECR**: Clone a container from a public registry into an ECR repository. Uses pull through caches when they exist otherwise uses CodeBuild to copy the image
- **CreateContainerRegistryMap**: Creates container registry maps suitable for use when creating a workflow.
- **GrantHealthOmicsRepositoryAccess**: Grant HealthOmics access to an ECR repository by updating its policy
- **ListPullThroughCacheRules**: List pull-through cache rules with HealthOmics usability status
- **CreatePullThroughCacheForHealthOmics**: Create a pull-through cache rule configured for HealthOmics
- **ValidateHealthOmicsECRConfig**: Validate ECR configuration for HealthOmics workflows

## [0.0.21] - 2026-01-21

- **Run Timeline Tool** - Generates a GANTT style timeline plot of a run as base64 encoded SVG
- **Run Analysis Tool** - Adds cost estimation and potential cost saving estimation based on AWS pricing and run duration

## [0.0.14] - 2025-11-13

- **Genomics File Search Tool** - Comprehensive file discovery across multiple storage systems
- Added `SearchGenomicsFiles` tool for intelligent file discovery across S3 buckets, HealthOmics sequence stores, and reference stores
- Pattern matching with fuzzy search capabilities for file paths and object tags
- Automatic file association detection (BAM/BAI indexes, FASTQ R1/R2 pairs, FASTA indexes, BWA index collections)
- Relevance scoring and ranking system based on pattern match quality, file type relevance, and associated files
- Support for standard genomics file formats: FASTQ, FASTA, BAM, CRAM, SAM, VCF, GVCF, BCF, BED, GFF, and their indexes
- Configurable S3 bucket paths via environment variables
- Structured JSON responses with comprehensive file metadata including storage class, size, and access paths
- Performance optimizations with parallel searches and result streaming

## [0.0.11] - 2025-09-29

- S3 URI support for workflow definitions in `CreateAHOWorkflow` and `CreateAHOWorkflowVersion` tools
  - Added `definition_uri` parameter as alternative to `definition_zip_base64`
  - Supports direct reference to workflow definition ZIP files stored in S3
  - Includes validation for S3 URI format and mutual exclusivity with base64 parameter
  - Added comprehensive test coverage for S3 URI functionality

## [0.0.5] - 2025-08-19

- Initial project setup

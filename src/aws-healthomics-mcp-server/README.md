# AWS HealthOmics MCP Server

A Model Context Protocol (MCP) server that provides AI assistants with comprehensive access to AWS HealthOmics services for genomic workflow management, execution, and analysis.

## Overview

AWS HealthOmics is a purpose-built service for storing, querying, and analyzing genomic, transcriptomic, and other omics data. This MCP server enables AI assistants to interact with HealthOmics workflows through natural language, making genomic data analysis more accessible and efficient.

## Key Capabilities

This MCP server provides tools for:

### 🧬 Workflow Management
- **Create and validate workflows**: Support for WDL, CWL, and Nextflow workflow languages
- **Lint workflow definitions**: Validate WDL and CWL workflows using industry-standard linting tools
- **Version management**: Create and manage workflow versions with different configurations
- **Package workflows**: Bundle workflow definitions into deployable packages

### 🚀 Workflow Execution
- **Start and monitor runs**: Execute workflows with custom parameters and monitor progress
- **Task management**: Track individual workflow tasks and their execution status
- **Resource configuration**: Configure compute resources, storage, and caching options

### 📊 Analysis and Troubleshooting
- **Performance analysis**: Analyze workflow execution performance and resource utilization
- **Failure diagnosis**: Comprehensive troubleshooting tools for failed workflow runs
- **Log access**: Retrieve detailed logs from runs, engines, tasks, and manifests
- **Vended metrics**: Query the fine-grained CPU, memory, GPU, network, filesystem I/O, and scratch-storage metrics that HealthOmics delivers into your account as CloudWatch OpenTelemetry metrics — retrieve time series, compare runs, aggregate across a workflow's runs, and get right-sizing suggestions

### 🔍 File Discovery and Search
- **Genomics file search**: Intelligent discovery of genomics files across S3 buckets, HealthOmics sequence stores, and reference stores
- **Pattern matching**: Advanced search with fuzzy matching against file paths and object tags
- **File associations**: Automatic detection and grouping of related files (BAM/BAI indexes, FASTQ pairs, FASTA indexes)
- **Relevance scoring**: Smart ranking of search results based on match quality and file relationships

### 🌍 Region Management
- **Multi-region support**: Get information about AWS regions where HealthOmics is available

## Available Tools

### Workflow Management Tools

1. **ListAHOWorkflows** - List available HealthOmics workflows with pagination support
2. **CreateAHOWorkflow** - Create new workflows with WDL, CWL, or Nextflow definitions from local ZIP files (stdio only), S3 URIs, or base64-encoded content, with optional container registry mappings
3. **GetAHOWorkflow** - Retrieve detailed workflow information and export definitions
4. **CreateAHOWorkflowVersion** - Create new versions of existing workflows from local ZIP files (stdio only), S3 URIs, or base64-encoded content, with optional container registry mappings
5. **ListAHOWorkflowVersions** - List all versions of a specific workflow
6. **LintAHOWorkflowDefinition** - Lint single WDL or CWL workflow files using miniwdl and cwltool, accepting local file paths, S3 URIs, or inline content (stdio only; see [Local file paths](#local-file-paths))
7. **LintAHOWorkflowBundle** - Lint multi-file WDL or CWL workflow bundles with import/dependency support, accepting local directories, ZIP files, S3 prefixes, or inline dictionaries (stdio only)
8. **PackageAHOWorkflow** - Package workflow files into base64-encoded ZIP format, accepting local file paths (stdio only), S3 URIs, or inline content

### Workflow Execution Tools

1. **StartAHORun** - Start workflow runs with custom parameters, resource configuration, optional VPC networking mode with a named configuration, optional tags, an optional inline IAM session policy to scope down the run role, and an optional output path layout: `SERVICE_DEFINED` (the default) writes outputs under a run ID folder, while `NONE_WITH_OVERWRITE` writes them directly under the output URI and overwrites same-named files from earlier runs without warning, so use a unique output URI per run unless overwriting is intended
2. **ListAHORuns** - List workflow runs with filtering by status and date ranges
3. **GetAHORun** - Retrieve detailed run information including status, metadata, and the output path layout when the service returns it
4. **ListAHORunTasks** - List tasks for specific runs with status filtering
5. **GetAHORunTask** - Get detailed information about specific workflow tasks

### Analysis and Troubleshooting Tools

1. **AnalyzeAHORunPerformance** - Analyze workflow run performance and resource utilization from manifest data, enriched with a vended-metrics pass: per-task resource signatures and bottleneck categories (CPU/memory/GPU/I/O), stuck-task verdicts for active runs, and observed-peak right-sizing suggestions
2. **DiagnoseAHORunFailure** - Comprehensive diagnosis of failed workflow runs with remediation suggestions
3. **GetAHORunLogs** - Access high-level workflow execution logs and events
4. **GetAHORunEngineLogs** - Retrieve workflow engine logs (STDOUT/STDERR) for debugging
5. **GetAHORunManifestLogs** - Access run manifest logs with runtime information and metrics
6. **GetAHOTaskLogs** - Get task-specific logs for debugging individual workflow steps

### Vended Metrics Tools

HealthOmics can deliver fine-grained run/task metrics (CPU, memory, GPU, network, run-filesystem I/O, and scratch storage) into your account as CloudWatch OpenTelemetry metrics. These tools query them through the CloudWatch PromQL API with your credentials. Availability varies with the run's storage configuration — the tools report expected absences with reasons instead of failing. Known limitations the tools surface automatically:

- Metrics exist only for runs started after the vended-metrics production launch (2026-09-09); older runs fall back to manifest-based analysis
- Tasks shorter than ~60 seconds may produce no datapoints (~30s sampling cadence)
- Scratch storage usage is sampled every ~20 minutes (measuring it walks the filesystem), so short-lived scratch peaks can be missed
- DYNAMIC (EFS) run-filesystem usage lags ~35 minutes; ingestion adds ~2 minutes end to end
- Delivery is at-least-once, not guaranteed, so isolated gaps are possible

1. **ListAHORunMetrics** - List which vended metric series actually exist for a run (per task), including which metrics are expected to be absent for the run's storage/scratch/GPU configuration and why. Use this first to detect availability.
2. **GetAHORunMetrics** - Retrieve normalized time series and summary statistics for a run's metrics, with task, direction (read/write, receive/transmit), and time-window filtering. Counters report window totals and average rates; gauges report min/max/average/last.
3. **CompareAHORunMetrics** - Compare two runs aligned by task name: wall-clock and per-task duration deltas plus the metric signatures with the largest changes. Useful for "why was this run slower?" and Static-vs-Dynamic storage comparisons.
4. **GetAHOWorkflowMetrics** - Aggregate metrics across a workflow's recent completed runs into per-task-name distributions (p50/p90/max of durations and resource peaks) for right-sizing and regression detection.

### File Discovery Tools

1. **SearchGenomicsFiles** - Intelligent search for genomics files across S3 buckets, HealthOmics sequence stores, and reference stores with pattern matching, file association detection, and relevance scoring

### Run Group Management Tools

1. **CreateAHORunGroup** - Create a new run group with optional resource limits (maxCpus, maxGpus, maxDuration, maxRuns) and tags
2. **GetAHORunGroup** - Retrieve detailed information about a specific run group
3. **ListAHORunGroups** - List available run groups with optional name filtering and pagination
4. **UpdateAHORunGroup** - Update an existing run group's name or resource limits

### Run Cache Management Tools

1. **CreateAHORunCache** - Create a new run cache with a cache behavior (CACHE_ALWAYS or CACHE_ON_FAILURE), S3 URI for cache storage, and optional name, description, tags, and cross-account bucket owner ID
2. **GetAHORunCache** - Retrieve detailed information about a specific run cache including configuration, status, and metadata
3. **ListAHORunCaches** - List available run caches with optional filtering by name, status, or cache behavior, with pagination support
4. **UpdateAHORunCache** - Update an existing run cache's cache behavior, name, or description

### Sequence Store Management Tools

1. **CreateAHOSequenceStore** - Create a new sequence store with optional encryption, description, fallback location, and tags
2. **ListAHOSequenceStores** - List sequence stores with optional name filtering and pagination
3. **GetAHOSequenceStore** - Get detailed information about a specific sequence store
4. **UpdateAHOSequenceStore** - Update a sequence store's name, description, or fallback location (manages ETags internally)
5. **ListAHOReadSets** - List read sets in a sequence store with filtering by sample ID, subject ID, reference ARN, status, file type, and date range
6. **GetAHOReadSetMetadata** - Get detailed metadata for a specific read set including sequence information and file details
7. **StartAHOReadSetImportJob** - Import genomic files from S3 into a sequence store with batch support
8. **GetAHOReadSetImportJob** - Get status and details of a read set import job including per-source statuses
9. **ListAHOReadSetImportJobs** - List import jobs for a sequence store with pagination
10. **StartAHOReadSetExportJob** - Export read sets from a sequence store to S3 with batch support
11. **GetAHOReadSetExportJob** - Get status and details of a read set export job
12. **ListAHOReadSetExportJobs** - List export jobs for a sequence store with pagination
13. **ActivateAHOReadSets** - Activate archived read sets for analysis access

### Reference Store Management Tools

1. **ListAHOReferenceStores** - List reference stores with optional name filtering and pagination
2. **GetAHOReferenceStore** - Get detailed information about a specific reference store
3. **ListAHOReferences** - List references in a reference store with optional name and status filtering
4. **GetAHOReferenceMetadata** - Get detailed metadata for a specific reference including file information
5. **StartAHOReferenceImportJob** - Import reference files from S3 into a reference store with batch support
6. **GetAHOReferenceImportJob** - Get status and details of a reference import job including per-source statuses
7. **ListAHOReferenceImportJobs** - List import jobs for a reference store with pagination

### Configuration Management Tools

1. **CreateAHOConfiguration** - Create a new HealthOmics configuration for workflow runs with optional run settings, description, and tags
2. **GetAHOConfiguration** - Get detailed information about a specific configuration including run settings and status
3. **ListAHOConfigurations** - List available configurations with pagination support
4. **DeleteAHOConfiguration** - Delete a configuration

### Region Management Tools

1. **GetAHOSupportedRegions** - List AWS regions where HealthOmics is available

## Instructions for AI Assistants

This MCP server enables AI assistants like Kiro, Cline, Cursor, and Windsurf to help users with AWS HealthOmics genomic workflow management. Here's how to effectively use these tools:

### Understanding AWS HealthOmics

AWS HealthOmics is designed for genomic data analysis workflows. Key concepts:

- **Workflows**: Computational pipelines written in WDL, CWL, or Nextflow that process genomic data
- **Runs**: Executions of workflows with specific input parameters and data
- **Tasks**: Individual steps within a workflow run
- **Storage Types**: STATIC (fixed storage) or DYNAMIC (auto-scaling storage)

### Workflow Management Best Practices

1. **Creating Workflows**:
   - **From local files** (stdio only; see [Local file paths](#local-file-paths)): Use `PackageAHOWorkflow` to bundle workflow files, then use the base64-encoded ZIP with `CreateAHOWorkflow`. Over `streamable-http` or `sse`, pass inline content or S3 URIs instead
   - **From S3**: Store your workflow definition ZIP file in S3 and reference it using the `definition_uri` parameter
   - Validate workflows with appropriate language syntax (WDL, CWL, Nextflow)
   - Include parameter templates to guide users on required inputs
   - Choose the appropriate method based on your workflow storage preferences

2. **S3 URI Support**:
   - Both `CreateAHOWorkflow` and `CreateAHOWorkflowVersion` support S3 URIs as an alternative to base64-encoded ZIP files
   - **Benefits of S3 URIs**:
     - Better for large workflow definitions (no base64 encoding overhead)
     - Easier integration with CI/CD pipelines that store artifacts in S3
     - Reduced memory usage during workflow creation
     - Direct reference to existing S3-stored workflow definitions
   - **Requirements**:
     - S3 URI must start with `s3://`
     - The S3 bucket must be in the same region as the HealthOmics service
     - Appropriate S3 permissions must be configured for the HealthOmics service
   - **Usage**: Specify either `definition_source` (local ZIP path over stdio only, S3 URI, or base64 content) OR `definition_uri`, but not both. The legacy `definition_zip_base64` parameter is still accepted as a deprecated alias.

3. **Version Management**:
   - Create new versions for workflow updates rather than modifying existing ones
   - Use descriptive version names that indicate changes or improvements
   - List versions to help users choose the appropriate one
   - Both base64 ZIP and S3 URI methods are supported for version creation

### Workflow Execution Guidance

1. **Starting Runs**:
   - Always specify required parameters: workflow_id, role_arn, name, output_uri
   - Choose appropriate storage type (DYNAMIC recommended for most cases)
   - Use meaningful run names for easy identification
   - Configure caching when appropriate to save costs and time

2. **Monitoring Runs**:
   - Use `ListAHORuns` with status filters to track active workflows
   - Check individual run details with `GetAHORun` for comprehensive status
   - Monitor tasks with `ListAHORunTasks` to identify bottlenecks

### Troubleshooting Failed Runs

When workflows fail, follow this diagnostic approach:

1. **Start with DiagnoseAHORunFailure**: This comprehensive tool provides:
   - Failure reasons and error analysis
   - Failed task identification
   - Log summaries and recommendations
   - Actionable troubleshooting steps

2. **Access Specific Logs**:
   - **Run Logs**: High-level workflow events and status changes
   - **Engine Logs**: Workflow engine STDOUT/STDERR for system-level issues
   - **Task Logs**: Individual task execution details for specific failures
   - **Manifest Logs**: Resource utilization and workflow summary information

3. **Performance Analysis**:
   - Use `AnalyzeAHORunPerformance` to identify resource bottlenecks
   - Review task resource utilization patterns
   - Optimize workflow parameters based on analysis results

4. **Vended Metrics Analysis** (when available):
   - Use `ListAHORunMetrics` first to check which metric series exist for a run — absence is often expected (feature launch date, storage configuration) and the tool explains why
   - Use `GetAHORunMetrics` for point queries, graphing, and per-task aggregation; note that I/O metrics are task-level only (there is no run-level I/O metric) and DYNAMIC (EFS) run-filesystem usage lags ~35 minutes
   - Use `CompareAHORunMetrics` to explain duration differences between two runs of the same workflow
   - Use `GetAHOWorkflowMetrics` for right-sizing questions ("what local disk should I set?") based on observed p90/max usage across runs

### Workflow Linting and Validation

The MCP server includes built-in workflow linting capabilities for validating WDL and CWL workflows before deployment:

1. **Lint Workflow Definitions**:
   - **Single files**: Use `LintAHOWorkflowDefinition` for individual workflow files
   - **Multi-file bundles**: Use `LintAHOWorkflowBundle` for workflows with imports and dependencies
   - **Syntax errors**: Catch parsing issues before deployment
   - **Missing components**: Identify missing inputs, outputs, or steps
   - **Runtime requirements**: Ensure tasks have proper runtime specifications
   - **Import resolution**: Validate imports and dependencies between files
   - **Best practices**: Get warnings about potential improvements

2. **Supported Formats**:
   - **WDL**: Uses miniwdl for comprehensive validation
   - **CWL**: Uses cwltool for standards-compliant validation

3. **No Additional Installation Required**:
   Both miniwdl and cwltool are included as dependencies and available immediately after installing the MCP server.

4. **stdio only**:
   Linting is available only when the server runs over `stdio`. Over `streamable-http` or `sse` both lint tools return `{"status": "error", "format": ..., "message": ...}` without linting, because the linters resolve workflow imports from the local filesystem or the network. See [Local file paths](#local-file-paths).

### What lint loads

Over `stdio`, the lint tools load only the files submitted for linting:

- **CWL:** `$include`, `$import`, `$mixin` and `run:` references load only files inside the lint tool's own temporary folder, which holds the submitted workflow or bundle. Any other reference (an outside path, a `../` path, a `file://` URI with a host, or a URL of any scheme, `http(s)` included) is not read or requested and is reported as a validation error. The fetcher's refusal does not repeat the reference; cwltool's own "undefined reference" message for a `run:` target does. `$schemas` documents are skipped (`--skip-schemas`). A multi-file CWL workflow is linted with `LintAHOWorkflowBundle`.
- **WDL:** miniwdl runs with a reader that refuses every import with a URI scheme (`http(s)`, `file:` and the rest) without a request, and opens a local import only if its real path is inside the lint tool's temporary folder (single-file lint now has its own). The refusal text does not repeat the import; miniwdl's own "Failed to import" line does. `--no-outside-imports` is still passed, but miniwdl ignores it while the confined reader is in place; the runner refuses to lint if miniwdl's `check` stops using that reader, and it also confines miniwdl's fallback reader. The lint subprocess gets no stdin, so an import of `/dev/fd/0` cannot read the client's stream.

### Genomics File Discovery

The MCP server includes a powerful genomics file search tool that helps users locate and discover genomics files across multiple storage systems:

1. **Multi-Storage Search**:
   - **S3 Buckets**: Search configured S3 bucket paths for genomics files
   - **HealthOmics Sequence Stores**: Discover read sets and their associated files
   - **HealthOmics Reference Stores**: Find reference genomes and associated indexes
   - **Unified Results**: Get combined, deduplicated results from all storage systems

2. **Intelligent Pattern Matching**:
   - **File Path Matching**: Search against S3 object keys and HealthOmics resource names
   - **Tag-Based Search**: Match against S3 object tags and HealthOmics metadata
   - **Fuzzy Matching**: Find files even with partial or approximate search terms
   - **Multiple Terms**: Support for multiple search terms with logical matching

3. **Automatic File Association**:
   - **BAM/CRAM Indexes**: Automatically group BAM files with their .bai indexes and CRAM files with .crai indexes
   - **FASTQ Pairs**: Detect and group R1/R2 read pairs using standard naming conventions (_R1/_R2, _1/_2)
   - **FASTA Indexes**: Associate FASTA files with their .fai, .dict, and BWA index collections
   - **Variant Indexes**: Group VCF/GVCF files with their .tbi and .csi index files
   - **Complete File Sets**: Identify complete genomics file collections for analysis pipelines

4. **Smart Relevance Scoring**:
   - **Pattern Match Quality**: Higher scores for exact matches, lower for fuzzy matches
   - **File Type Relevance**: Boost scores for files matching the requested type
   - **Associated Files Bonus**: Increase scores for files with complete index sets
   - **Storage Accessibility**: Consider storage class (Standard vs. Glacier) in scoring

5. **Comprehensive File Metadata**:
   - **Access Paths**: S3 URIs or HealthOmics S3 access point paths for direct data access
   - **File Characteristics**: Size, storage class, last modified date, and file type detection
   - **Storage Information**: Archive status and retrieval requirements
   - **Source System**: Clear indication of whether files are from S3, sequence stores, or reference stores

6. **Configuration and Setup**:
   - **S3 Bucket Configuration**: Set `GENOMICS_SEARCH_S3_BUCKETS` environment variable with comma-separated bucket paths
   - **Example**: `GENOMICS_SEARCH_S3_BUCKETS=s3://my-genomics-data/,s3://shared-references/hg38/`
   - **Permissions**: Ensure appropriate S3 and HealthOmics read permissions
   - **Performance**: Parallel searches across storage systems for optimal response times

7. **Performance Optimizations**:
   - **Smart S3 API Usage**: Optimized to minimize S3 API calls by 60-90% through intelligent caching and batching
   - **Lazy Tag Loading**: Only retrieves S3 object tags when needed for pattern matching
   - **Result Caching**: Caches search results to eliminate repeated S3 calls for identical searches
   - **Batch Operations**: Retrieves tags for multiple objects in parallel batches
   - **Configurable Performance**: Tune cache TTLs, batch sizes, and tag search behavior for your use case
   - **Path-First Matching**: Prioritizes file path matching over tag matching to reduce API calls

### File Search Usage Examples

1. **Find FASTQ Files for a Sample**:
   ```
   User: "Find all FASTQ files for sample NA12878"
   → Use SearchGenomicsFiles with file_type="fastq" and search_terms=["NA12878"]
   → Returns R1/R2 pairs automatically grouped together
   → Includes file sizes and storage locations
   ```

2. **Locate Reference Genomes**:
   ```
   User: "Find human reference genome hg38 files"
   → Use SearchGenomicsFiles with file_type="fasta" and search_terms=["hg38", "human"]
   → Returns FASTA files with associated .fai, .dict, and BWA indexes
   → Provides S3 access point paths for HealthOmics reference stores
   ```

3. **Search for Alignment Files**:
   ```
   User: "Find BAM files from the 1000 Genomes project"
   → Use SearchGenomicsFiles with file_type="bam" and search_terms=["1000", "genomes"]
   → Returns BAM files with their .bai index files
   → Ranked by relevance with complete file metadata
   ```

4. **Discover Variant Files**:
   ```
   User: "Locate VCF files containing SNP data"
   → Use SearchGenomicsFiles with file_type="vcf" and search_terms=["SNP"]
   → Returns VCF files with associated .tbi index files
   → Includes both S3 and HealthOmics store results
   ```

### Performance Tuning for File Search

The genomics file search includes several optimizations to minimize S3 API calls and improve performance:

1. **For Path-Based Searches** (Recommended):
   ```bash
   # Use specific file/sample names in search terms
   # This enables path matching without tag retrieval
   GENOMICS_SEARCH_ENABLE_S3_TAG_SEARCH=true  # Keep enabled for fallback
   GENOMICS_SEARCH_RESULT_CACHE_TTL=600       # Cache results for 10 minutes
   ```

2. **For Tag-Heavy Environments**:
   ```bash
   # Optimize batch sizes for your dataset
   GENOMICS_SEARCH_MAX_TAG_BATCH_SIZE=200     # Larger batches for better performance
   GENOMICS_SEARCH_TAG_CACHE_TTL=900          # Longer tag cache for frequently accessed objects
   ```

3. **For Cost-Sensitive Environments**:
   ```bash
   # Disable tag search if only path matching is needed
   GENOMICS_SEARCH_ENABLE_S3_TAG_SEARCH=false  # Eliminates all tag API calls
   GENOMICS_SEARCH_RESULT_CACHE_TTL=1800       # Longer result cache to reduce repeated searches
   ```

4. **For Development/Testing**:
   ```bash
   # Disable caching for immediate results during development
   GENOMICS_SEARCH_RESULT_CACHE_TTL=0         # No result caching
   GENOMICS_SEARCH_TAG_CACHE_TTL=0            # No tag caching
   GENOMICS_SEARCH_MAX_TAG_BATCH_SIZE=50      # Smaller batches for testing
   ```

**Performance Impact**: These optimizations can reduce S3 API calls by 60-90% and improve search response times by 5-10x compared to the unoptimized implementation.

### Common Use Cases

1. **Workflow Development**:
   ```
   User: "Help me create a new genomic variant calling workflow"
   → Option A: Use PackageAHOWorkflow to bundle files, then CreateAHOWorkflow with base64 ZIP
   → Option B: Upload workflow ZIP to S3, then CreateAHOWorkflow with S3 URI
   → Validate syntax and parameters
   → Choose method based on workflow size and storage preferences
   ```

2. **Production Execution**:
   ```
   User: "Run my alignment workflow on these FASTQ files"
   → Use SearchGenomicsFiles to find FASTQ files for the run
   → Use StartAHORun with appropriate parameters
   → Monitor with ListAHORuns and GetAHORun
   → Track task progress with ListAHORunTasks
   ```

3. **Troubleshooting**:
   ```
   User: "My workflow failed, what went wrong?"
   → Use DiagnoseAHORunFailure for comprehensive analysis
   → Access specific logs based on failure type
   → Provide actionable remediation steps
   ```

4. **Performance Optimization**:
   ```
   User: "How can I make my workflow run faster?"
   → Use AnalyzeAHORunPerformance to identify bottlenecks
   → Review resource utilization patterns
   → Suggest optimization strategies
   ```

5. **Workflow Validation**:
   ```
   User: "Check if my WDL workflow is valid"
   → Use LintAHOWorkflowDefinition for single files
   → Use LintAHOWorkflowBundle for multi-file workflows with imports
   → Check for missing inputs, outputs, or runtime requirements
   → Validate import resolution and dependencies
   → Get detailed error messages and warnings
   ```

### Important Considerations

- **IAM Permissions**: Ensure proper IAM roles with HealthOmics permissions
- **Regional Availability**: Use `GetAHOSupportedRegions` to verify service availability
- **Cost Management**: Monitor storage and compute costs, especially with STATIC storage
- **Data Security**: Follow genomic data handling best practices and compliance requirements
- **Resource Limits**: Be aware of service quotas and limits for concurrent runs

### Error Handling

When tools return errors:
- Check AWS credentials and permissions
- Verify resource IDs (workflow_id, run_id, task_id) are valid
- Ensure proper parameter formatting and required fields
- Use diagnostic tools to understand failure root causes
- Provide clear, actionable error messages to users

### Pagination

Most `List*` tools, plus `ListECRRepositories`, `ListPullThroughCacheRules`,
and `SearchGenomicsFiles`, add a `pagination` block to their response, in
addition to whatever continuation field they already return. This does not
cover every tool with "List" in its name: `ListAHORunMetrics` and the
CloudWatch-log tools (`GetAHORunLogs`, `GetAHORunManifestLogs`,
`GetAHORunEngineLogs`, `GetAHOTaskLogs`) drain their own pagination internally
before returning and never carry this block.

```json
"pagination": {
  "isComplete": false,
  "returnedCount": 25,
  "nextToken": "<echoed token>",
  "instruction": "PARTIAL RESULTS -- this is one page, not the full set. ..."
}
```

- `isComplete` is `false` whenever more results exist and `true` once they
  don't -- the block is always present, on every page, so an AI assistant
  never has to guess whether a response is the full result set.
- `nextToken` is only present when `isComplete` is `false`, and echoes the
  same token already in the response (`nextToken` or `next_token` for most
  tools, `continuation_token` for `SearchGenomicsFiles`).
- `instruction` is an imperative, tool-specific sentence naming the real
  registered tool and its actual continuation parameter -- call that tool
  again with the echoed token and repeat until `isComplete` is `true` before
  answering questions about totals or "all" results.

**Known limitation:** `ListAHORuns` with `created_after`/`created_before` set
applies its date filter client-side after fetching a page and, if that leaves
more matching runs than `max_results`, truncates without a continuation
token (a pre-existing limitation, independent of this pagination block).
When that happens `pagination.isComplete` will read `true` even though
more matching runs exist; use a narrower date range or omit the date filter
if you need guaranteed completeness.

This block is additive: it never renames, moves, or removes an existing
field.

## Installation

| Kiro | Cursor | VS Code |
|:----:|:------:|:-------:|
| [![Add to Kiro](https://kiro.dev/images/add-to-kiro.svg)](https://kiro.dev/launch/mcp/add?name=awslabs.aws-healthomics-mcp-server&config=%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22awslabs.aws-healthomics-mcp-server%40latest%22%5D%2C%22env%22%3A%7B%22AWS_REGION%22%3A%22us-east-1%22%2C%22AWS_PROFILE%22%3A%22your-profile%22%2C%22FASTMCP_LOG_LEVEL%22%3A%22WARNING%22%7D%7D) | [![Install MCP Server](https://cursor.com/deeplink/mcp-install-light.svg)](https://cursor.com/en/install-mcp?name=awslabs.aws-healthomics-mcp-server&config=eyJjb21tYW5kIjoidXZ4IGF3c2xhYnMuYXdzLWhlYWx0aG9taWNzLW1jcC1zZXJ2ZXJAbGF0ZXN0IiwiZW52Ijp7IkFXU19SRUdJT04iOiJ1cy1lYXN0LTEiLCJBV1NfUFJPRklMRSI6InlvdXItcHJvZmlsZSIsIkZBU1RNQ1BfTE9HX0xFVkVMIjoiV0FSTklORyJ9fQ%3D%3D) | [![Install on VS Code](https://img.shields.io/badge/Install_on-VS_Code-FF9900?style=flat-square&logo=visualstudiocode&logoColor=white)](https://insiders.vscode.dev/redirect/mcp/install?name=AWS%20HealthOmics%20MCP%20Server&config=%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22awslabs.aws-healthomics-mcp-server%40latest%22%5D%2C%22env%22%3A%7B%22AWS_REGION%22%3A%22us-east-1%22%2C%22AWS_PROFILE%22%3A%22your-profile%22%2C%22FASTMCP_LOG_LEVEL%22%3A%22WARNING%22%7D%7D) |

Install using uvx:

```bash
uvx awslabs.aws-healthomics-mcp-server
```

Or install from source:

```bash
git clone <repository-url>
cd mcp/src/aws-healthomics-mcp-server
uv sync
uv run -m awslabs.aws_healthomics_mcp_server.server
```

## Configuration

### Environment Variables

#### Core Configuration

- `AWS_REGION` - AWS region for HealthOmics operations (default: us-east-1)
- `AWS_PROFILE` - AWS profile for authentication
- `FASTMCP_LOG_LEVEL` - Server logging level (default: WARNING)
- `HEALTHOMICS_DEFAULT_MAX_RESULTS` - Default maximum number of results for paginated API calls (default: 10)
- `HEALTHOMICS_ALLOWED_LOCAL_DIRS` - Folders (absolute paths separated by `:`, `;` on Windows) that tool arguments may read from or write to over stdio (default: `~/.aws-healthomics-mcp/workdir`). See [Local file paths](#local-file-paths)
- `HEALTHOMICS_LOCAL_FILE_ACCESS` - `workdir` (default: confine local paths to the allowed folders), `no-access` (refuse local paths), or `unrestricted` (no folder check)

#### Genomics File Search Configuration

- `GENOMICS_SEARCH_S3_BUCKETS` - Comma-separated list of S3 bucket paths to search for genomics files (e.g., "s3://my-genomics-data/,s3://shared-references/")
- `GENOMICS_SEARCH_ENABLE_S3_TAG_SEARCH` - Enable/disable S3 tag-based searching (default: true)
  - Set to `false` to disable tag retrieval and only use path-based matching
  - Significantly reduces S3 API calls when tag matching is not needed
- `GENOMICS_SEARCH_MAX_TAG_BATCH_SIZE` - Maximum objects to retrieve tags for in a single batch (default: 100)
  - Larger values improve performance for tag-heavy searches but use more memory
  - Smaller values reduce memory usage but may increase API call latency
- `GENOMICS_SEARCH_RESULT_CACHE_TTL` - Result cache TTL in seconds (default: 600)
  - Set to `0` to disable result caching
  - Caches complete search results to eliminate repeated S3 calls for identical searches
- `GENOMICS_SEARCH_TAG_CACHE_TTL` - Tag cache TTL in seconds (default: 300)
  - Set to `0` to disable tag caching
  - Caches individual object tags to avoid duplicate retrievals across searches
- `GENOMICS_SEARCH_MAX_CONCURRENT` - Maximum concurrent S3 bucket searches (default: 10)
- `GENOMICS_SEARCH_TIMEOUT_SECONDS` - Search timeout in seconds (default: 300)
- `GENOMICS_SEARCH_ENABLE_HEALTHOMICS` - Enable/disable HealthOmics sequence/reference store searches (default: true)

> **Note for Large S3 Buckets**: When searching very large S3 buckets (millions of objects), the genomics file search may take longer than the default MCP client timeout. If you encounter timeout errors, increase the MCP server timeout by adding a `"timeout"` property to your MCP server configuration (e.g., `"timeout": 300000` for five minutes, specified in milliseconds). This is particularly important when using the search tool with extensive S3 bucket configurations or when `GENOMICS_SEARCH_ENABLE_S3_TAG_SEARCH=true` is used with large datasets. The value of `"timeout"` should always be greater than the value of `GENOMICS_SEARCH_TIMEOUT_SECONDS` if you want to prevent the MCP timeout from preempting the genomics search timeout

#### Agent Identification

- `AGENT` - Agent identifier appended to the User-Agent string on all boto3 API calls as `agent/<value>` (optional)
  - **Use case**: Attributing API calls to specific AI agents for traceability via CloudTrail and AWS service logs
  - **Behavior**: When set, the value is sanitized to visible ASCII characters (0x20-0x7E), stripped of leading/trailing whitespace, lowercased, and appended to the User-Agent header as `agent/<value>`
  - **Validation**: Empty, whitespace-only, or values that become empty after sanitization are treated as unset
  - **Example**: `export AGENT=KIRO` produces `User-Agent: ... agent/kiro`

#### Testing Configuration Variables

The following environment variables are primarily intended for testing scenarios, such as integration testing against mock service endpoints:

- `HEALTHOMICS_SERVICE_NAME` - Override the AWS service name used by the HealthOmics client (default: omics)
  - **Use case**: Testing against mock services or alternative implementations
  - **Validation**: Cannot be empty or whitespace-only; falls back to default with warning if invalid
  - **Example**: `export HEALTHOMICS_SERVICE_NAME=omics-mock`

- `HEALTHOMICS_ENDPOINT_URL` - Override the endpoint URL used by the HealthOmics client
  - **Use case**: Integration testing against local mock services or alternative endpoints
  - **Validation**: Must begin with `http://` or `https://`; ignored with warning if invalid
  - **Example**: `export HEALTHOMICS_ENDPOINT_URL=http://localhost:8080`
  - **Note**: Only affects the HealthOmics client; other AWS services use default endpoints

> **Important**: These testing configuration variables should only be used in development and testing environments. In production, always use the default AWS HealthOmics service endpoints for security and reliability.

### AWS Credentials

This server requires AWS credentials with appropriate permissions for HealthOmics operations. Configure using:

1. AWS CLI: `aws configure`
2. Environment variables: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`
3. IAM roles (recommended for EC2/Lambda)
4. AWS profiles: Set `AWS_PROFILE` environment variable

### Required IAM Permissions

The following IAM permissions are required:

```json
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": [
                "omics:ListWorkflows",
                "omics:CreateWorkflow",
                "omics:GetWorkflow",
                "omics:CreateWorkflowVersion",
                "omics:ListWorkflowVersions",
                "omics:StartRun",
                "omics:ListRuns",
                "omics:GetRun",
                "omics:ListRunTasks",
                "omics:GetRunTask",
                "omics:CreateRunGroup",
                "omics:GetRunGroup",
                "omics:ListRunGroups",
                "omics:UpdateRunGroup",
                "omics:CreateRunCache",
                "omics:GetRunCache",
                "omics:ListRunCaches",
                "omics:UpdateRunCache",
                "omics:ListSequenceStores",
                "omics:ListReadSets",
                "omics:GetReadSetMetadata",
                "omics:ListReferenceStores",
                "omics:ListReferences",
                "omics:GetReferenceMetadata",
                "omics:CreateSequenceStore",
                "omics:GetSequenceStore",
                "omics:UpdateSequenceStore",
                "omics:StartReadSetImportJob",
                "omics:GetReadSetImportJob",
                "omics:ListReadSetImportJobs",
                "omics:StartReadSetExportJob",
                "omics:GetReadSetExportJob",
                "omics:ListReadSetExportJobs",
                "omics:StartReadSetActivationJob",
                "omics:GetReferenceStore",
                "omics:StartReferenceImportJob",
                "omics:GetReferenceImportJob",
                "omics:ListReferenceImportJobs",
                "omics:CreateConfiguration",
                "omics:GetConfiguration",
                "omics:ListConfigurations",
                "omics:DeleteConfiguration",
                "logs:DescribeLogGroups",
                "logs:DescribeLogStreams",
                "logs:GetLogEvents",
                "cloudwatch:GetMetricData",
                "cloudwatch:ListMetrics"
            ],
            "Resource": "*"
        },
        {
            "Effect": "Allow",
            "Action": [
                "s3:ListBucket",
                "s3:GetObject",
                "s3:GetObjectTagging",
                "s3:HeadBucket"
            ],
            "Resource": [
                "arn:aws:s3:::*genomics*",
                "arn:aws:s3:::*genomics*/*",
                "arn:aws:s3:::*omics*",
                "arn:aws:s3:::*omics*/*"
            ]
        },
        {
            "Effect": "Allow",
            "Action": [
                "iam:PassRole"
            ],
            "Resource": "arn:aws:iam::*:role/HealthOmicsExecutionRole*"
        }
    ]
}
```

**Note**: The S3 permissions above use wildcard patterns for genomics-related buckets. In production, replace these with specific bucket ARNs that you want to search. For example:

```json
{
    "Effect": "Allow",
    "Action": [
        "s3:ListBucket",
        "s3:GetObject",
        "s3:GetObjectTagging",
        "s3:HeadBucket"
    ],
    "Resource": [
        "arn:aws:s3:::my-genomics-data",
        "arn:aws:s3:::my-genomics-data/*",
        "arn:aws:s3:::shared-references",
        "arn:aws:s3:::shared-references/*"
    ]
}
```

## Remote Transport (HTTP/SSE)

By default the server runs over **stdio**, which is ideal for local, single-user use with an MCP client. The server can also run as a network-accessible service over HTTP-based transports (`streamable-http` or `sse`) for hosted and remote scenarios.

> **Security:** By default the server performs **no inbound authentication** of its own. [Multi-tenant mode](#multi-tenant-mode) adds per-request identity but does **not** change this: the server relies on the fronting layer to authenticate the caller and does not repeat that check itself. It does not validate SigV4 signatures or verify JWT signatures — it trusts the credentials the fronting layer forwards, and for `jwt` it only decodes the token's claims while the fronting layer is responsible for cryptographically verifying the signature. It binds only to the loopback address (`127.0.0.1`) by default, so it is not reachable from the network. Exposing the server on a non-loopback address **requires** an external fronting authentication layer (see [Securing non-loopback exposure](#securing-non-loopback-exposure)). When a non-loopback host is configured, the server logs a warning at startup and still binds — it does not refuse.
>
> A non-loopback bind is **not** the same as "no fronting layer," which is why the server warns rather than failing. Binding a non-loopback host is expected and often required in containerized or orchestrated deployments where the process must listen on the container interface (for example `0.0.0.0`) but the authentication/authorization boundary lives one layer out — a sidecar proxy, an ingress or API gateway, a service mesh enforcing mTLS, a restrictive security group, or the [AgentCore Runtime](#securing-non-loopback-exposure) that is the sole ingress. The server cannot detect from inside the process whether such a boundary exists, so it warns and defers the decision to the operator rather than breaking these valid setups. What the warning guards against is the unsafe case: a non-loopback bind with **no** access control at any layer, which exposes unauthenticated AWS access to anyone who can reach the port.

### Transport selection

The transport is selected with the `--transport` flag or the `MCP_TRANSPORT` environment variable. When both are supplied, the command-line flag wins. An unset, empty, or whitespace-only value selects `stdio`; any other unsupported value causes the server to log an error and exit without starting.

| Transport mode | Flag | Environment variable | Start command |
|----------------|------|----------------------|---------------|
| `stdio` (default) | `--transport stdio` | `MCP_TRANSPORT=stdio` | `uv run -m awslabs.aws_healthomics_mcp_server.server` |
| `streamable-http` | `--transport streamable-http` | `MCP_TRANSPORT=streamable-http` | `uv run -m awslabs.aws_healthomics_mcp_server.server --transport streamable-http --host 127.0.0.1 --port 8000 --path /mcp` |
| `sse` | `--transport sse` | `MCP_TRANSPORT=sse` | `uv run -m awslabs.aws_healthomics_mcp_server.server --transport sse` |

Each start command also has an environment-variable equivalent, for example:

```bash
# streamable-http via environment variables
export MCP_TRANSPORT=streamable-http
export MCP_HOST=127.0.0.1
export MCP_PORT=8000
export MCP_PATH=/mcp
uv run -m awslabs.aws_healthomics_mcp_server.server

# sse via environment variables
MCP_TRANSPORT=sse uv run -m awslabs.aws_healthomics_mcp_server.server
```

### Local file paths

Some tool arguments accept a path on the server host: `main_file_content`, `additional_files`, and `output_path` (`PackageAHOWorkflow`), `definition_source` and `readme` (`CreateAHOWorkflow`, `CreateAHOWorkflowVersion`), `output_path` (`GenerateAHORunTimeline`), and the inputs of the lint tools. Local paths are supported only over `stdio`, where the caller is the local user who launched the server.

Over `stdio`, local paths must be inside an allowed folder, because the agent that chooses the arguments can be steered by text it reads (prompt injection):

- **Default folder:** `~/.aws-healthomics-mcp/workdir`. It is not the server's working directory, which the MCP client chooses and may be `/` or your home folder. The server does not create the folder at startup; the first local write (for example `output_path='/home/me/.aws-healthomics-mcp/workdir/wf.zip'`) creates it and any missing subfolders, readable only by you (mode `0700`). To read workflow files, put them in this folder or allow another folder. With only the default folder, tool arguments must be absolute paths: a relative path such as `main.wdl` is refused, so it never silently picks up a file another project left in the shared folder. A single-line value with no whitespace that contains `/` or ends in a file name ending of letters (`scripts/helper.py`, `nextflow.config`, `a.b`) counts as a relative path and is refused. Other one-line values (`version 1.0`, one-line JSON or YAML, base64, `1.0`) stay inline content. To send one line of inline text that only looks like a path (`N/A`, `example.com`, `a.b`), end it with a newline; any value with a line break is inline content. An absolute path that is also valid padded base64 (for example `/usr/bin/env`) is kept as inline base64 content, as base64 always has been; nothing is read. A value with a `..` segment that is a path by the same rule (an absolute path, a workflow file suffix, `/`, or a file name ending, for example `../x/helper.py` or `sub/../x.py`) is refused too, in every mode, not used as text.
- **Allow other folders:** set `HEALTHOMICS_ALLOWED_LOCAL_DIRS` to absolute folder paths separated by `:` (`;` on Windows), for example `HEALTHOMICS_ALLOWED_LOCAL_DIRS=/home/me/workflows:/data/pipelines`. This replaces the default folder, and relative paths in tool arguments then resolve against the first folder listed. A missing value that is a path by the rule above (`scripts/helper.py`, `nextflow.config`) is then `File not found`, not used as text, so both modes treat such values the same way. A file system root (`/`) is ignored with a warning; the home folder (or a folder that contains it) is allowed but logged as a warning, because it holds credentials and shell start-up files, and so is a system folder such as `/proc`, `/sys`, `/dev`, `/etc`, `/boot` or `/run`.
- **Turn the folder check off:** `HEALTHOMICS_LOCAL_FILE_ACCESS=unrestricted` removes the folder check: tools can read and write any path the user can, and relative paths resolve against the working directory. It does not restore every earlier behavior: outputs must still end in `.zip` or `.svg` and never overwrite a file. `HEALTHOMICS_LOCAL_FILE_ACCESS=no-access` refuses every local path. The default is `workdir`. Any other value (for example `no_access`) refuses every local path with an error that names the bad value.
- **Checked as written, then on the resolved path:** a value that starts with two slashes or backslashes (a Windows network path such as `\\host\share`) is refused in every mode, before any filesystem call. An absolute path must be inside an allowed folder as written (the folder as configured, or its resolved form, so a symlinked home folder works); a path outside them is refused without being looked up. The path is then resolved, following symlinks, and checked again, so a link inside the folder that points outside is refused, and every file found in a directory is checked. A symlink loop is refused, and so is anything that is not a regular file (a FIFO, socket or device), including inside a folder that is read, so a read can never block on it. `~` is not expanded. A link that leads from outside into an allowed folder is refused, because the path as written is outside. On Windows, a symlink or junction inside an allowed folder that points to a network path is still followed when the path is resolved.
- **Writes:** `output_path` must end in `.zip` (`PackageAHOWorkflow`) or `.svg` (`GenerateAHORunTimeline`), and an existing file is never overwritten.

Over `streamable-http` and `sse`, single- or multi-tenant, tools never read or write a caller-selected local path:

- **Input:** send inline content (workflow text, base64 ZIP, or markdown) or an S3 URI (`s3://bucket/key`).
- **Output:** use an S3 `output_path`, or omit `output_path` to receive the result in the response.
- **Path attempts are rejected, not probed:** a single-line absolute path, or a single-line relative path without whitespace ending in `.md`, `.wdl`, `.nf`, `.cwl`, `.zip`, `.json`, `.yml`, `.yaml`, or `.config` (for example `main.wdl`, `docs/README.md` or `nextflow.config`), returns an error. The server does not look at its filesystem to decide. Any other string, including multi-line workflow text and base64, is treated as inline content.
- **Linting is unavailable:** `LintAHOWorkflowDefinition` and `LintAHOWorkflowBundle` return an error without linting.

### ZIP entry names and timeline SVG text

These checks apply over every transport:

- **ZIP entry names:** `PackageAHOWorkflow` stores `main_file_name` and the keys of `additional_files` as ZIP entry names. Each must be a relative path without `..`, backslashes, any of `<` `>` `:` `"` `|` `?` `*`, control, line-break, surrogate or Unicode format characters (such as U+202E or U+200B), characters whose NFKC form contains `/`, `\`, `.` or `:` (such as U+FF0F), or the slash look-alikes U+2044, U+2215, U+2216, U+29F5, U+29F8 and U+29F9. No folder or file name may be empty or `.` (so no leading `./`, no `//` and no trailing `/`), end in a dot or a space, be a name Windows reserves (`CON`, `PRN`, `AUX`, `NUL`, `CONIN$`, `CONOUT$`, `COM0`-`COM9`, `LPT0`-`LPT9` and the superscript `COM¹`-`COM³` and `LPT¹`-`LPT³`, with or without an extension), or be longer than 255 bytes in UTF-8, and the whole name may not be longer than 4096 bytes. Two names that differ only in letter case or Unicode normalization, and a name used both as a file and as a folder, are refused because they collide when the ZIP is extracted. Spaces inside names are allowed.
- **Timeline SVG text:** `GenerateAHORunTimeline` writes every line break in task names and other text (`\n`, `\r`, U+0085, U+2028, U+2029) as a character reference, so text from a run cannot start a new line in the file. Viewers still show the line breaks in tooltips.

### Network bind configuration

When a network transport (`streamable-http` or `sse`) is selected, the bind address, port, and request path are configured with the following flags and environment variables. When both a flag and its environment variable are supplied, the command-line flag wins. These values are ignored when the transport is `stdio`.

| Value | Flag | Environment variable | Default |
|-------|------|----------------------|---------|
| Host  | `--host` | `MCP_HOST` | `127.0.0.1` (loopback) |
| Port  | `--port` | `MCP_PORT` | `8000` |
| Path  | `--path` | `MCP_PATH` | `/mcp` |

Validation:

- The port must be an integer in the range `1`–`65535`. An invalid port causes the server to log an error and exit without binding.
- The host must be a valid IPv4 address, IPv6 address, or syntactically valid hostname. An invalid host causes the server to log an error and exit without binding.

### Securing non-loopback exposure

The server does **not** perform inbound authentication. Binding to a non-loopback host (for example `0.0.0.0`) makes the endpoint reachable on the network with no built-in access control, so it **must** be placed behind an external fronting authentication layer. Concrete options include:

- **SigV4 via [`mcp-proxy-for-aws`](https://github.com/aws/mcp-proxy-for-aws)** — front the server with a proxy that requires AWS Signature Version 4 signed requests, so only callers with valid AWS credentials reach the server.
- **Reverse proxy** — terminate authentication at a reverse proxy (for example nginx or Envoy) that enforces mutual TLS, an auth subrequest, or token validation before forwarding to the loopback-bound server.
- **API gateway** — place an API gateway (for example Amazon API Gateway) in front of the server to handle authentication and authorization, forwarding only authenticated requests.
- **Amazon Bedrock AgentCore Runtime** — host the server on [AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-mcp.html) with `server_protocol: MCP`. The runtime terminates inbound authentication at its boundary — either a **Custom JWT authorizer** (validates tokens against an OIDC discovery URL such as Amazon Cognito) or **AWS IAM (SigV4)** — before requests reach the server, and runs the server in an isolated microVM where the runtime is the only ingress. This pairs naturally with the server's `jwt` and `sigv4` inbound mechanisms: the runtime's Custom JWT authorizer cryptographically verifies the token signature (satisfying the `jwt` production requirement in [Multi-tenant mode](#multi-tenant-mode)), then forwards the authenticated request. In this deployment the server serves `streamable-http` bound to the container port AgentCore expects (all interfaces) rather than loopback, since AgentCore itself is the network and authentication boundary.

A typical secure deployment keeps the server bound to loopback inside its host or container network namespace and lets the fronting layer be the only network-reachable entry point. The AgentCore Runtime option is the exception: there the server binds to the runtime's container port and AgentCore is the sole ingress.

## Multi-tenant mode

By default the server runs in **single-tenant mode**: one process identity (the default AWS credential chain, or a named `aws_profile`) serves every request. **Multi-tenant mode** lets a single network endpoint serve many caller identities by deriving AWS credentials **per inbound request** instead of once per process. Each request runs with credentials scoped to the caller that made it.

> **Security:** Multi-tenant mode does not remove the need for a secured transport. The inbound identity mechanisms below either trust credential material forwarded by a fronting layer or decode (but do not cryptographically verify) bearer tokens. Multi-tenant mode **must** still be deployed behind an appropriately secured, trusted transport (TLS plus a fronting authentication layer). If no enabled mechanism can authenticate a request, the server rejects it with `401 Unauthorized` and makes no AWS call.

### Enabling multi-tenant mode

| Value | Flag | Environment variable | Default |
|-------|------|----------------------|---------|
| Multi-tenant | `--multi-tenant` | `MCP_MULTI_TENANT` | disabled |
| Inbound mechanisms | `--inbound-auth` | `MCP_INBOUND_AUTH` | none |

- Multi-tenant mode **requires a network transport** (`streamable-http` or `sse`); combining it with `stdio` causes the server to log an error and exit without starting.
- `--multi-tenant` accepts case-insensitive enable values (`true`, `1`, `yes`, `on`, `enabled`) and disable values (`false`, `0`, `no`, `off`, `disabled`). When both the flag and environment variable are supplied, the command-line flag wins.
- `--inbound-auth` takes a comma-separated subset of `sigv4`, `jwt`, `explicit` (for example `--inbound-auth sigv4,jwt`). At least one mechanism must be enabled; enabling multi-tenant mode with no mechanisms causes the server to exit at startup (it would otherwise reject every request).

```bash
# Multi-tenant streamable-http with SigV4 + JWT inbound mechanisms
export MCP_TRANSPORT=streamable-http
export MCP_MULTI_TENANT=true
export MCP_INBOUND_AUTH=sigv4,jwt
export MCP_JWT_ROLE_ARN=arn:aws:iam::123456789012:role/tenant-callers
uv run -m awslabs.aws_healthomics_mcp_server.server
```

### Inbound identity mechanisms and trust models

When more than one enabled mechanism can handle a request, exactly one is selected using the deterministic precedence order **`sigv4` > `jwt` > `explicit`**. Each mechanism assumes a trusted fronting layer / transport, as described below.

- **`sigv4`** — The caller signs the request with their own AWS Signature Version 4 credentials. SigV4 proves possession of the secret key without transmitting it, so the server cannot recover a usable secret from the signature alone. This mechanism therefore expects a trusted fronting layer (for example [`mcp-proxy-for-aws`](https://github.com/awslabs/mcp-proxy-for-aws)) that validates the signature and forwards the caller's short-lived credentials on trusted headers (`X-Aho-Forwarded-Secret-Access-Key`, and `X-Aho-Forwarded-Session-Token` or `X-Amz-Security-Token`). The access key id parsed from the `Authorization` header becomes the per-caller cache identity. If the forwarded credential material is absent, the mechanism **fails closed** and no session is built.
- **`jwt`** — A bearer/JWT token is exchanged server-side via AWS STS `AssumeRole` into a per-request IAM role, and the tool's AWS calls run under the returned temporary credentials. The exchange **always runs with the server's own credentials** (its execution role or default credential chain), and the inbound token is **never** transmitted to STS. The JWT **signature is not verified** by this server — it assumes a fronting layer (API gateway, load balancer, or hosting platform) has already authenticated the token; the server only decodes the claims to extract a caller identifier (the `sub` claim by default). That identifier is attached as an **ABAC session tag** (`caller=<sub>`) on the assumed-role session so the role's policies and CloudTrail can scope and attribute actions per caller. **Which** role is assumed for a request — and whether an `ExternalId` is supplied — is decided per request by the configured role resolver (see [Role resolution and customer-account access](#role-resolution-and-customer-account-access)). If role resolution or the STS call fails, the request is rejected with `401`, no credential context is populated, and no AWS call is made for the tool (**fail closed** — the server never falls back to process-level credentials).

  > **Production requirement:** Because this server does **not** verify the token signature, the `jwt` mechanism **must** be deployed behind a fronting layer that cryptographically verifies the JWT signature (issuer, audience, expiry, and signature) before the request reaches the server — for example an API Gateway JWT authorizer, an ALB OIDC listener, or the hosting platform's authentication layer. The server must never be directly reachable by clients when `jwt` is enabled. Without upstream verification, any party that can reach the endpoint can forge a token with an arbitrary `sub`, obtain credentials for the assumed role, and impersonate any caller via the `caller` ABAC tag.
- **`explicit`** — Short-lived AWS credentials are supplied directly in request headers (`X-Aws-Access-Key-Id`, `X-Aws-Secret-Access-Key`, and optionally `X-Aws-Session-Token`). These headers carry live credential material, so this mechanism **requires a trusted transport** and short-lived (STS session) credentials.

Credential material (secret access keys, session tokens, bearer tokens) is **never logged** and never appears in error responses or the `401` body.

### Role resolution and customer-account access

For the `jwt` mechanism, the role assumed for each request is chosen by a **role resolver**, selected by which configuration value is present. The target role ARN always comes from provider-controlled configuration — **never from a token claim** — so the identity-to-role mapping is the enforced cross-tenant boundary.

| Resolver | Selected by | `ExternalId` | Behavior |
|----------|-------------|--------------|----------|
| Static | `MCP_JWT_ROLE_ARN` | none | Every authenticated caller assumes the same provider-owned role. This is the original single-role behavior and remains fully backward compatible. |
| Registry | `MCP_JWT_ROLE_REGISTRY` | required | The authenticated identity (the `sub` claim) is looked up in a provider-controlled source that maps it to a per-customer `{role_arn, external_id}`. Enables per-tenant, cross-account access. |

**Exactly one** role-resolution source may be configured:

| Value | Flag | Environment variable | Notes |
|-------|------|----------------------|-------|
| Static role ARN | `--jwt-role-arn` | `MCP_JWT_ROLE_ARN` | Mutually exclusive with the registry. |
| Registry source | `--jwt-role-registry` | `MCP_JWT_ROLE_REGISTRY` | `file:///path/map.json` or `dynamodb://table-name`. |
| Session duration | `--jwt-session-duration` | `MCP_JWT_SESSION_DURATION` | `AssumeRole` `DurationSeconds`; integer `900`–`43200`, default `3600`. |

- Configuring **both** `MCP_JWT_ROLE_ARN` and `MCP_JWT_ROLE_REGISTRY` is a **startup error** — the server logs the conflict and exits without serving.
- Enabling the `jwt` mechanism with **neither** source configured is a **startup error** (fail closed — no role could be resolved).
- An out-of-range or non-integer `MCP_JWT_SESSION_DURATION` is a startup error.

#### Customer-account (cross-account) role assumption

The registry resolver implements the standard SaaS cross-account delegation pattern (`sts:AssumeRole`, **not** `AssumeRoleWithWebIdentity`): the server assumes a role that the **customer** created in **their own** AWS account, and the customer's tool calls run inside the customer account bounded by the permissions that role grants.

- **`ExternalId` is mandatory for cross-account access (confused-deputy protection).** Each registry record supplies a non-empty, per-customer `ExternalId` (at most 1224 characters). The provider assigns it once at onboarding and stores it in the record; the server passes it **unmodified** on `AssumeRole` and **never generates, derives, or rotates** it. A non-static resolution that produces no `ExternalId` **fails closed** (no `AssumeRole`, `401`).
- **Registry record shape** (keyed on the authenticated identity): `{ role_arn, external_id, account_id?, enabled? }`. A missing record, a record with `enabled: false`, a record missing `role_arn`/`external_id`, or a source that cannot be read/queried all **fail closed** with `401`. Onboarding/offboarding is done by editing the registry — no redeploy required. The DynamoDB source is queried with the server's own credentials (never the inbound token).
- **IAM trust setup.** The customer's role trust policy names the **server's execution-role principal** and requires the matching `ExternalId`:

  ```json
  {
    "Effect": "Allow",
    "Principal": { "AWS": "arn:aws:iam::<PROVIDER_ACCT>:role/HealthOmicsMcpExecRole" },
    "Action": ["sts:AssumeRole", "sts:TagSession"],
    "Condition": { "StringEquals": { "sts:ExternalId": "<unique-per-customer>" } }
  }
  ```

  The server's execution role must be permitted to assume those roles, scoped to a role-name pattern rather than `*`:

  ```json
  {
    "Effect": "Allow",
    "Action": ["sts:AssumeRole", "sts:TagSession"],
    "Resource": "arn:aws:iam::*:role/HealthOmicsMcpAccess"
  }
  ```

  Because customers trust this principal directly, **keep the execution-role ARN stable** — changing it requires every customer to update their trust policy. A customer revokes access at any time by editing or deleting their role.
- **Per-action denials are tool failures, not auth failures.** When a customer's role lacks permission for a specific action, the tool's AWS call returns a normal AWS `AccessDenied`, which is surfaced to the caller as a tool-call failure result. It is **not** retried under other credentials and **not** converted into a `CredentialDerivationError` or an inbound `401`.

```bash
# Multi-tenant streamable-http, registry-backed cross-account role assumption
export MCP_TRANSPORT=streamable-http
export MCP_MULTI_TENANT=true
export MCP_INBOUND_AUTH=jwt
export MCP_JWT_ROLE_REGISTRY=dynamodb://healthomics-customer-roles
export MCP_JWT_SESSION_DURATION=3600
uv run -m awslabs.aws_healthomics_mcp_server.server --transport streamable-http --host 127.0.0.1 --port 8000
```

#### Multi-hop identity propagation (customer → agent → server)

When the caller is an AI agent acting on a customer's behalf (customer → agent → this server), the customer's identity is propagated across the agent hop by **token pass-through**: the agent forwards the customer's original bearer token unchanged. The server therefore derives the authenticated identity from the **customer's** `sub`, not the agent's workload identity, and maps that to the customer's role exactly as in the single-hop case. This requires a **shared audience** — the customer token's `aud` must be one the server's fronting authorizer accepts — so the same token is valid at both hops. The cross-account assume is unchanged: the server uses its **own** execution-role credentials plus the request `ExternalId`, so the customer trust policy names the execution role (not the agent). A missing or unverified propagated identity, or an STS failure, fails closed with `401`. (OAuth 2.0 Token Exchange / on-behalf-of is **not** used; propagation is token pass-through only.)

### Per-request credential freshness and isolation

- Credentials are derived **fresh for every request** from that request's inbound identity; no process-level or prior-request session is ever reused, so no separate credential-refresh mechanism is needed. For the `jwt` mechanism a distinct `sts:AssumeRole` is performed per request and the resulting temporary credentials are **not cached** — they live only for that request and are discarded on completion.
- The `aws_profile` tool argument is **non-authoritative** in multi-tenant mode: identity comes solely from the request context, so a caller cannot select another tenant's identity by passing a profile. The `aws_region` argument is still honored (falling back to the configured default region).
- Each request's credential context is installed before any tool runs and discarded when the request completes, so it is never visible to another request. Concurrent requests are isolated via `contextvars`.
- Credential-derived caches (the AWS partition cache) are keyed by caller identity, so a value derived for one identity is never served to another. The partition cache is bounded to avoid unbounded memory growth across many caller identities.

## Usage with MCP Clients

### Kiro

See the [Kiro IDE documentation](https://kiro.dev/docs/mcp/configuration/) or the [Kiro CLI documentation](https://kiro.dev/docs/cli/mcp/configuration/) for details.

For global configuration, edit `~/.kiro/settings/mcp.json`. For project-specific configuration, edit `.kiro/settings/mcp.json` in your project directory.

Add to your Kiro MCP configuration (`~/.kiro/settings/mcp.json`):

```json
{
  "mcpServers": {
    "aws-healthomics": {
      "command": "uvx",
      "args": ["awslabs.aws-healthomics-mcp-server"],
      "timeout": 300000,
      "env": {
        "AWS_REGION": "us-east-1",
        "AWS_PROFILE": "your-profile",
        "HEALTHOMICS_DEFAULT_MAX_RESULTS": "10",
        "AGENT": "kiro",
        "GENOMICS_SEARCH_S3_BUCKETS": "s3://my-genomics-data/,s3://shared-references/",
        "GENOMICS_SEARCH_ENABLE_S3_TAG_SEARCH": "true",
        "GENOMICS_SEARCH_MAX_TAG_BATCH_SIZE": "100",
        "GENOMICS_SEARCH_RESULT_CACHE_TTL": "600",
        "GENOMICS_SEARCH_TAG_CACHE_TTL": "300"
      }
    }
  }
}
```

#### Testing Configuration Example

For integration testing against mock services:

```json
{
  "mcpServers": {
    "aws-healthomics-test": {
      "command": "uvx",
      "args": ["awslabs.aws-healthomics-mcp-server"],
      "timeout": 300000,
      "env": {
        "AWS_REGION": "us-east-1",
        "AWS_PROFILE": "test-profile",
        "HEALTHOMICS_SERVICE_NAME": "omics-mock",
        "HEALTHOMICS_ENDPOINT_URL": "http://localhost:8080",
        "GENOMICS_SEARCH_S3_BUCKETS": "s3://test-genomics-data/",
        "GENOMICS_SEARCH_ENABLE_S3_TAG_SEARCH": "false",
        "GENOMICS_SEARCH_RESULT_CACHE_TTL": "0",
        "FASTMCP_LOG_LEVEL": "DEBUG"
      }
    }
  }
}
```

### Other MCP Clients

Configure according to your client's documentation, using:
- Command: `uvx`
- Args: `["awslabs.aws-healthomics-mcp-server"]`
- Environment variables as needed

### Windows Installation

For Windows users, the MCP server configuration format is slightly different:

```json
{
  "mcpServers": {
    "awslabs.aws-healthomics-mcp-server": {
      "disabled": false,
      "timeout": 300000,
      "type": "stdio",
      "command": "uv",
      "args": [
        "tool",
        "run",
        "--from",
        "awslabs.aws-healthomics-mcp-server@latest",
        "awslabs.aws-healthomics-mcp-server.exe"
      ],
      "env": {
        "FASTMCP_LOG_LEVEL": "ERROR",
        "AWS_PROFILE": "your-aws-profile",
        "AWS_REGION": "us-east-1",
        "GENOMICS_SEARCH_S3_BUCKETS": "s3://my-genomics-data/,s3://shared-references/",
        "GENOMICS_SEARCH_ENABLE_S3_TAG_SEARCH": "true",
        "GENOMICS_SEARCH_MAX_TAG_BATCH_SIZE": "100",
        "GENOMICS_SEARCH_RESULT_CACHE_TTL": "600",
        "GENOMICS_SEARCH_TAG_CACHE_TTL": "300"
      }
    }
  }
}
```

#### Windows Testing Configuration

For testing scenarios on Windows:

```json
{
  "mcpServers": {
    "awslabs.aws-healthomics-mcp-server-test": {
      "disabled": false,
      "timeout": 300000,
      "type": "stdio",
      "command": "uv",
      "args": [
        "tool",
        "run",
        "--from",
        "awslabs.aws-healthomics-mcp-server@latest",
        "awslabs.aws-healthomics-mcp-server.exe"
      ],
      "env": {
        "FASTMCP_LOG_LEVEL": "DEBUG",
        "AWS_PROFILE": "test-profile",
        "AWS_REGION": "us-east-1",
        "HEALTHOMICS_SERVICE_NAME": "omics-mock",
        "HEALTHOMICS_ENDPOINT_URL": "http://localhost:8080",
        "GENOMICS_SEARCH_S3_BUCKETS": "s3://test-genomics-data/",
        "GENOMICS_SEARCH_ENABLE_S3_TAG_SEARCH": "false",
        "GENOMICS_SEARCH_RESULT_CACHE_TTL": "0"
      }
    }
  }
}
```

## Development

### Setup

```bash
git clone <repository-url>
cd aws-healthomics-mcp-server
uv sync
```

### Testing

```bash
# Run tests with coverage
uv run pytest --cov --cov-branch --cov-report=term-missing

# Run specific test file
uv run pytest tests/test_server.py -v
```

### Code Quality

```bash
# Format code
uv run ruff format

# Lint code
uv run ruff check

# Type checking
uv run pyright
```

### Changelog

Add entries for your change under `## Unreleased` in `CHANGELOG.md`; don't guess a version number. Releases are cut by the repository's release automation, so after a release ships, move the released entries under their version heading by running this from a branch that is up to date with `main`:

```bash
python scripts/changelog_release.py          # use --check to only report what would move
```

## Running in a container

The published image runs the server over **stdio** by default and binds nothing
on the network, matching the local single-tenant behavior:

```bash
docker run -e AWS_REGION=us-east-1 aws-healthomics-mcp-server
```

The image runs as the `app` user, whose home folder is `/app`, so the default
allowed folder for local paths is `/app/.aws-healthomics-mcp/workdir`. To let
the tools read or write files in a mounted volume, list its path in
`HEALTHOMICS_ALLOWED_LOCAL_DIRS`, for example
`docker run -v "$PWD/workflows:/workflows" -e HEALTHOMICS_ALLOWED_LOCAL_DIRS=/workflows ...`.
See [Local file paths](#local-file-paths).

### Running the container with a network transport

A network transport (`streamable-http` or `sse`) can be started using only the
documented environment variables — the image and its entry point do not need to
change. The relevant variables and their defaults are:

| Variable | Purpose | Default |
| --- | --- | --- |
| `MCP_TRANSPORT` | Transport mode: `stdio`, `streamable-http`, or `sse` | `stdio` |
| `MCP_HOST` | Network bind address | `127.0.0.1` (loopback) |
| `MCP_PORT` | Network bind port | `8000` |
| `MCP_PATH` | Request path served | `/mcp` |

To reach the server from outside the container you must do two things:

1. Bind a non-loopback host inside the container (for example `MCP_HOST=0.0.0.0`).
   The default `127.0.0.1` is only reachable from within the container.
2. Publish the configured port to the host with `-p`/`--publish`. Prefix the host
   side with `127.0.0.1` so the port is reachable only from the host itself; a bare
   `-p 8000:8000` publishes on every host interface.

```bash
docker run \
  -e MCP_TRANSPORT=streamable-http \
  -e MCP_HOST=0.0.0.0 \
  -e MCP_PORT=8000 \
  -p 127.0.0.1:8000:8000 \
  -e AWS_REGION=us-east-1 \
  aws-healthomics-mcp-server
```

For the SSE transport, set `MCP_TRANSPORT=sse` instead; `MCP_PATH` then controls
the SSE request path.

> **Security: non-loopback exposure requires a fronting auth layer.** Binding a
> non-loopback host (such as `0.0.0.0`) exposes AWS access on the network. The
> server performs **no inbound authentication of its own**, and it
> logs a warning at startup when it binds a non-loopback host. You must place the
> endpoint behind an external fronting authentication layer — for example SigV4
> via `mcp-proxy-for-aws`, a reverse proxy, or an API gateway. See the
> secure-by-default and fronting-authentication notes elsewhere in this README
> for details.

## Contributing

Contributions are welcome! Please see the [contributing guidelines](https://github.com/awslabs/mcp/blob/main/CONTRIBUTING.md) for more information.

## License

This project is licensed under the Apache-2.0 License. See the [LICENSE](https://github.com/awslabs/mcp/blob/main/LICENSE) file for details.

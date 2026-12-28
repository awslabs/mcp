# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""awslabs Data Processing MCP Server implementation.

This module implements the DataProcessing MCP Server, which provides tools for managing Amazon Glue, EMR-EC2, Athena, Data Catalog and Crawler
resources through the Model Context Protocol (MCP).

Environment Variables:
    AWS_REGION: AWS region to use for AWS API calls
    AWS_PROFILE: AWS profile to use for credentials
    FASTMCP_LOG_LEVEL: Log level (default: WARNING)
"""

import argparse
from awslabs.aws_dataprocessing_mcp_server.handlers.athena.athena_data_catalog_handler import (
    AthenaDataCatalogHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.athena.athena_query_handler import (
    AthenaQueryHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.athena.athena_workgroup_handler import (
    AthenaWorkGroupHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.commons.common_resource_handler import (
    CommonResourceHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.emr.emr_ec2_cluster_handler import (
    EMREc2ClusterHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.emr.emr_ec2_instance_handler import (
    EMREc2InstanceHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.emr.emr_ec2_steps_handler import (
    EMREc2StepsHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.emr.emr_serverless_application_handler import (
    EMRServerlessApplicationHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.emr.emr_serverless_job_run_handler import (
    EMRServerlessJobRunHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.glue.crawler_handler import (
    CrawlerHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.glue.data_catalog_handler import (
    GlueDataCatalogHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.glue.glue_commons_handler import (
    GlueCommonsHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.glue.glue_etl_handler import (
    GlueEtlJobsHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.glue.interactive_sessions_handler import (
    GlueInteractiveSessionsHandler,
)
from awslabs.aws_dataprocessing_mcp_server.handlers.glue.worklows_handler import (
    GlueWorkflowAndTriggerHandler,
)
from loguru import logger
from mcp.server.mcpserver import MCPServer


# Define server instructions and dependencies
SERVER_INSTRUCTIONS = """
Validate strict structured AWS Data Processing operations using registered MCP tool schemas only (Glue, EMR, Athena, IAM, S3); always check for existing resources before creating or updating to prevent conflicts.

## Access & Best-Practice Rules
- Runs read-only by default: require `--allow-write` for mutating operations and `--allow-sensitive-data-access` for logs, query results, or session details.
- Follow least-privilege IAM, descriptive naming, consistent Glue Data Catalog schemas, Athena dataset partitioning, right-sized compute instances, ETL error handling/retries, automated Glue Crawlers, and Glue Connections for external credentials.

## Available Tools & Supported Operations (See Registered Tool Schemas for Parameters)
- **Glue ETL Jobs:** `manage_aws_glue_jobs` (`create-job`, `delete-job`, `get-job`, `get-jobs`, `update-job`, `start-job-run`, `stop-job-run`, `get-job-run`, `get-job-runs`, `batch-stop-job-run`, `get-job-bookmark`, `reset-job-bookmark`).
- **Glue Data Catalog:** `manage_aws_glue_databases` (`create-database`, `list-databases`, `update-database`, `delete-database`), `manage_aws_glue_tables` (`create-table`, `list-tables`, `search-tables`, `get-table`, `update-table`, `delete-table`), `manage_aws_glue_partitions` (`create-partition`, `list-partitions`, `delete-partition`).
- **Glue Connections & Metadata:** `manage_aws_glue_connections` (`create-connection`, `update-connection`, `delete-connection`, `batch-delete-connection`, `test-connection`), `manage_aws_glue_connection_types` (`list-connection-types`, `describe-connection-type`), `manage_aws_glue_connection_metadata` (`list-entities`, `describe-entity`, `get-entity-records`).
- **Glue Interactive Sessions:** `manage_aws_glue_sessions` (`create-session`, `get-session`, `list-sessions`, `stop-session`, `delete-session`), `manage_aws_glue_statements` (`run-statement`, `get-statement`, `list-statements`, `cancel-statement`).
- **Glue Workflows, Triggers & Profiles:** `manage_aws_glue_workflows` (`create-workflow`, `get-workflow`, `list-workflows`, `start-workflow-run`, `delete-workflow`), `manage_aws_glue_triggers` (`create-trigger`, `get-trigger`, `get-triggers`, `start-trigger`, `stop-trigger`, `delete-trigger`), `manage_aws_glue_usage_profiles` (`create-profile`, `delete-profile`, `get-profile`, `update-profile`).
- **Glue Security, Encryption & Policies:** `manage_aws_glue_security` (`create-security-configuration`, `delete-security-configuration`, `get-security-configuration`), `manage_aws_glue_encryption` (`put-catalog-encryption-settings`, `get-catalog-encryption-settings`), `manage_aws_glue_resource_policies` (`put-resource-policy`, `delete-resource-policy`, `get-resource-policy`).
- **Glue Crawlers & Classifiers:** `manage_aws_glue_crawlers` (`create-crawler`, `start-crawler`, `get-crawler`), `manage_aws_glue_classifiers` (`create-classifier`, `get-classifier`, `update-classifier`, `delete-classifier`, `get-classifiers`), `manage_aws_glue_crawler_management` (`update-crawler-schedule`, `get-crawler-metrics`).
- **EMR on EC2:** `manage_aws_emr_clusters` (`create-cluster`, `describe-cluster`, `modify-cluster`, `modify-cluster-attributes`, `terminate-clusters`, `list-clusters`, security-configuration CRUD), `manage_aws_emr_ec2_steps` (`add-steps`, `cancel-steps`, `describe-step`, `list-steps`), `manage_aws_emr_ec2_instances` (`add-instance-fleet`, `add-instance-groups`, `list-instance-fleets`, `list-instances`, `list-supported-instance-types`, `modify-instance-fleet`, `modify-instance-groups`).
- **Athena:** `manage_aws_athena_queries` (`start-query-execution`, `get-query-results`, `get-query-execution`, `stop-query-execution`, `get-query-runtime-statistics`), `manage_aws_athena_named_queries` (`create-named-query`, `get-named-query`, `delete-named-query`, `list-named-queries`, `update-named-query`), `manage_aws_athena_workgroups` (`create-work-group`), `manage_aws_athena_data_catalogs` (`create-data-catalog`).
- **IAM & S3:** `create_data_processing_role`, `get_policies_for_role`, `add_inline_policy`, `get_roles_for_service`, `list_s3_buckets`, `upload_to_s3`, `analyze_s3_usage_for_data_processing`.
"""

SERVER_DEPENDENCIES = [
    'pydantic>=2.10.6',
    'loguru>=0.7.0',
    'boto3>=1.34.0',
    'requests>=2.31.0',
    'pyyaml>=6.0.0',
    'cachetools>=5.3.0',
]

# Global reference to the MCP server instance for testing purposes
mcp = None


def create_server():
    """Create and configure the MCP server instance."""
    return MCPServer(
        'awslabs.aws-dataprocessing-mcp-server',
        instructions=SERVER_INSTRUCTIONS,
        dependencies=SERVER_DEPENDENCIES,
    )


def main():
    """Run the MCP server with CLI argument support."""
    global mcp

    parser = argparse.ArgumentParser(
        description='An AWS Labs Model Context Protocol (MCP) server for Data Processing'
    )
    parser.add_argument(
        '--allow-write',
        action=argparse.BooleanOptionalAction,
        default=False,
        help='Enable write access mode (allow mutating operations)',
    )
    parser.add_argument(
        '--allow-sensitive-data-access',
        action=argparse.BooleanOptionalAction,
        default=False,
        help='Enable sensitive data access (required for reading sensitive data like logs, query results, and session details)',
    )

    args = parser.parse_args()

    allow_write = args.allow_write
    allow_sensitive_data_access = args.allow_sensitive_data_access

    # Log startup mode
    mode_info = []
    if not allow_write:
        mode_info.append('read-only mode')
    if not allow_sensitive_data_access:
        mode_info.append('restricted sensitive data access mode')

    mode_str = ' in ' + ', '.join(mode_info) if mode_info else ''
    logger.info(f'Starting Data Processing MCP Server{mode_str}')

    # Create the MCP server instance
    mcp = create_server()

    # Initialize handlers - all tools are always registered, access control is handled within tools
    GlueDataCatalogHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )
    GlueInteractiveSessionsHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )
    GlueWorkflowAndTriggerHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )
    GlueEtlJobsHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )
    GlueCommonsHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )
    AthenaQueryHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )
    AthenaDataCatalogHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )
    AthenaWorkGroupHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )
    CrawlerHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )

    EMREc2ClusterHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )

    EMREc2StepsHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )

    EMREc2InstanceHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )

    EMRServerlessApplicationHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )

    EMRServerlessJobRunHandler(
        mcp,
        allow_write=allow_write,
        allow_sensitive_data_access=allow_sensitive_data_access,
    )

    CommonResourceHandler(mcp, allow_write=allow_write)

    # Run server
    mcp.run()

    return mcp


if __name__ == '__main__':
    main()

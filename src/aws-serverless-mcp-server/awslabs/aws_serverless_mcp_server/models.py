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

"""Models for the AWS Serverless MCP Server."""

import re
from awslabs.aws_serverless_mcp_server.utils.const import PROJECT_NAME_PATTERN
from pydantic import BaseModel, Field, field_validator, model_validator
from typing import Any, Dict, Literal, Optional


# Input patterns for values that are interpolated into the generated
# CloudFormation/SAM template, the samconfig.toml file, or local file paths.
# They are allowlists: anything that could change the structure of the output
# (newlines, quotes, YAML indicators, path separators where not expected) is
# rejected at the input boundary.
REGION_PATTERN = r'^[a-z]{2}(-[a-z]+)+-[0-9]+$'
RUNTIME_PATTERN = r'^[a-z][a-z0-9.]*$'
FRAMEWORK_PATTERN = r'^[A-Za-z0-9._-]{1,64}$'
STAGE_PATTERN = r'^[A-Za-z0-9_-]{1,128}$'
DOCUMENT_PATTERN = r'^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$'
DOMAIN_PATTERN = r'^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$'
ACM_CERTIFICATE_ARN_PATTERN = (
    r'^arn:aws[a-z-]*:acm:[a-z]{2}(-[a-z]+)+-[0-9]+:[0-9]{12}:certificate/[A-Za-z0-9-]+$'
)
ENV_VAR_NAME_PATTERN = r'^[A-Za-z][A-Za-z0-9_]{0,255}$'


# Serverless WebApp models
class BackendConfiguration(BaseModel):
    """Backend configuration for web application deployment."""

    built_artifacts_path: str = Field(
        ...,
        min_length=1,
        description='Absolute path to pre-built backend artifacts',
    )
    framework: Optional[str] = Field(
        None, pattern=FRAMEWORK_PATTERN, description='Backend framework'
    )
    runtime: str = Field(
        ...,
        pattern=RUNTIME_PATTERN,
        description='Lambda runtime (e.g. nodejs22.x, python3.13)',
    )
    startup_script: Optional[str] = Field(
        None,
        min_length=1,
        description='Startup script that must be executable in Linux environment. Relative to the built_artifacts_path directory.',
    )
    entry_point: Optional[str] = Field(
        None,
        min_length=1,
        description='Application entry point file (e.g., app.js, app.py)',
    )
    generate_startup_script: Optional[bool] = Field(
        False,
        description='Whether to automatically generate a startup script. Must set this to true if startup_script is not provided.',
    )
    architecture: Optional[Literal['x86_64', 'arm64']] = Field(
        'x86_64', description='Lambda architecture'
    )
    memory_size: Optional[int] = Field(512, description='Lambda memory size')
    timeout: Optional[int] = Field(30, description='Lambda timeout')
    stage: Optional[str] = Field('prod', pattern=STAGE_PATTERN, description='API Gateway stage')
    cors: Optional[bool] = Field(True, description='Enable CORS')
    port: int = Field(..., description='Port on which the web application runs')
    environment: Optional[Dict[str, str]] = Field(None, description='Environment variables')
    database_configuration: Optional[Dict[str, Any]] = Field(
        None, description='Database configuration for creating DynamoDB tables'
    )

    @field_validator('built_artifacts_path', 'startup_script', 'entry_point')
    @classmethod
    def _check_printable_path(cls, value: Optional[str]):
        # Paths are rendered into the template as quoted strings, so any printable
        # characters are allowed. Line breaks and other control characters are not.
        if value is not None and not value.isprintable():
            raise ValueError('Path must not contain line breaks or other control characters')
        return value

    @field_validator('environment')
    @classmethod
    def _check_environment_names(cls, value: Optional[Dict[str, str]]):
        # Values are serialized as quoted strings by the template; names are
        # interpolated as YAML keys, so they must be plain identifiers.
        if value:
            invalid = [key for key in value if not re.fullmatch(ENV_VAR_NAME_PATTERN, key)]
            if invalid:
                raise ValueError(f'Invalid environment variable name(s): {invalid}')
        return value

    @model_validator(mode='after')
    def _check_reserved_environment_names(self) -> 'BackendConfiguration':
        # The templates set these variables themselves, so a user-provided value
        # would produce a duplicate key in the generated template.
        reserved = {'PORT', 'AWS_LAMBDA_EXEC_WRAPPER'}
        if self.database_configuration is not None:
            reserved.add('TABLE_NAME')
        conflicts = sorted(reserved & set(self.environment or {}))
        if conflicts:
            raise ValueError(
                f'Environment variable name(s) {conflicts} are set by the deployment '
                'template and cannot be overridden'
            )
        return self


class FrontendConfiguration(BaseModel):
    """Frontend configuration for web application deployment."""

    built_assets_path: str = Field(..., description='Absolute path to pre-built frontend assets')
    framework: Optional[str] = Field(
        None, pattern=FRAMEWORK_PATTERN, description='Frontend framework'
    )
    index_document: Optional[str] = Field(
        'index.html', pattern=DOCUMENT_PATTERN, description='Index document'
    )
    error_document: Optional[str] = Field(
        None, pattern=DOCUMENT_PATTERN, description='Error document'
    )
    custom_domain: Optional[str] = Field(
        None, pattern=DOMAIN_PATTERN, max_length=253, description='Custom domain'
    )
    certificate_arn: Optional[str] = Field(
        None, pattern=ACM_CERTIFICATE_ARN_PATTERN, description='ACM certificate ARN'
    )


class DeployWebAppRequest(BaseModel):
    """Request model for deploying a web application."""

    deployment_type: Literal['backend', 'frontend', 'fullstack'] = Field(
        ..., description='Type of deployment'
    )
    project_name: str = Field(
        ...,
        pattern=PROJECT_NAME_PATTERN.pattern,
        description=(
            'Project name. May contain only letters, digits, hyphens, and underscores, '
            'up to 128 characters.'
        ),
    )
    project_root: str = Field(..., description='Absolute path to the project root directory')
    region: Optional[str] = Field(
        None, pattern=REGION_PATTERN, description='AWS Region to deploy to (e.g., us-east-1)'
    )
    backend_configuration: Optional[BackendConfiguration] = Field(
        None, description='Backend configuration'
    )
    frontend_configuration: Optional[FrontendConfiguration] = Field(
        None, description='Frontend configuration'
    )

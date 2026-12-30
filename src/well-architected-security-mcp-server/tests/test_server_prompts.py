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

"""Tests for the prompt functions in server.py module."""

import ast
from unittest.mock import AsyncMock

import pytest

from awslabs.well_architected_security_mcp_server.server import (
    check_network_security_prompt,
    check_storage_security_prompt,
    security_assessment_precheck,
)


@pytest.mark.asyncio
async def test_security_assessment_precheck(mock_ctx):
    """Test the security_assessment_precheck prompt function."""
    # Call the function
    result = await security_assessment_precheck(mock_ctx)

    # Verify the result is a non-empty string
    assert isinstance(result, str)
    assert len(result) > 0

    # Check for expected content in the prompt
    assert "AWS Security Assessment Workflow Guide" in result
    assert "CheckSecurityServices" in result
    assert "GetSecurityFindings" in result
    assert "Step 1: Check Security Services Status" in result
    assert "Step 2: Analyze the Results" in result
    assert "Step 3: Retrieve Findings from Enabled Services" in result
    assert "Step 4: Summarize Security Posture" in result
    assert "findings.get('truncated')" in result
    assert "'error' in findings" in result
    assert "Best Practices" in result

    # Check for code examples
    assert "```python" in result
    assert "await use_mcp_tool" in result
    assert 'server_name="well-architected-security-mcp-server"' in result
    assert 'tool_name="CheckSecurityServices"' in result
    assert 'tool_name="GetSecurityFindings"' in result


async def test_security_findings_prompt_distinguishes_status_errors(mock_ctx, capsys):
    """A failed status check is not an absent service."""
    prompt = await security_assessment_precheck(mock_ctx)
    source = prompt.split("## Step 2:", 1)[1].split("```python", 1)[1].split("```", 1)[0]
    variables = {
        "result": {
            "service_statuses": {
                "securityhub": {"enabled": True},
                "guardduty": {"enabled": False},
                "accessanalyzer": {
                    "enabled": False,
                    "error": "",
                    "message": "Analyzer discovery failed",
                },
            }
        }
    }
    exec(compile(source, "<status-prompt>", "exec"), variables)
    assert variables["enabled_services"] == ["securityhub"]
    assert capsys.readouterr().out.splitlines() == [
        "✅ securityhub is enabled",
        "❌ guardduty is not enabled",
        "Could not check accessanalyzer status: Analyzer discovery failed",
    ]


@pytest.mark.parametrize(
    "response,expected",
    [
        (
            {"findings": [], "error": "", "message": "Error getting Security Hub findings"},
            ["Could not retrieve securityhub findings: Error getting Security Hub findings"],
        ),
        (
            {"findings": [], "error": "Access denied"},
            ["Could not retrieve securityhub findings: Access denied"],
        ),
        (
            {"enabled": False, "findings": [], "message": "Service is not enabled"},
            ["Service is not enabled"],
        ),
        (
            {"findings": [], "message": "No matching external IAM Access Analyzer found"},
            ["No matching external IAM Access Analyzer found"],
        ),
        (
            {
                "findings": [{"id": "one"}],
                "message": "Retrieved 1 Security Hub findings",
                "truncated": True,
            },
            [
                "Retrieved 1 Security Hub findings",
                "Partial result: increase max_findings to retrieve more.",
            ],
        ),
        ({"findings": []}, ["Returned 0 securityhub findings"]),
    ],
    ids=["empty-error", "error", "disabled", "unsupported", "partial", "legacy"],
)
async def test_security_findings_prompt_reports_retrieval_status(
    mock_ctx, capsys, response, expected
):
    """Exercise the actual guidance snippet with mocked tool results."""
    prompt = await security_assessment_precheck(mock_ctx)
    source = prompt.split("## Step 3:", 1)[1].split("```python", 1)[1].split("```", 1)[0]
    code = compile(source, "<findings-prompt>", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    await eval(
        code,
        {"enabled_services": ["securityhub"], "use_mcp_tool": AsyncMock(return_value=response)},
    )
    assert capsys.readouterr().out.splitlines() == expected


@pytest.mark.asyncio
async def test_check_storage_security_prompt(mock_ctx):
    """Test the check_storage_security_prompt function."""
    # Call the function
    result = await check_storage_security_prompt(mock_ctx)

    # Verify the result is a non-empty string
    assert isinstance(result, str)
    assert len(result) > 0

    # Check for expected content in the prompt
    assert "AWS Storage Security Assessment Guide" in result
    assert "Step 1: Identify Available Storage Services" in result
    assert "Step 2: Filter for Storage Services" in result
    assert "Step 3: Check Storage Encryption" in result
    assert "Step 4: Analyze the Results" in result
    assert "Step 5: Review Non-Compliant Resources" in result
    assert "Step 6: Implement Recommendations" in result
    assert "Best Practices for Storage Security" in result
    assert "CheckStorageEncryption" in result

    # Check for code examples and specific storage services
    assert "```python" in result
    assert "await use_mcp_tool" in result
    assert 'tool_name="CheckStorageEncryption"' in result
    assert 'tool_name="ListServicesInRegion"' in result
    assert "storage_services = ['s3', 'ebs', 'rds', 'dynamodb', 'efs', 'elasticache']" in result
    assert "include_unencrypted_only" in result


@pytest.mark.asyncio
async def test_check_network_security_prompt(mock_ctx):
    """Test the check_network_security_prompt function."""
    # Call the function
    result = await check_network_security_prompt(mock_ctx)

    # Verify the result is a non-empty string
    assert isinstance(result, str)
    assert len(result) > 0

    # Check for expected content in the prompt
    assert "AWS Network Security Assessment Guide" in result
    assert "Step 1: Identify Available Network Services" in result
    assert "Step 2: Filter for Network Services" in result
    assert "Step 3: Check Network Security" in result
    assert "Step 4: Analyze the Results" in result
    assert "Step 5: Review Non-Compliant Resources" in result
    assert "Step 6: Implement Recommendations" in result
    assert "Best Practices for Network Security" in result
    assert "CheckNetworkSecurity" in result

    # Check for code examples and specific network services
    assert "```python" in result
    assert "await use_mcp_tool" in result
    assert 'tool_name="CheckNetworkSecurity"' in result
    assert 'tool_name="ListServicesInRegion"' in result
    assert "network_services = ['elb', 'vpc', 'apigateway', 'cloudfront']" in result
    assert "include_non_compliant_only" in result

    # Check for best practices
    assert "Use HTTPS/TLS" in result
    assert "Configure security policies" in result
    assert "Implement strict security headers" in result
    assert "Use AWS Certificate Manager" in result

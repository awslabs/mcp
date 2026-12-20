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

"""Regression tests for pagination of security findings."""

from unittest import mock

import pytest

from awslabs.well_architected_security_mcp_server.util.security_services import (
    get_access_analyzer_findings,
    get_analyzer_findings_count,
    get_guardduty_findings,
    get_inspector_findings,
    get_macie_findings,
    get_securityhub_findings,
)


def _guardduty_finding(finding_id):
    return {
        "Id": finding_id,
        "Type": "UnauthorizedAccess:IAMUser/InstanceCredentialExfiltration",
        "Severity": 8.0,
        "Resource": {"ResourceType": "AccessKey"},
    }


def _securityhub_finding(finding_id):
    return {
        "Id": finding_id,
        "Severity": {"Label": "HIGH"},
        "ProductName": "Security Hub",
        "Resources": [{"Type": "AwsAccount"}],
    }


def _inspector_finding(finding_id):
    return {
        "findingArn": finding_id,
        "severity": "HIGH",
        "type": "PACKAGE_VULNERABILITY",
        "resourceType": "AWS_EC2_INSTANCE",
    }


def _access_analyzer_finding(finding_id):
    return {
        "id": finding_id,
        "resourceType": "AWS::S3::Bucket",
        "action": ["s3:GetObject"],
    }


def _macie_finding(finding_id):
    return {
        "id": finding_id,
        "type": "SensitiveData:S3Object/Personal",
        "severity": {"score": 8},
        "resourcesAffected": {"s3Bucket": {"name": "example-bucket"}},
    }


@pytest.mark.asyncio
async def test_guardduty_findings_clamps_page_size_and_follows_token(
    mock_ctx, mock_boto3_session
):
    """GuardDuty uses a valid page size and follows continuation tokens."""
    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client
    page1_ids = [f"gd-{i}" for i in range(50)]
    page2_ids = [f"gd-{i}" for i in range(50, 60)]

    def list_findings(**kwargs):
        if kwargs.get("NextToken") is None:
            return {"FindingIds": page1_ids, "NextToken": "gd-page-2"}
        assert kwargs.get("NextToken") == "gd-page-2"
        return {"FindingIds": page2_ids}

    client.list_findings.side_effect = list_findings
    client.get_findings.side_effect = lambda **kwargs: {
        "Findings": [_guardduty_finding(finding_id) for finding_id in kwargs["FindingIds"]]
    }

    with mock.patch(
        "awslabs.well_architected_security_mcp_server.util.security_services.check_guard_duty"
    ) as mock_check:
        mock_check.return_value = {
            "enabled": True,
            "detector_details": {"id": "detector-1"},
        }
        result = await get_guardduty_findings("us-east-1", mock_boto3_session, mock_ctx)

    calls = client.list_findings.call_args_list
    assert calls[0].kwargs["MaxResults"] == 50
    assert len(calls) == 2
    assert calls[1].kwargs["MaxResults"] == 50
    assert calls[1].kwargs["NextToken"] == "gd-page-2"
    assert result["summary"]["total_count"] == 60
    assert result.get("truncated") is False
    assert result.get("next_token") is None
    assert [
        len(call.kwargs["FindingIds"]) for call in client.get_findings.call_args_list
    ] == [50, 10]


@pytest.mark.asyncio
async def test_guardduty_findings_reports_truncation_and_token(mock_ctx, mock_boto3_session):
    """GuardDuty reports when max_findings stops before the last page."""
    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client
    finding_ids = [f"gd-{i}" for i in range(50)]
    client.list_findings.return_value = {
        "FindingIds": finding_ids,
        "NextToken": "gd-next-page",
    }
    client.get_findings.side_effect = lambda **kwargs: {
        "Findings": [_guardduty_finding(finding_id) for finding_id in kwargs["FindingIds"]]
    }

    with mock.patch(
        "awslabs.well_architected_security_mcp_server.util.security_services.check_guard_duty"
    ) as mock_check:
        mock_check.return_value = {
            "enabled": True,
            "detector_details": {"id": "detector-1"},
        }
        result = await get_guardduty_findings(
            "us-east-1", mock_boto3_session, mock_ctx, max_findings=50
        )

    assert client.list_findings.call_count == 1
    assert result["summary"]["total_count"] == 50
    assert result.get("truncated") is True
    assert result.get("next_token") == "gd-next-page"
    assert "truncated" in result["message"].lower()


@pytest.mark.asyncio
async def test_get_security_findings_entrypoint_reports_guardduty_truncation(
    mock_ctx, mock_boto3_session
):
    """The GetSecurityFindings entrypoint surfaces truncation and the next token."""
    from awslabs.well_architected_security_mcp_server.server import get_security_findings

    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client
    finding_ids = [f"gd-{i}" for i in range(50)]
    client.list_findings.return_value = {
        "FindingIds": finding_ids,
        "NextToken": "gd-entrypoint-next",
    }
    client.get_findings.side_effect = lambda **kwargs: {
        "Findings": [_guardduty_finding(finding_id) for finding_id in kwargs["FindingIds"]]
    }

    with mock.patch(
        "awslabs.well_architected_security_mcp_server.server.boto3.Session",
        return_value=mock_boto3_session,
    ), mock.patch(
        "awslabs.well_architected_security_mcp_server.util.security_services.check_guard_duty"
    ) as mock_check:
        mock_check.return_value = {
            "enabled": True,
            "detector_details": {"id": "detector-1"},
        }
        result = await get_security_findings(
            mock_ctx,
            region="us-east-1",
            service="guardduty",
            max_findings=50,
            severity_filter=None,
            aws_profile=None,
            check_enabled=False,
        )

    assert result["service"] == "guardduty"
    assert client.list_findings.call_args.kwargs["MaxResults"] == 50
    assert result["summary"]["total_count"] == 50
    assert result.get("truncated") is True
    assert result.get("next_token") == "gd-entrypoint-next"
    assert "truncated" in result["message"].lower()


@pytest.mark.asyncio
async def test_securityhub_findings_follow_token_and_exhaust_results(
    mock_ctx, mock_boto3_session
):
    """Security Hub follows continuation tokens until no token remains."""
    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client

    def get_findings(**kwargs):
        if kwargs.get("NextToken") is None:
            return {
                "Findings": [
                    _securityhub_finding("sh-1"),
                    _securityhub_finding("sh-2"),
                ],
                "NextToken": "sh-page-2",
            }
        assert kwargs.get("NextToken") == "sh-page-2"
        return {"Findings": [_securityhub_finding("sh-3")]}

    client.get_findings.side_effect = get_findings

    with mock.patch(
        "awslabs.well_architected_security_mcp_server.util.security_services.check_security_hub"
    ) as mock_check:
        mock_check.return_value = {"enabled": True}
        result = await get_securityhub_findings(
            "us-east-1", mock_boto3_session, mock_ctx, max_findings=10
        )

    calls = client.get_findings.call_args_list
    assert len(calls) == 2
    assert calls[0].kwargs["MaxResults"] == 10
    assert calls[1].kwargs["MaxResults"] == 8
    assert calls[1].kwargs["NextToken"] == "sh-page-2"
    assert result["summary"]["total_count"] == 3
    assert result.get("truncated") is False
    assert result.get("next_token") is None


@pytest.mark.asyncio
async def test_securityhub_findings_reports_truncation_and_token(
    mock_ctx, mock_boto3_session
):
    """Security Hub reports a capped walk and carries the continuation token."""
    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client
    client.get_findings.return_value = {
        "Findings": [_securityhub_finding("sh-1"), _securityhub_finding("sh-2")],
        "NextToken": "sh-next-page",
    }

    with mock.patch(
        "awslabs.well_architected_security_mcp_server.util.security_services.check_security_hub"
    ) as mock_check:
        mock_check.return_value = {"enabled": True}
        result = await get_securityhub_findings(
            "us-east-1", mock_boto3_session, mock_ctx, max_findings=2
        )

    assert client.get_findings.call_count == 1
    assert result["summary"]["total_count"] == 2
    assert result.get("truncated") is True
    assert result.get("next_token") == "sh-next-page"
    assert "truncated" in result["message"].lower()


@pytest.mark.asyncio
async def test_inspector_findings_follow_token_and_exhaust_results(
    mock_ctx, mock_boto3_session
):
    """Inspector follows continuation tokens until no token remains."""
    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client

    def list_findings(**kwargs):
        if kwargs.get("nextToken") is None:
            return {
                "findings": [
                    _inspector_finding("insp-1"),
                    _inspector_finding("insp-2"),
                ],
                "nextToken": "insp-page-2",
            }
        assert kwargs.get("nextToken") == "insp-page-2"
        return {"findings": [_inspector_finding("insp-3")]}

    client.list_findings.side_effect = list_findings

    with mock.patch(
        "awslabs.well_architected_security_mcp_server.util.security_services.check_inspector"
    ) as mock_check:
        mock_check.return_value = {"enabled": True}
        result = await get_inspector_findings(
            "us-east-1", mock_boto3_session, mock_ctx, max_findings=10
        )

    calls = client.list_findings.call_args_list
    assert len(calls) == 2
    assert calls[0].kwargs["maxResults"] == 10
    assert calls[1].kwargs["maxResults"] == 8
    assert calls[1].kwargs["nextToken"] == "insp-page-2"
    assert result["summary"]["total_count"] == 3
    assert result.get("truncated") is False
    assert result.get("next_token") is None


@pytest.mark.asyncio
async def test_inspector_findings_reports_truncation_and_token(
    mock_ctx, mock_boto3_session
):
    """Inspector reports a capped walk and carries the continuation token."""
    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client
    client.list_findings.return_value = {
        "findings": [_inspector_finding("insp-1"), _inspector_finding("insp-2")],
        "nextToken": "insp-next-page",
    }

    with mock.patch(
        "awslabs.well_architected_security_mcp_server.util.security_services.check_inspector"
    ) as mock_check:
        mock_check.return_value = {"enabled": True}
        result = await get_inspector_findings(
            "us-east-1", mock_boto3_session, mock_ctx, max_findings=2
        )

    assert client.list_findings.call_count == 1
    assert result["summary"]["total_count"] == 2
    assert result.get("truncated") is True
    assert result.get("next_token") == "insp-next-page"
    assert "truncated" in result["message"].lower()


@pytest.mark.asyncio
async def test_access_analyzer_findings_count_follows_token(
    mock_ctx, mock_boto3_session
):
    """Access Analyzer findings count includes all pages, not just the first."""
    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client
    client.list_findings.side_effect = [
        {"findings": ["aa-1", "aa-2"], "nextToken": "aa-page-2"},
        {"findings": ["aa-3"]},
    ]

    count = await get_analyzer_findings_count(
        "arn:aws:access-analyzer:us-east-1:123456789012:analyzer/account-analyzer",
        client,
        mock_ctx,
    )

    assert count == "3"
    calls = client.list_findings.call_args_list
    assert len(calls) == 2
    assert calls[1].kwargs["nextToken"] == "aa-page-2"


@pytest.mark.asyncio
async def test_access_analyzer_findings_follow_token_and_exhaust_results(
    mock_ctx, mock_boto3_session
):
    """Access Analyzer findings follow continuation tokens until exhausted."""
    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client
    client.list_findings.side_effect = [
        {"findings": ["aa-1", "aa-2"], "nextToken": "aa-page-2"},
        {"findings": ["aa-3"]},
    ]
    client.get_finding.side_effect = lambda **kwargs: _access_analyzer_finding(kwargs["id"])

    with mock.patch(
        "awslabs.well_architected_security_mcp_server.util.security_services.check_access_analyzer"
    ) as mock_check:
        mock_check.return_value = {
            "enabled": True,
            "analyzers": [{"arn": "arn:aws:access-analyzer:us-east-1:123456789012:analyzer/a"}],
        }
        result = await get_access_analyzer_findings("us-east-1", mock_boto3_session, mock_ctx)

    assert len(result["findings"]) == 3
    assert result["summary"]["total_count"] == 3
    assert result.get("truncated") is False
    assert result.get("next_token") is None
    calls = client.list_findings.call_args_list
    assert len(calls) == 2
    assert calls[1].kwargs["nextToken"] == "aa-page-2"


@pytest.mark.asyncio
async def test_access_analyzer_findings_reports_truncation_at_limit(
    mock_ctx, mock_boto3_session
):
    """Access Analyzer reports truncation when its default limit stops the walk."""
    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client
    finding_ids = [f"aa-{i}" for i in range(100)]
    client.list_findings.return_value = {
        "findings": finding_ids,
        "nextToken": "aa-next-page",
    }
    client.get_finding.side_effect = lambda **kwargs: _access_analyzer_finding(kwargs["id"])

    with mock.patch(
        "awslabs.well_architected_security_mcp_server.util.security_services.check_access_analyzer"
    ) as mock_check:
        mock_check.return_value = {
            "enabled": True,
            "analyzers": [{"arn": "arn:aws:access-analyzer:us-east-1:123456789012:analyzer/a"}],
        }
        result = await get_access_analyzer_findings("us-east-1", mock_boto3_session, mock_ctx)

    assert len(result["findings"]) == 100
    assert result.get("truncated") is True
    assert result.get("next_token") == "aa-next-page"
    assert "truncated" in result["message"].lower()


@pytest.mark.asyncio
async def test_macie_findings_follow_token_and_exhaust_results(
    mock_ctx, mock_boto3_session
):
    """Macie follows continuation tokens until no token remains."""
    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client

    def list_findings(**kwargs):
        if kwargs.get("nextToken") is None:
            return {
                "findingIds": ["macie-1", "macie-2"],
                "nextToken": "macie-page-2",
            }
        assert kwargs.get("nextToken") == "macie-page-2"
        return {"findingIds": ["macie-3"]}

    client.list_findings.side_effect = list_findings
    client.get_findings.side_effect = lambda **kwargs: {
        "findings": [_macie_finding(finding_id) for finding_id in kwargs["findingIds"]]
    }

    with mock.patch(
        "awslabs.well_architected_security_mcp_server.util.security_services.check_macie"
    ) as mock_check:
        mock_check.return_value = {"enabled": True}
        result = await get_macie_findings(
            "us-east-1", mock_boto3_session, mock_ctx, max_findings=10
        )

    calls = client.list_findings.call_args_list
    assert len(calls) == 2
    assert calls[0].kwargs["maxResults"] == 10
    assert calls[1].kwargs["maxResults"] == 8
    assert calls[1].kwargs["nextToken"] == "macie-page-2"
    assert result["summary"]["total_count"] == 3
    assert result.get("truncated") is False
    assert result.get("next_token") is None


@pytest.mark.asyncio
async def test_macie_findings_reports_truncation_and_token(mock_ctx, mock_boto3_session):
    """Macie reports a capped walk and carries the continuation token."""
    client = mock.MagicMock()
    mock_boto3_session.client.return_value = client
    client.list_findings.return_value = {
        "findingIds": ["macie-1", "macie-2"],
        "nextToken": "macie-next-page",
    }
    client.get_findings.side_effect = lambda **kwargs: {
        "findings": [_macie_finding(finding_id) for finding_id in kwargs["findingIds"]]
    }

    with mock.patch(
        "awslabs.well_architected_security_mcp_server.util.security_services.check_macie"
    ) as mock_check:
        mock_check.return_value = {"enabled": True}
        result = await get_macie_findings(
            "us-east-1", mock_boto3_session, mock_ctx, max_findings=2
        )

    assert client.list_findings.call_count == 1
    assert result["summary"]["total_count"] == 2
    assert result.get("truncated") is True
    assert result.get("next_token") == "macie-next-page"
    assert "truncated" in result["message"].lower()

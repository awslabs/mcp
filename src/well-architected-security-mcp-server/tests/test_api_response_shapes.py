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

"""Tests that use botocore Stubber so requests and responses follow the real API models."""

from unittest import mock

import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.stub import Stubber
from botocore.validate import validate_parameters

from awslabs.well_architected_security_mcp_server.server import get_security_findings
from awslabs.well_architected_security_mcp_server.util.network_security import (
    find_network_resources,
)
from awslabs.well_architected_security_mcp_server.util.security_services import (
    get_access_analyzer_findings,
    get_inspector_findings,
)
from awslabs.well_architected_security_mcp_server.util.storage_security import (
    find_storage_resources,
)

REGION = "us-east-1"
ANALYZER_ARN = "arn:aws:access-analyzer:us-east-1:123456789012:analyzer/account-analyzer"
VIEW_ARN = "arn:aws:resource-explorer-2:us-east-1:123456789012:view/default/1"
TIMESTAMP = "2026-01-01T00:00:00Z"


def _client(service):
    return boto3.client(
        service,
        region_name=REGION,
        # Stubber answers every call, so requests are not signed or sent
        config=Config(signature_version=UNSIGNED),
    )


def _session(client):
    session = mock.MagicMock()
    session.client.return_value = client
    return session


def _finding_summary(finding_id):
    return {
        "id": finding_id,
        "resourceType": "AWS::S3::Bucket",
        "condition": {},
        "createdAt": TIMESTAMP,
        "analyzedAt": TIMESTAMP,
        "updatedAt": TIMESTAMP,
        "status": "ACTIVE",
        "resourceOwnerAccount": "123456789012",
    }


@pytest.mark.asyncio
async def test_access_analyzer_findings_are_returned(mock_ctx):
    """list_findings returns FindingSummary objects and get_finding wraps the finding."""
    client = _client("accessanalyzer")
    analyzer = {
        "arn": ANALYZER_ARN,
        "name": "account-analyzer",
        "type": "ACCOUNT",
        "createdAt": TIMESTAMP,
        "status": "ACTIVE",
    }
    with Stubber(client) as stubber:
        # check_access_analyzer: list analyzers, then count findings
        stubber.add_response("list_analyzers", {"analyzers": [analyzer]})
        stubber.add_response("list_findings", {"findings": [_finding_summary("f-1")]})
        # get_access_analyzer_findings
        stubber.add_response(
            "list_findings",
            {"findings": [_finding_summary("f-1")]},
            {"analyzerArn": ANALYZER_ARN, "maxResults": 100},
        )
        stubber.add_response(
            "get_finding",
            {"finding": {**_finding_summary("f-1"), "action": ["s3:GetObject"]}},
            {"analyzerArn": ANALYZER_ARN, "id": "f-1"},
        )

        result = await get_access_analyzer_findings(REGION, _session(client), mock_ctx)

        stubber.assert_no_pending_responses()

    assert "error" not in result
    assert len(result["findings"]) == 1
    assert result["findings"][0]["id"] == "f-1"
    assert result["summary"]["resource_type_counts"] == {"AWS::S3::Bucket": 1}
    assert result["summary"]["action_counts"] == {"s3:GetObject": 1}


@pytest.mark.asyncio
async def test_inspector_default_filter_is_accepted_by_api(mock_ctx):
    """The default filter uses Inspector2's `severity` key, which the API accepts."""
    client = _client("inspector2")
    with Stubber(client) as stubber:
        stubber.add_response("list_findings", {"findings": []})
        with mock.patch(
            "awslabs.well_architected_security_mcp_server.util.security_services.check_inspector",
            new=mock.AsyncMock(return_value={"enabled": True}),
        ):
            result = await get_inspector_findings(REGION, _session(client), mock_ctx)
        stubber.assert_no_pending_responses()

    assert "error" not in result
    assert result["findings"] == []


@pytest.mark.asyncio
async def test_get_security_findings_inspector_severity_filter_is_valid(mock_ctx):
    """The severity filter built by GetSecurityFindings matches Inspector2's filterCriteria."""
    with (
        mock.patch("awslabs.well_architected_security_mcp_server.server.boto3.Session"),
        mock.patch(
            "awslabs.well_architected_security_mcp_server.server.get_inspector_findings",
            new=mock.AsyncMock(return_value={"enabled": True, "findings": []}),
        ) as mock_get_findings,
    ):
        await get_security_findings(
            mock_ctx,
            region=REGION,
            service="inspector",
            max_findings=10,
            severity_filter="HIGH",
            aws_profile=None,
            check_enabled=False,
        )

    filter_criteria = mock_get_findings.call_args.args[4]
    input_shape = (
        _client("inspector2").meta.service_model.operation_model("ListFindings").input_shape
    )
    # Raises ParamValidationError for keys Inspector2 does not accept
    validate_parameters({"filterCriteria": filter_criteria}, input_shape)
    assert filter_criteria == {"severity": [{"comparison": "EQUALS", "value": "HIGH"}]}


def _stub_resource_explorer(stubber, filter_string, resources):
    stubber.add_response("list_views", {"Views": [VIEW_ARN]})
    stubber.add_response(
        "get_view",
        {"View": {"ViewArn": VIEW_ARN, "Filters": {"FilterString": filter_string}}},
        {"ViewArn": VIEW_ARN},
    )
    stubber.add_response("list_resources", {"Resources": resources})


@pytest.mark.asyncio
async def test_find_storage_resources_with_view_arn_strings(mock_ctx):
    """list_views returns view ARNs as strings, not view objects."""
    client = _client("resource-explorer-2")
    with Stubber(client) as stubber:
        _stub_resource_explorer(stubber, "", [{"Arn": "arn:aws:s3:::example-bucket"}])
        result = await find_storage_resources(REGION, _session(client), ["s3"], mock_ctx)
        stubber.assert_no_pending_responses()

    assert result["total_resources"] == 1
    assert list(result["resources_by_service"]) == ["s3"]


@pytest.mark.asyncio
async def test_find_network_resources_with_view_arn_strings(mock_ctx):
    """list_views returns view ARNs as strings, not view objects."""
    client = _client("resource-explorer-2")
    lb_arn = "arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/lb/1"
    with Stubber(client) as stubber:
        _stub_resource_explorer(stubber, "", [{"Arn": lb_arn}])
        result = await find_network_resources(REGION, _session(client), ["elb"], mock_ctx)
        stubber.assert_no_pending_responses()

    assert result["total_resources"] == 1


@pytest.mark.asyncio
async def test_find_storage_resources_skips_filtered_view(mock_ctx):
    """A view with a filter is not used as the default view."""
    client = _client("resource-explorer-2")
    with Stubber(client) as stubber:
        stubber.add_response("list_views", {"Views": [VIEW_ARN]})
        stubber.add_response(
            "get_view",
            {"View": {"ViewArn": VIEW_ARN, "Filters": {"FilterString": "service:s3"}}},
            {"ViewArn": VIEW_ARN},
        )
        result = await find_storage_resources(REGION, _session(client), ["s3"], mock_ctx)
        stubber.assert_no_pending_responses()

    assert result == {"error": "No default Resource Explorer view found"}

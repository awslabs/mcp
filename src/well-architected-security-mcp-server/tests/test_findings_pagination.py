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

"""Offline regressions for completeness and continuation in GetSecurityFindings."""

import pytest

from awslabs.well_architected_security_mcp_server.server import get_security_findings
from awslabs.well_architected_security_mcp_server.util.security_services import (
    get_analyzer_findings_count,
)


async def findings(ctx, service, limit):
    """Call the tool entry point; each service fixture replaces the boto3 session."""
    return await get_security_findings(
        ctx,
        region="us-east-1",
        service=service,
        max_findings=limit,
        severity_filter=None,
        check_enabled=False,
        aws_profile=None,
    )


@pytest.mark.parametrize("last_token", [None, "remaining"])
async def test_securityhub_full_page_is_partial_only_with_token(
    mock_ctx, mock_securityhub_client, last_token
):
    page = {"Findings": [{"Id": "first", "Severity": {"Label": "HIGH"}}], "NextToken": "second"}
    final = {"Findings": [{"Id": "second", "Severity": {"Label": "CRITICAL"}}]}
    if last_token:
        final["NextToken"] = last_token
    api = mock_securityhub_client.get_findings
    api.side_effect = [page, final]

    result = await findings(mock_ctx, "securityhub", 2)

    assert [f["Id"] for f in result["findings"]] == ["first", "second"]
    assert result["summary"]["total_count"] == 2
    assert result["summary"]["severity_counts"]["critical"] == 1
    assert result["truncated"] is bool(last_token)
    assert result.get("next_token") == last_token
    first, second = [call.kwargs for call in api.call_args_list]
    assert "NextToken" not in first and second["NextToken"] == "second"
    assert second["MaxResults"] == 1 and first["Filters"] == second["Filters"]


async def test_inspector_empty_page_with_token_is_not_end(mock_ctx, mock_inspector_client):
    api = mock_inspector_client.list_findings
    api.side_effect = [
        {"findings": [], "nextToken": "resume"},
        {"findings": [{"findingArn": "late", "severity": "CRITICAL"}]},
    ]
    result = await findings(mock_ctx, "inspector", 1)

    assert [f["findingArn"] for f in result["findings"]] == ["late"]
    assert result["summary"]["severity_counts"]["critical"] == 1
    assert result["truncated"] is False and not result.get("next_token")
    first, second = [call.kwargs for call in api.call_args_list]
    assert "nextToken" not in first and second["nextToken"] == "resume"
    assert second["maxResults"] == 1 and first["filterCriteria"] == second["filterCriteria"]


async def test_guardduty_default_limit_uses_multiple_valid_service_requests(
    mock_ctx, mock_guardduty_client
):
    ids = [f"{i:032x}" for i in range(51)]
    api = mock_guardduty_client.list_findings
    api.side_effect = [{"FindingIds": ids[:50], "NextToken": "page-2"}, {"FindingIds": ids[50:]}]
    mock_guardduty_client.get_findings.side_effect = lambda DetectorId, FindingIds: {
        "Findings": [{"Id": i, "Severity": 8.0} for i in FindingIds]
    }
    result = await findings(mock_ctx, "guardduty", 100)

    assert [f["Id"] for f in result["findings"]] == ids
    assert result["summary"]["total_count"] == 51 and result["truncated"] is False
    first, second = [call.kwargs for call in api.call_args_list]
    assert first["MaxResults"] == 50 and 1 <= second["MaxResults"] <= 50
    assert "NextToken" not in first and second["NextToken"] == "page-2"
    assert first["FindingCriteria"] == second["FindingCriteria"]
    assert first["DetectorId"] == second["DetectorId"]
    details = mock_guardduty_client.get_findings.call_args_list
    assert [call.kwargs["FindingIds"] for call in details] == [ids[:50], ids[50:]]


async def test_macie_fetches_detail_batches_without_dropping_ids(mock_ctx, mock_macie_client):
    ids = [f"{i:032x}" for i in range(52)]

    def list_ids(*, maxResults, findingCriteria, nextToken=None):
        start = int(nextToken or 0)
        page = ids[start : start + min(maxResults, 51)]
        end = start + len(page)
        return {"findingIds": page, **({"nextToken": str(end)} if end < len(ids) else {})}

    mock_macie_client.list_findings.side_effect = list_ids
    details = mock_macie_client.get_findings
    details.side_effect = lambda findingIds: {"findings": [{"id": i} for i in findingIds]}
    result = await findings(mock_ctx, "macie", len(ids))

    assert [f["id"] for f in result["findings"]] == ids
    assert mock_macie_client.list_findings.call_count >= 2
    assert result["summary"]["total_count"] == len(ids) and result["truncated"] is False
    assert all(1 <= len(call.kwargs["findingIds"]) <= 50 for call in details.call_args_list)


@pytest.mark.parametrize("within_source", [False, True], ids=["next-analyzer", "next-page"])
async def test_access_analyzer_limit_is_global_and_continuation_is_scoped(
    mock_ctx, mock_accessanalyzer_client, within_source
):
    client = mock_accessanalyzer_client
    first = client.list_analyzers.return_value["analyzers"][0]
    second = {**first, "arn": first["arn"] + "-2", "name": "second"}
    client.list_analyzers.side_effect = [
        {"analyzers": [], "nextToken": "first-analyzer"},
        {"analyzers": [first], "nextToken": "second-analyzer"},
        {"analyzers": [second]},
    ]
    entry = {"id": "one", "resourceType": "AWS::S3::Bucket", "action": ["s3:ListBucket"]}
    client.list_findings.return_value = {
        "findings": [entry],
        **({"nextToken": "second-finding"} if within_source else {}),
    }

    result = await findings(mock_ctx, "accessanalyzer", 1)

    assert result["findings"] == [entry]
    assert result["summary"]["resource_type_counts"] == {"AWS::S3::Bucket": 1}
    assert result["truncated"] is True
    assert result["next_analyzer_arn"] == (first if within_source else second)["arn"]
    assert result.get("next_token") == ("second-finding" if within_source else None)
    assert client.list_findings.call_count == 1
    assert client.list_findings.call_args.kwargs["analyzerArn"] == first["arn"]
    tokens = [call.kwargs.get("nextToken") for call in client.list_analyzers.call_args_list]
    assert tokens[:2] == [None, "first-analyzer"]
    if not within_source:
        assert tokens == [None, "first-analyzer", "second-analyzer"]
    client.get_finding.assert_not_called()


async def test_access_analyzer_internal_only_is_not_reported_as_no_account_findings(
    mock_ctx, mock_accessanalyzer_client
):
    client = mock_accessanalyzer_client
    client.list_analyzers.return_value["analyzers"][0]["type"] = "ACCOUNT_INTERNAL_ACCESS"

    result = await findings(mock_ctx, "accessanalyzer", 5)

    assert result["enabled"] and not result["findings"]
    assert "external" in result["message"].lower()
    client.list_findings.assert_not_called()
    client.get_finding.assert_not_called()


async def test_access_analyzer_status_count_spans_pages(mock_ctx, mock_accessanalyzer_client):
    api = mock_accessanalyzer_client.list_findings
    api.side_effect = [
        {"findings": [{"id": "one"}], "nextToken": "page-2"},
        {"findings": [{"id": "two"}]},
    ]
    count = await get_analyzer_findings_count("analyzer-arn", mock_accessanalyzer_client, mock_ctx)

    assert count == "2"
    assert api.call_args.kwargs["analyzerArn"] == "analyzer-arn"
    assert api.call_args.kwargs["nextToken"] == "page-2"


async def test_second_page_failure_is_not_reported_as_complete(mock_ctx, mock_securityhub_client):
    mock_securityhub_client.get_findings.side_effect = [
        {"Findings": [{"Id": "first"}], "NextToken": "another-page"},
        RuntimeError("service unavailable"),
    ]
    result = await findings(mock_ctx, "securityhub", 5)

    assert result.get("error") or result.get("truncated") is True
    assert mock_securityhub_client.get_findings.call_count == 2


async def test_macie_missing_details_does_not_report_complete_results(mock_ctx, mock_macie_client):
    client = mock_macie_client
    client.list_findings.return_value = {"findingIds": ["one", "two"]}
    client.get_findings.return_value = {"findings": [{"id": "one"}]}

    result = await findings(mock_ctx, "macie", 2)

    assert result.get("error") or result.get("truncated") is True


async def test_repeated_inspector_token_stops_without_claiming_completion(
    mock_ctx, mock_inspector_client
):
    api = mock_inspector_client.list_findings
    api.side_effect = [{"findings": [], "nextToken": token} for token in ("a", "b", "a")]

    result = await findings(mock_ctx, "inspector", 10)

    assert result.get("error") or result.get("truncated") is True
    assert [call.kwargs.get("nextToken") for call in api.call_args_list] == [None, "a", "b"]


@pytest.mark.parametrize(
    "service,fixture,list_key,detail_key,id_key",
    [
        ("guardduty", "mock_guardduty_client", "FindingIds", "Findings", "Id"),
        ("macie", "mock_macie_client", "findingIds", "findings", "id"),
    ],
)
async def test_hydration_requires_exact_ids_but_allows_reordering(
    request, mock_ctx, service, fixture, list_key, detail_key, id_key
):
    client = request.getfixturevalue(fixture)
    client.list_findings.return_value = {list_key: ["one", "two"]}
    client.get_findings.side_effect = [
        {detail_key: [{id_key: "two"}, {id_key: "one"}]},
        {detail_key: [{id_key: "one"}, {id_key: "one"}]},
    ]

    valid = await findings(mock_ctx, service, 2)
    assert sorted(row[id_key] for row in valid["findings"]) == ["one", "two"]
    invalid = await findings(mock_ctx, service, 2)
    assert invalid.get("error") and not invalid["findings"]

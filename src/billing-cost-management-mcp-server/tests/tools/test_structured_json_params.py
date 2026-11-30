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

"""Parameters that take a JSON list or object accept it both as a JSON string and as-is.

Each case calls the served tool through an in-memory MCP client, so the tool's advertised
input schema validates the arguments exactly as it would for a real caller. boto3 is
replaced by a recorder; the test compares the AWS requests each form produces.
"""

import fastmcp
import json
import pytest
from awslabs.billing_cost_management_mcp_server.tools import (
    aws_pricing_tools,
    billing_conductor_tools,
    billing_preferences_tools,
    bvs_tools,
    compute_optimizer_automation_tools,
    compute_optimizer_tools,
    cost_allocation_tags_tools,
    cost_category_tools,
    cost_comparison_tools,
    cost_optimization_hub_tools,
    free_tier_usage_tools,
    ri_performance_tools,
    sp_performance_tools,
)
from typing import Any, Dict, List, Tuple
from unittest.mock import MagicMock, patch


BG_ARN = 'arn:aws:billingconductor::123456789012:billinggroup/abcdef1234'
CLI_ARN = 'arn:aws:billingconductor::123456789012:customlineitem/abcdef1234'
EC2_ARN = 'arn:aws:ec2:us-east-1:123456789012:instance/i-0123456789abcdef0'
CE_FILTER = {'Dimensions': {'Key': 'REGION', 'Values': ['us-east-1']}}
CE_GROUP_BY = [{'Type': 'DIMENSION', 'Key': 'REGION'}]
RI_COVERAGE = {
    'operation': 'get_reservation_coverage',
    'start_date': '2025-01-01',
    'end_date': '2025-02-01',
}
SP_COVERAGE = {
    'operation': 'get_savings_plans_coverage',
    'start_date': '2025-01-01',
    'end_date': '2025-02-01',
}
COMPARISON = {
    'operation': 'getCostAndUsageComparisons',
    'baseline_start_date': '2025-01-01',
    'baseline_end_date': '2025-02-01',
    'comparison_start_date': '2025-02-01',
    'comparison_end_date': '2025-03-01',
    'metric_for_comparison': 'UnblendedCost',
}

# (server, tool, base arguments, parameter, structured value)
CASES: List[Tuple[Any, str, Dict[str, Any], str, Any]] = [
    (
        aws_pricing_tools.aws_pricing_server,
        'aws-pricing',
        {'operation': 'get_pricing_from_api', 'service_code': 'AmazonEC2'},
        'filters',
        {'instanceType': 't3.micro'},
    ),
    (
        aws_pricing_tools.aws_pricing_server,
        'aws-pricing',
        {'operation': 'get_pricing_from_api', 'service_code': 'AmazonEC2'},
        'filters',
        [{'Field': 'instanceType', 'Type': 'NONE_OF', 'Value': 't3.micro'}],
    ),
    (
        billing_conductor_tools.billing_conductor_server,
        'list-billing-groups',
        {},
        'filters',
        {'Statuses': ['ACTIVE']},
    ),
    (
        billing_conductor_tools.billing_conductor_server,
        'list-account-associations',
        {},
        'filters',
        {'Association': 'MONITORED'},
    ),
    (
        billing_conductor_tools.billing_conductor_server,
        'list-billing-group-cost-reports',
        {},
        'filters',
        {'BillingGroupArns': [BG_ARN]},
    ),
    (
        billing_conductor_tools.billing_conductor_server,
        'get-billing-group-cost-report',
        {'arn': BG_ARN},
        'billing_period_range',
        {'InclusiveStartBillingPeriod': '2025-01', 'ExclusiveEndBillingPeriod': '2025-03'},
    ),
    (
        billing_conductor_tools.billing_conductor_server,
        'get-billing-group-cost-report',
        {'arn': BG_ARN},
        'group_by',
        ['PRODUCT_NAME'],
    ),
    (
        billing_conductor_tools.billing_conductor_server,
        'list-custom-line-items',
        {},
        'filters',
        {'Names': ['MyCustomLineItem']},
    ),
    (
        billing_conductor_tools.billing_conductor_server,
        'list-custom-line-item-versions',
        {'arn': CLI_ARN},
        'filters',
        {'BillingPeriodRange': {'StartBillingPeriod': '2025-01', 'EndBillingPeriod': '2025-06'}},
    ),
    (
        billing_conductor_tools.billing_conductor_server,
        'list-resources-associated-to-custom-line-item',
        {'arn': CLI_ARN},
        'filters',
        {'Relationship': 'CHILD'},
    ),
    (
        billing_conductor_tools.billing_conductor_server,
        'list-pricing-rules',
        {},
        'filters',
        {'Arns': ['arn:aws:billingconductor::123456789012:pricingrule/abcdef1234']},
    ),
    (
        billing_conductor_tools.billing_conductor_server,
        'list-pricing-plans',
        {},
        'filters',
        {'Arns': ['arn:aws:billingconductor::123456789012:pricingplan/abcdef1234']},
    ),
    (
        billing_preferences_tools.billing_preferences_server,
        'get-billing-preferences',
        {'features': 'CREDIT_PREFERENCE_OPTIONS'},
        'filters',
        [{'name': 'PREFERENCE_KEY', 'value': ['credit/4242']}],
    ),
    (
        bvs_tools.bvs_server,
        'list-billing-views',
        {},
        'arns',
        ['arn:aws:billing::123456789012:billingview/custom-view-abc123'],
    ),
    (bvs_tools.bvs_server, 'list-billing-views', {}, 'billing_view_types', ['PRIMARY', 'CUSTOM']),
    (
        bvs_tools.bvs_server,
        'list-billing-views',
        {},
        'names',
        [{'searchOption': 'STARTS_WITH', 'searchValue': 'MyView'}],
    ),
    (
        compute_optimizer_automation_tools.compute_optimizer_automation_server,
        'compute-optimizer-automation',
        {'operation': 'list_automation_events', 'regions': ['us-east-1']},
        'filters',
        [{'name': 'EventStatus', 'values': ['Complete']}],
    ),
    (
        compute_optimizer_automation_tools.compute_optimizer_automation_server,
        'compute-optimizer-automation',
        {'operation': 'list_automation_rule_preview', 'rule_type': 'AccountRule'},
        'recommended_action_types',
        ['UpgradeEbsVolumeType'],
    ),
    (
        compute_optimizer_automation_tools.compute_optimizer_automation_server,
        'compute-optimizer-automation',
        {
            'operation': 'list_automation_rule_preview',
            'rule_type': 'OrganizationRule',
            'recommended_action_types': '["UpgradeEbsVolumeType"]',
        },
        'organization_scope',
        {'accountIds': ['123456789012']},
    ),
    (
        compute_optimizer_automation_tools.compute_optimizer_automation_server,
        'compute-optimizer-automation',
        {
            'operation': 'list_automation_rule_preview',
            'rule_type': 'AccountRule',
            'recommended_action_types': '["UpgradeEbsVolumeType"]',
        },
        'criteria',
        {'region': [{'comparison': 'StringEquals', 'values': ['us-east-1']}]},
    ),
    (
        compute_optimizer_tools.compute_optimizer_server,
        'compute-optimizer',
        {'operation': 'get_ec2_instance_recommendations'},
        'filters',
        [{'name': 'Finding', 'values': ['Overprovisioned']}],
    ),
    (
        compute_optimizer_tools.compute_optimizer_server,
        'compute-optimizer',
        {'operation': 'get_ec2_instance_recommendations'},
        'account_ids',
        ['123456789012'],
    ),
    (
        compute_optimizer_tools.compute_optimizer_server,
        'compute-optimizer',
        {'operation': 'get_ec2_instance_recommendations'},
        'resource_arns',
        [EC2_ARN],
    ),
    (
        compute_optimizer_tools.compute_optimizer_server,
        'compute-optimizer',
        {'operation': 'get_idle_recommendations'},
        'order_by',
        {'dimension': 'SavingsValue', 'order': 'Desc'},
    ),
    (
        compute_optimizer_tools.compute_optimizer_server,
        'compute-optimizer',
        {'operation': 'get_ec2_instance_recommendations'},
        'cpu_vendor_architectures',
        ['AWS_ARM64'],
    ),
    (
        cost_allocation_tags_tools.cost_allocation_tags_server,
        'list-cost-allocation-tags',
        {},
        'tag_keys',
        ['Environment', 'Team'],
    ),
    (
        cost_category_tools.cost_category_server,
        'list-cost-category-definitions',
        {},
        'supported_resource_types',
        ['billing:billingview'],
    ),
    (
        cost_comparison_tools.cost_comparison_server,
        'cost-comparison',
        COMPARISON,
        'group_by',
        CE_GROUP_BY,
    ),
    (
        cost_comparison_tools.cost_comparison_server,
        'cost-comparison',
        COMPARISON,
        'filter',
        CE_FILTER,
    ),
    (
        cost_optimization_hub_tools.cost_optimization_hub_server,
        'cost-optimization',
        {'operation': 'list_recommendations'},
        'filters',
        {'resourceTypes': ['Ec2Instance']},
    ),
    (
        cost_optimization_hub_tools.cost_optimization_hub_server,
        'cost-optimization',
        {'operation': 'list_recommendations'},
        'order_by',
        {'dimension': 'EstimatedMonthlySavings', 'order': 'Desc'},
    ),
    (
        free_tier_usage_tools.free_tier_usage_server,
        'free-tier-usage',
        {'operation': 'get_free_tier_usage'},
        'filter',
        {'Dimensions': {'Key': 'SERVICE', 'Values': ['AWS Lambda'], 'MatchOptions': ['EQUALS']}},
    ),
    (
        ri_performance_tools.ri_performance_server,
        'ri-performance',
        RI_COVERAGE,
        'metrics',
        ['Hour'],
    ),
    (
        ri_performance_tools.ri_performance_server,
        'ri-performance',
        RI_COVERAGE,
        'group_by',
        [{'Type': 'DIMENSION', 'Key': 'REGION'}],
    ),
    (
        ri_performance_tools.ri_performance_server,
        'ri-performance',
        RI_COVERAGE,
        'filter',
        CE_FILTER,
    ),
    (
        ri_performance_tools.ri_performance_server,
        'ri-performance',
        RI_COVERAGE,
        'sort_by',
        {'Key': 'CoverageHoursPercentage', 'SortOrder': 'DESCENDING'},
    ),
    (
        sp_performance_tools.sp_performance_server,
        'sp-performance',
        SP_COVERAGE,
        'metrics',
        # Not the default, so the test can tell that the value reaches the request.
        ['NotTheDefaultMetric'],
    ),
    (
        sp_performance_tools.sp_performance_server,
        'sp-performance',
        SP_COVERAGE,
        'group_by',
        [{'Type': 'DIMENSION', 'Key': 'REGION'}],
    ),
    (
        sp_performance_tools.sp_performance_server,
        'sp-performance',
        SP_COVERAGE,
        'filter',
        CE_FILTER,
    ),
    (
        sp_performance_tools.sp_performance_server,
        'sp-performance',
        SP_COVERAGE,
        'sort_by',
        {'Key': 'CoveragePercentage', 'SortOrder': 'ASCENDING'},
    ),
]


# Canned responses for calls a tool makes before the request under test.
CANNED: Dict[str, Dict[str, Any]] = {
    'compute-optimizer': {'get_enrollment_status': {'status': 'Active'}},
}


def _case_id(case: Tuple[Any, str, Dict[str, Any], str, Any]) -> str:
    shape = 'list' if isinstance(case[4], list) else 'object'
    return f'{case[1]}:{case[2].get("operation", "")}:{case[3]}:{shape}'


# Parameters whose schema accepts both a list and an object, so no shape is the wrong one.
BOTH_SHAPES = {('aws-pricing', 'filters')}


def _plain(value: Any) -> bool:
    """True when a recorded argument is plain data (not a mock passed back into a call)."""
    if isinstance(value, MagicMock):
        return False
    if isinstance(value, dict):
        return all(_plain(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return all(_plain(v) for v in value)
    return True


def _requests(clients: Dict[str, MagicMock]) -> List[str]:
    """The AWS calls made, as comparable text: service, method path and keyword arguments."""
    out = []
    for service, client in sorted(clients.items()):
        for name, args, kwargs in client.mock_calls:
            if not kwargs or not _plain(kwargs) or not _plain(list(args)):
                continue
            out.append(f'{service}.{name} {json.dumps(kwargs, sort_keys=True, default=str)}')
    return out


async def _call(server: Any, tool: str, arguments: Dict[str, Any]) -> Tuple[List[str], str]:
    """Call the served tool with boto3 recorded; return the AWS requests and the result text."""
    clients: Dict[str, MagicMock] = {}

    def client_for(service_name: str, *args: Any, **kwargs: Any) -> MagicMock:
        if service_name not in clients:
            client = MagicMock(name=service_name)
            for method, response in CANNED.get(service_name, {}).items():
                getattr(client, method).return_value = response
            clients[service_name] = client
        return clients[service_name]

    session = MagicMock()
    session.client.side_effect = client_for
    target = 'awslabs.billing_cost_management_mcp_server.utilities.aws_service_base.boto3.Session'
    with patch(target, return_value=session):
        async with fastmcp.Client(server) as client:
            result = await client.call_tool(tool, arguments, raise_on_error=False)
    text = ' '.join(getattr(c, 'text', '') for c in result.content)
    return _requests(clients), text


@pytest.mark.asyncio
@pytest.mark.parametrize('case', CASES, ids=[_case_id(c) for c in CASES])
async def test_structured_value_sends_the_same_request_as_its_json_string(case):
    """A list or object sends the same AWS request as the same value written as JSON text."""
    server, tool, base, param, value = case
    as_string, string_text = await _call(server, tool, {**base, param: json.dumps(value)})
    as_value, value_text = await _call(server, tool, {**base, param: value})
    without, _ = await _call(server, tool, base)

    assert as_string, f'the JSON-string form made no AWS request: {string_text}'
    assert as_string != without, f'{param} did not reach the AWS request'
    assert as_value == as_string, f'structured form differs: {value_text}'


@pytest.mark.asyncio
@pytest.mark.parametrize('case', CASES, ids=[_case_id(c) for c in CASES])
async def test_advertised_schema_accepts_text_and_the_structured_shape(case):
    """The served schema keeps the string branch and adds the parameter's array or object."""
    server, tool, _, param, value = case
    served = await server.get_tool(tool)
    assert served is not None
    schema = served.parameters['properties'][param]
    types = {b.get('type') for b in schema.get('anyOf', [schema])}
    expected = 'array' if isinstance(value, list) else 'object'
    assert 'string' in types, schema
    assert expected in types, schema
    assert param not in served.parameters.get('required', []), schema


# Operations where the JSON text of an empty value is rejected, so a skipped check would show.
EMPTY_ONLY_CASES: List[Tuple[Any, str, Dict[str, Any], str, Any]] = [
    (
        compute_optimizer_tools.compute_optimizer_server,
        'compute-optimizer',
        {'operation': 'get_ec2_instance_recommendations'},
        'order_by',
        {},
    ),
    (
        ri_performance_tools.ri_performance_server,
        'ri-performance',
        {**RI_COVERAGE, 'operation': 'get_reservation_utilization'},
        'metrics',
        [],
    ),
]
EMPTY_CASES = CASES + EMPTY_ONLY_CASES


@pytest.mark.asyncio
@pytest.mark.parametrize('case', EMPTY_CASES, ids=[_case_id(c) for c in EMPTY_CASES])
async def test_empty_structured_value_behaves_like_its_json_string(case):
    """An empty list or object gets the same request and response as '[]' or '{}'."""
    server, tool, base, param, value = case
    empty: Any = [] if isinstance(value, list) else {}
    as_string, string_text = await _call(server, tool, {**base, param: json.dumps(empty)})
    as_value, value_text = await _call(server, tool, {**base, param: empty})
    assert as_value == as_string
    assert value_text == string_text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'case',
    [c for c in CASES if (c[1], c[3]) not in BOTH_SHAPES],
    ids=[_case_id(c) for c in CASES if (c[1], c[3]) not in BOTH_SHAPES],
)
async def test_wrong_structured_shape_is_rejected_before_any_request(case):
    """An object where a list belongs (or the reverse) is an argument error naming the parameter."""
    server, tool, base, param, value = case
    wrong: Any = {'unexpected': 'object'} if isinstance(value, list) else ['unexpected', 'list']
    requests, text = await _call(server, tool, {**base, param: wrong})
    assert requests == []
    assert param in text
    assert 'validation error' in text

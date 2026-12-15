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

"""AWS Pricing tools for the AWS Billing and Cost Management MCP server.

Updated to use shared utility functions.
"""

from ..utilities.aws_service_base import empty_json_as_text, format_response, handle_aws_error
from ..utilities.constants import PAGINATION_LIMIT_TEXT

# Import operation handlers from local module
from .aws_pricing_operations import (
    AWS_PRICING_SERVICE_NAME,
    get_attribute_values,
    get_pricing_from_api,
    get_service_attributes,
    get_service_codes,
)
from fastmcp import Context, FastMCP
from typing import Any, Dict, List, Optional, Union


aws_pricing_server = FastMCP(
    name='aws-pricing-tools', instructions='Tools for working with AWS Pricing API'
)


@aws_pricing_server.tool(
    name='aws-pricing',
    description="""Comprehensive AWS pricing analysis tool that provides access to AWS service pricing information and cost analysis capabilities.

This tool supports four main operations:
1. get_service_codes: Get a comprehensive list of AWS service codes from the AWS Price List API
2. get_service_attributes: Get filterable attributes for a specific AWS service's pricing
3. get_attribute_values: Get all valid values for a specific attribute of an AWS service
4. get_pricing_from_api: Get detailed pricing information from AWS Price List API with optional filters

USE THE OPERATIONS IN THIS ORDER:
1. get_service_codes: Entry point - discover available AWS services and their unique service codes. Note that service codes may not match your expectations, so it's best to get service codes first.
2. get_service_attributes: Second step - understand which dimensions affect pricing for a chosen service
3. get_attribute_values: Third step - get possible values you can use in pricing filters
4. get_pricing_from_api: Final step - retrieve actual pricing data based on service and filters
**If you deviate from this order of operations, you will struggle to form the correct filters, and you will not get results from the API**

IMPORTANT GUIDELINES:
- When retrieving foundation model pricing, always use the latest models for comparison
- For database compatibility with services, only include confirmed supported databases
- Providing less information is better than giving incorrect information
- Price list APIs can return large data volumes. Use narrower filters to retrieve less data when possible
- Service codes often differ from AWS console names (e.g., 'AmazonES' for OpenSearch)
- Prices are public list rates (On-Demand, and Reserved Instance terms where the service has them). They do not reflect Savings Plans or Reserved Instance coverage, Enterprise Discount Program (EDP) or other private pricing, or credits, so they are not what an account pays; use cost-explorer for actual cost
- When get_pricing_from_api returns more than one product, the response lists varying_attributes (the attributes that tell the products apart; on a response offloaded to SQL, found in its first 1000 products) and a hint. Quote the product that matches the case, not the first one or an average

ARGS:
      ctx: The MCP context object
      operation: The pricing operation to perform ('get_service_codes', 'get_service_attributes', 'get_attribute_values', 'get_pricing_from_api')
      service_code: AWS service code (e.g., 'AmazonEC2', 'AmazonS3', 'AmazonES'). Required for get_service_attributes, get_attribute_values, and get_pricing_from_api operations.
      attribute_name: Attribute name (e.g., 'instanceType', 'location', 'storageClass'). Required for get_attribute_values operation.
      filters: Optional filters for pricing queries, as an object or a list. Object format: {'instanceType': 'm5.large', 'regionCode': 'us-east-1', 'operatingSystem': 'Linux', 'tenancy': 'Shared', 'preInstalledSw': 'NA', 'capacitystatus': 'Used'} returns one product, Linux m5.large in us-east-1: its terms.OnDemand entry is the on-demand price and terms.Reserved holds its Reserved Instance prices. Each attribute you leave out multiplies the products: instanceType and region alone return about 100 EC2 products (other operating systems, tenancies, pre-installed SQL Server, capacity reservation states), each priced separately, some at $0.00. For Windows, also pass licenseModel: 'No License required' is the standard Windows On-Demand price, and the other licenseModel values are separate, cheaper products. For RDS (AmazonRDS), pass databaseEngine and deploymentOption, e.g. {'instanceType': 'db.r6g.large', 'regionCode': 'us-east-1', 'databaseEngine': 'PostgreSQL', 'deploymentOption': 'Single-AZ'}. Several products can still match: skip the one whose usagetype contains UnusedBox (same price, no hardware attributes), and for Aurora engines InstanceUsageIOOptimized is a separate, higher-priced product. For SQL Server and Oracle, also pass licenseModel and databaseEdition, and skip products with deploymentModel 'Custom' (RDS Custom) unless the case is RDS Custom. In the object format, a string or number must equal the whole attribute value, ignoring case (TERM_MATCH), so a comma-separated string usually matches nothing. A list such as {'instanceType': ['m5.large', 'm5.xlarge']} matches any of its values (ANY_OF). For the other match types, use the API's list format: [{'Field': 'instanceType', 'Type': 'NONE_OF', 'Value': 'm5.large,m5.xlarge'}]. Type is TERM_MATCH or EQUALS (whole value, case-insensitive), CONTAINS (substring), ANY_OF or NONE_OF (Value is a comma-separated string or a list). NONE_OF also returns products that do not have the field (for example EBS volumes for instanceType), so pair it with productFamily or another filter. ANY_OF and NONE_OF split on commas, so a value that contains a comma needs TERM_MATCH, EQUALS or CONTAINS. 'location' takes the Price List location name ('US East (N. Virginia)', 'EU (Ireland)'), not a region code. To filter by a region code such as 'us-east-1', use 'regionCode' when get_service_attributes lists it for the service (most services do). Services that list only 'location' take its values as get_attribute_values returns them (for example AWSBudgets, location 'Any'); AWSDataTransfer lists neither and uses fromRegionCode/toRegionCode. An unknown field or value returns no products, not an error.
      max_items: Total items to return (get_service_codes, get_attribute_values, get_pricing_from_api). If it is omitted, the tool fetches every page for """
    + PAGINATION_LIMIT_TEXT
    + """, then returns a partial result. Pass it, or narrow filters, for queries that can be large: an unfiltered get_pricing_from_api call can return hundreds of thousands of products.
      next_token: The pagination.next_token from a previous response of the same operation, to continue where it stopped. Send every other parameter unchanged.

PAGINATION:
- A partial result has `complete_dataset: false` and a warning. Call again with a larger max_items, continue with next_token, or state in the answer that the result is partial.
- total_products_found counts only the products in that response, not earlier or later pages. get_service_codes and get_attribute_values return values in the order the service returns them, which is consistent across pages.
- get_service_attributes is not paginated and ignores max_items and next_token.

RETURNS:
        Dict containing the pricing information

`filters`: pass the object or list itself; the same value as a JSON string is also accepted.""",
)
async def aws_pricing(
    ctx: Context,
    operation: str,
    service_code: Optional[str] = None,
    attribute_name: Optional[str] = None,
    filters: Optional[Union[str, Dict[str, Any], List[Dict[str, Any]]]] = None,
    max_items: Optional[int] = None,
    next_token: Optional[str] = None,
) -> Dict[str, Any]:
    """AWS pricing analysis tool.

    Args:
        ctx: The MCP context object
        operation: The pricing operation to perform ('get_service_codes', 'get_service_attributes', 'get_attribute_values', 'get_pricing_from_api')
        service_code: AWS service code (e.g., 'AmazonEC2', 'AmazonS3', 'AmazonES'). Required for get_service_attributes, get_attribute_values, and get_pricing_from_api operations.
        attribute_name: Attribute name (e.g., 'instanceType', 'location', 'storageClass'). Required for get_attribute_values operation.
        filters: Optional filters for pricing queries as an object or a list: an object of whole-value, case-insensitive matches, where a list value matches any of its values ({"instanceType": ["m5.large", "m5.xlarge"], "regionCode": "us-east-1"}), or the API's list of {"Field", "Type", "Value"} filters.
        max_items: Total items to return for the paginated operations. None fetches every page.
        next_token: Continuation token from a previous response of the same operation.

    Returns:
        Dict containing the pricing information
    """
    filters = empty_json_as_text(filters)
    try:
        await ctx.info(f'AWS Pricing operation: {operation}')

        if operation == 'get_service_codes':
            return await get_service_codes(ctx, max_items=max_items, next_token=next_token)

        elif operation == 'get_service_attributes':
            if not service_code:
                return format_response(
                    'error',
                    {'message': 'service_code is required for get_service_attributes operation'},
                    error_type='validation_error',
                    operation=operation,
                    service=AWS_PRICING_SERVICE_NAME,
                )
            return await get_service_attributes(ctx, service_code)

        elif operation == 'get_attribute_values':
            if not service_code or not attribute_name:
                return format_response(
                    'error',
                    {
                        'message': 'service_code and attribute_name are required for get_attribute_values operation'
                    },
                    error_type='validation_error',
                    operation=operation,
                    service=AWS_PRICING_SERVICE_NAME,
                )
            return await get_attribute_values(
                ctx, service_code, attribute_name, max_items=max_items, next_token=next_token
            )

        elif operation == 'get_pricing_from_api':
            if not service_code:
                return format_response(
                    'error',
                    {'message': 'service_code is required for get_pricing_from_api operation'},
                    error_type='validation_error',
                    operation=operation,
                    service=AWS_PRICING_SERVICE_NAME,
                )
            return await get_pricing_from_api(
                ctx, service_code, filters, max_items=max_items, next_token=next_token
            )

        else:
            return format_response(
                'error',
                {
                    'message': f'Unknown operation: {operation}. Supported operations: get_service_codes, get_service_attributes, get_attribute_values, get_pricing_from_api'
                },
                error_type='validation_error',
                operation=operation,
                service=AWS_PRICING_SERVICE_NAME,
            )

    except Exception as e:
        # Use shared error handler for consistent error reporting
        return await handle_aws_error(ctx, e, operation, AWS_PRICING_SERVICE_NAME)

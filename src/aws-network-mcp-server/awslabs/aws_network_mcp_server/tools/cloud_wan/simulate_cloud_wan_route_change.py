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

from awslabs.aws_network_mcp_server.utils.aws_common import get_aws_client
from awslabs.aws_network_mcp_server.utils.formatters import format_routes
from fastmcp.exceptions import ToolError
from pydantic import Field
from typing import Annotated, Any, Dict, List, Optional, Set, Tuple


async def simulate_cwan_route_change(
    changes: Annotated[
        List[Dict[str, str]],
        Field(
            ...,
            description="List of attachemnt IDs and segments to move the routes to. Format is {'attachment_id': 'xxxx', 'segment': 'yyyyy'}",
        ),
    ],
    region: Annotated[
        str, Field(..., description='AWS region for which the route simulation should be done')
    ],
    cloudwan_region: Annotated[
        str, Field(..., description='AWS region where the Cloud WAN is located')
    ],
    core_network_id: Annotated[str, Field(..., description='AWS Cloud WAN core network ID')],
    profile_name: Annotated[
        Optional[str],
        Field(
            ...,
            description='AWS CLI Profile Name to access the AWS account where the resources are deployed. By default uses the profile configured in MCP configuration',
        ),
    ] = None,
) -> Dict[str, Any]:
    """Simulate Cloud WAN network changes for a single region. Provide list of attachment IDs and the segments where to put them.

    This script will get the active route tables from Cloud WAN for single region and then simulate how the route tables would look like when attachemnt routes are changed.

    RELATED TOOLS:
        - Use get_cloudwan_details() first to understand current state
        - Use get_cloud_wan_routes() to see current routing
        - Use find_cloudwan_vpc_attachment() to identify attachment segments

    SIMULATION WORKFLOW:
        1. Get current state with get_cloudwan_details()
        2. Run simulation with this tool
        3. Compare 'before' and 'after' route tables

    Provide only the attachment id to simulate a scenario where the attachment is completely removed.

    example input for changes attribute to simulate moving an attachment from segment to another
    [
        {
            "attachment_id": "attachment-1234567890abcdefg",
            "segment": "segmentA"
        }
    ]

    Example input for changes attribute to simulate removing attachment completely.
    [
        {
            "attachment_id": "attachment-1234567890abcdefg",
        }
    ]

    Returns:
        List of dict: Original Cloud WAN route tables
        List of dict: Modified Cloud WAN route tables
    """
    try:
        nm_client = get_aws_client('networkmanager', cloudwan_region, profile_name)

        core_network = nm_client.get_core_network(CoreNetworkId=core_network_id)['CoreNetwork']
        global_network_id = core_network['GlobalNetworkId']
    except Exception as e:
        raise ToolError(
            f'There was an error when trying to get the core network details. Error: {str(e)}.'
        )

    # Index requested changes by attachment_id (first matching change wins, O(C)).
    change_map: Dict[str, Dict[str, str]] = {}
    for change in changes:
        change_map.setdefault(change['attachment_id'], change)
    get_change = change_map.get

    all_routes: Dict[str, List[Dict[str, Any]]] = {}
    routes_to_change: List[Tuple[Dict[str, Any], str, str, Optional[str]]] = []
    removed_cidrs_by_key: Dict[str, Set[str]] = {}

    for segment in core_network['Segments']:
        if region not in segment['EdgeLocations']:
            continue

        seg_name = segment['Name']
        routes = nm_client.get_network_routes(
            GlobalNetworkId=global_network_id,
            RouteTableIdentifier={
                'CoreNetworkSegmentEdge': {
                    'CoreNetworkId': core_network_id,
                    'SegmentName': seg_name,
                    'EdgeLocation': region,
                }
            },
        )['NetworkRoutes']

        key = f'{seg_name}/{region}'
        all_routes[key] = routes
        if not change_map or not routes:
            continue

        removed_cidrs: Optional[Set[str]] = None
        append_change = routes_to_change.append
        for route in routes:
            destinations = route.get('Destinations')
            if not destinations:
                continue
            dest = destinations[0]
            attachment = dest.get('TransitGatewayAttachmentId') or dest.get(
                'CoreNetworkAttachmentId'
            )
            if attachment is None:
                continue
            matched_change = get_change(attachment)
            if matched_change is not None:
                append_change((route, seg_name, attachment, matched_change.get('segment')))
                if removed_cidrs is None:
                    removed_cidrs = {route['DestinationCidrBlock']}
                    removed_cidrs_by_key[key] = removed_cidrs
                else:
                    removed_cidrs.add(route['DestinationCidrBlock'])

    # Build modified route tables in a single linear pass without deep-copying untouched data.
    modified_routes: Dict[str, List[Dict[str, Any]]] = {}
    for key, routes in all_routes.items():
        removed_cidrs = removed_cidrs_by_key.get(key)
        if removed_cidrs:
            modified_routes[key] = [
                r for r in routes if r['DestinationCidrBlock'] not in removed_cidrs
            ]
        else:
            modified_routes[key] = routes

    change_records: List[Dict[str, Any]] = []
    segment_changes: Dict[str, Dict[str, int]] = {}
    added_by_key: Dict[str, List[Dict[str, Any]]] = {}

    for route, old_segment, attachment, new_segment in routes_to_change:
        destination_cidr = route['DestinationCidrBlock']

        if new_segment:
            new_key = f'{new_segment}/{region}'
            added_list = added_by_key.get(new_key)
            if added_list is None:
                added_by_key[new_key] = [route]
            else:
                added_list.append(route)

            change_records.append(
                {
                    'action': 'moved',
                    'destination': destination_cidr,
                    'attachment': attachment,
                    'from': old_segment,
                    'to': new_segment,
                }
            )

            seg_counts = segment_changes.get(new_segment)
            if seg_counts is None:
                segment_changes[new_segment] = {'removed': 0, 'added': 1}
            else:
                seg_counts['added'] += 1
        else:
            change_records.append(
                {
                    'action': 'removed',
                    'destination': destination_cidr,
                    'attachment': attachment,
                    'from': old_segment,
                }
            )

        old_counts = segment_changes.get(old_segment)
        if old_counts is None:
            segment_changes[old_segment] = {'removed': 1, 'added': 0}
        else:
            old_counts['removed'] += 1

    changed_keys: Set[str] = set(removed_cidrs_by_key)
    for new_key, added_routes in added_by_key.items():
        changed_keys.add(new_key)
        removed_cidrs = removed_cidrs_by_key.get(new_key)
        if removed_cidrs:
            added_routes = [
                r for r in added_routes if r['DestinationCidrBlock'] not in removed_cidrs
            ]
        existing = modified_routes.get(new_key)
        if existing is not None:
            if existing is all_routes.get(new_key):
                existing = list(existing)
                modified_routes[new_key] = existing
            existing.extend(added_routes)
        else:
            modified_routes[new_key] = added_routes

    before_formatted = format_routes(all_routes, core_network_id)
    if not changed_keys:
        if isinstance(before_formatted, dict) and 'segments' in before_formatted:
            after_formatted = {
                **before_formatted,
                'segments': {
                    seg_name: {
                        **seg_data,
                        'regions': {
                            reg: {**reg_data, 'routes': list(reg_data['routes'])}
                            for reg, reg_data in seg_data['regions'].items()
                        },
                    }
                    for seg_name, seg_data in before_formatted['segments'].items()
                },
            }
        else:
            after_formatted = format_routes(modified_routes, core_network_id)
    elif isinstance(before_formatted, dict) and 'segments' in before_formatted:
        after_partial = format_routes(
            {k: modified_routes[k] for k in changed_keys}, core_network_id
        )
        before_segments = before_formatted['segments']
        partial_segments = after_partial['segments']
        after_segments: Dict[str, Any] = {}
        for key in modified_routes:
            seg_name = key.split('/', 1)[0]
            if key in changed_keys:
                after_segments[seg_name] = partial_segments[seg_name]
            else:
                orig_seg = before_segments[seg_name]
                after_segments[seg_name] = {
                    **orig_seg,
                    'regions': {
                        reg: {**reg_data, 'routes': list(reg_data['routes'])}
                        for reg, reg_data in orig_seg['regions'].items()
                    },
                }
        after_formatted = {**before_formatted, 'segments': after_segments}
    else:
        after_formatted = format_routes(modified_routes, core_network_id)

    return {
        'summary': {
            'total_routes_moved': len(routes_to_change),
            'region': region,
            'segment_changes': segment_changes,
        },
        'changes': change_records,
        'route_tables': {
            'before': before_formatted,
            'after': after_formatted,
        },
    }

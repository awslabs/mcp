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

import boto3
import json
import time
import traceback
import warnings
from awslabs.mysql_mcp_server import __user_agent__
from botocore.config import Config
from botocore.exceptions import ClientError
from loguru import logger
from typing import Any, Dict, Optional, Tuple


def internal_create_rds_client(region: str):
    """Create an RDS client with custom user agent configuration."""
    return boto3.client('rds', region_name=region, config=Config(user_agent_extra=__user_agent__))


def _normalize_host(host: Optional[str]) -> str:
    """Normalize a hostname for case-insensitive comparison.

    DNS is case-insensitive, so endpoint matching must be too. Centralizing
    normalization here keeps the invariant with the resolver rather than
    relying on every caller to remember to lowercase.
    """
    return host.strip().lower() if host else ''


def internal_require_aws_port(raw: Any, context: str) -> int:
    """Coerce an AWS-reported port to a positive int, or fail closed.

    A missing or malformed port from AWS is treated as an error rather than
    defaulting to 3306. For a security-sensitive endpoint check we must never
    guess the port a connection will actually be made on.
    """
    if raw is None or raw == '':
        raise ValueError(f'AWS returned no port for {context}; refusing to guess a default.')
    try:
        port = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f'AWS returned a malformed port {raw!r} for {context}; refusing to guess a default.'
        ) from exc
    if port <= 0:
        raise ValueError(
            f'AWS returned a non-positive port {port} for {context}; refusing to guess a default.'
        )
    return port


def internal_resolve_cluster_endpoint(
    cluster_properties: Dict[str, Any], region: str, requested_host: str
) -> Optional[Tuple[str, int]]:
    """Resolve a caller-supplied host to a valid (host, port) cluster endpoint.

    Compares requested_host against the cluster's AWS-advertised endpoints and,
    on a match, returns the AWS-sourced (host, port) so the connection string is
    never built from caller input. This prevents directing DB credentials or
    IAM auth tokens at an attacker-controlled host. Comparison is
    case-insensitive; this helper owns that invariant so callers cannot
    accidentally perform a case-sensitive match.

    Cluster-level endpoints — writer (Endpoint), reader (ReaderEndpoint) and
    custom (CustomEndpoints) — are checked first with no additional API calls.
    Member-instance endpoints are enumerated (one describe_db_instances call per
    member) only if none of those match, so the common writer/reader/custom case
    makes zero describe_db_instances calls. A connection that targets a member
    instance endpoint still costs one call per member until it matches.

    Ports are AWS-sourced. A missing or malformed port on the matching endpoint
    is an error (raise), never guessed.

    Args:
        cluster_properties: Cluster properties from internal_get_cluster_properties.
        region: AWS region (used to fetch member instance endpoints).
        requested_host: The caller-supplied db_endpoint host to validate.

    Returns:
        The matched (host, port) with AWS-sourced values, or None if the host
        matches no endpoint of the cluster.

    Raises:
        ValueError: The matching endpoint has no usable AWS port.
        ClientError: describe_db_instances failed for a reason other than
            DBInstanceNotFound (e.g. AccessDenied, throttling) — surfaced so the
            caller sees the real cause instead of a misleading rejection.
    """
    target = _normalize_host(requested_host)

    # Cluster-level endpoints first — no API calls.
    cluster_hosts = [
        cluster_properties.get('Endpoint'),
        cluster_properties.get('ReaderEndpoint'),
        *(cluster_properties.get('CustomEndpoints', []) or []),
    ]
    for host in cluster_hosts:
        if host and _normalize_host(host) == target:
            return (
                host,
                internal_require_aws_port(cluster_properties.get('Port'), f"endpoint '{host}'"),
            )

    # No cluster-level match — only now pay for member enumeration.
    members = cluster_properties.get('DBClusterMembers', []) or []
    instance_ids = [
        m.get('DBInstanceIdentifier') for m in members if m.get('DBInstanceIdentifier')
    ]
    if instance_ids:
        rds_client = internal_create_rds_client(region=region)
        for instance_id in instance_ids:
            try:
                response = rds_client.describe_db_instances(DBInstanceIdentifier=instance_id)
            except ClientError as e:
                error_code = e.response['Error']['Code']
                # A genuinely missing instance is safe to skip: the caller may
                # still match another member. But access-denied / throttling
                # means we could NOT enumerate the cluster's real endpoints —
                # continuing would degrade into a misleading "does not match"
                # rejection, so surface the real cause instead.
                if error_code in ('DBInstanceNotFound', 'DBInstanceNotFoundFault'):
                    logger.warning(
                        "Member instance '{}' not found while resolving cluster "
                        'endpoints; skipping: {}',
                        instance_id,
                        e.response['Error']['Message'],
                    )
                    continue
                logger.error(
                    "Could not resolve endpoint for member instance '{}' ({}); "
                    'aborting endpoint validation to avoid a misleading rejection: {}',
                    instance_id,
                    error_code,
                    e.response['Error']['Message'],
                )
                raise
            for instance in response.get('DBInstances', []):
                instance_endpoint = instance.get('Endpoint', {}) or {}
                host = instance_endpoint.get('Address')
                if host and _normalize_host(host) == target:
                    return (
                        host,
                        internal_require_aws_port(
                            instance_endpoint.get('Port'), f"endpoint '{host}'"
                        ),
                    )

    logger.info(
        "Requested host '{}' matched no endpoint of the cluster (writer/reader/custom/members).",
        requested_host,
    )
    return None


def internal_get_instance_properties(target_endpoint: str, region: str) -> Dict[str, Any]:
    """Retrieve RDS instance properties from AWS."""
    rds_client = internal_create_rds_client(region=region)
    paginator = rds_client.get_paginator('describe_db_instances')

    # Case-insensitive comparison (DNS is case-insensitive), matching the
    # cluster resolver's behaviour so a legitimate endpoint supplied in a
    # different case is not wrongly reported as "not found".
    target = _normalize_host(target_endpoint)
    try:
        for page in paginator.paginate():
            for instance in page['DBInstances']:
                endpoint = instance.get('Endpoint', {}).get('Address')
                if endpoint and _normalize_host(endpoint) == target:
                    return instance
    except ClientError as e:
        error_code = e.response['Error']['Code']
        logger.error(
            f'AWS error fetching all instances in region:{region} '
            f'{error_code} - {e.response["Error"]["Message"]}'
        )
        raise
    except Exception as e:
        logger.error(
            f'Error fetching all instances in region:{region}.  Error: {type(e).__name__}: {e}'
        )
        raise

    not_found_error = (
        f"AWS error fetching instance by endpoint: '{target_endpoint}' in region:{region}"
    )
    logger.error(not_found_error)
    raise ValueError(not_found_error)


# Engines a standalone instance may have when it is resolved by identifier.
_INSTANCE_ENGINES = frozenset({'mysql', 'mariadb'})

# Instance states in which the instance cannot accept a connection, per the
# RDS "Viewing instance status" guide. Other states, such as 'backing-up' or
# 'storage-optimization', are not refused here.
_INSTANCE_UNUSABLE_STATUSES = frozenset(
    {
        'creating',
        'delete-precheck',
        'deleting',
        'failed',
        'inaccessible-encryption-credentials',
        'inaccessible-encryption-credentials-recoverable',
        'incompatible-create',
        'incompatible-network',
        'incompatible-restore',
        'insufficient-capacity',
        'starting',
        'stopped',
        'stopping',
    }
)


def internal_get_instance_properties_by_identifier(
    instance_identifier: str, region: str
) -> Dict[str, Any]:
    """Retrieve RDS DB instance properties by DB instance identifier.

    Args:
        instance_identifier: RDS DB instance identifier
        region: AWS region (e.g., 'us-east-1')

    Returns:
        Dict[str, Any]: DB instance properties from the RDS API

    Raises:
        ValueError: If an argument is empty or the instance is not found
        ClientError: If the AWS API call fails
    """
    if not instance_identifier or not region:
        raise ValueError('instance_identifier and region are required')

    rds_client = internal_create_rds_client(region=region)
    try:
        response = rds_client.describe_db_instances(DBInstanceIdentifier=instance_identifier)
    except ClientError as e:
        logger.error(
            f"AWS error fetching instance '{instance_identifier}': "
            f'{e.response["Error"]["Code"]} - {e.response["Error"]["Message"]}'
        )
        raise

    instances = response.get('DBInstances', [])
    if not instances:
        raise ValueError(f"Instance '{instance_identifier}' not found in region '{region}'")
    instance = instances[0]

    # Fail explicitly when the identifier names an instance this server cannot
    # use, instead of passing its endpoint on and failing later at the MySQL
    # handshake with a less clear error.
    engine = instance.get('Engine', '')
    if engine not in _INSTANCE_ENGINES:
        raise ValueError(
            f"Instance '{instance_identifier}' was found, but its engine is "
            f"'{engine}', not MySQL or MariaDB."
        )
    status = instance.get('DBInstanceStatus', '')
    if status in _INSTANCE_UNUSABLE_STATUSES:
        raise ValueError(
            f"Instance '{instance_identifier}' was found, but its status is "
            f"'{status}'; it cannot accept connections now."
        )
    return instance


def internal_get_cluster_properties(cluster_identifier: str, region: str) -> Dict[str, Any]:
    """Retrieve RDS cluster properties from AWS.

    Args:
        cluster_identifier: RDS cluster identifier
        region: AWS region (e.g., 'us-east-1')

    Returns:
        Dict[str, Any]: Cluster properties from AWS RDS API

    Raises:
        ValueError: If cluster_identifier or region is empty
        ClientError: If AWS API call fails
    """
    if not cluster_identifier or not region:
        raise ValueError('cluster_identifier and region are required')

    logger.info(f"Fetching properties for cluster '{cluster_identifier}' in '{region}' ")

    try:
        rds_client = internal_create_rds_client(region)
        response = rds_client.describe_db_clusters(DBClusterIdentifier=cluster_identifier)

        clusters = response.get('DBClusters', [])
        if not clusters:
            raise ValueError(f"Cluster '{cluster_identifier}' not found in region '{region}'")

        cluster_properties = clusters[0]

        logger.info(
            f"Retrieved cluster '{cluster_identifier}': "
            f'Status={cluster_properties.get("Status")}, '
            f'Engine={cluster_properties.get("Engine")}'
        )

        logger.debug(
            f'Cluster properties: {json.dumps(cluster_properties, indent=2, default=str)}'
        )

        return cluster_properties

    except ClientError as e:
        error_code = e.response['Error']['Code']
        logger.error(
            f"AWS error fetching cluster '{cluster_identifier}': "
            f'{error_code} - {e.response["Error"]["Message"]}'
        )
        raise
    except Exception as e:
        logger.error(f'Error fetching cluster properties: {type(e).__name__}: {e}')
        raise


def internal_create_aurora_cluster(
    region: str,
    cluster_identifier: str,
    engine_version: str,
    database_name: str,
    master_username: str = 'admin',
    min_capacity: float = 0.5,
    max_capacity: float = 4,
    enable_cloudwatch_logs: bool = True,
    db_subnet_group_name: Optional[str] = None,
    vpc_security_group_ids: Optional[list] = None,
    cluster_type: str = 'serverless_v2',
    db_instance_class: str = 'db.serverless',
) -> Dict[str, Any]:
    """Create an Aurora MySQL cluster with a single writer instance.

    Credentials are automatically managed by AWS Secrets Manager.

    Args:
        region: region of the cluster
        cluster_identifier: Name of the Aurora cluster
        engine_version: MySQL engine version (e.g., '8.0', '8.4')
        database_name: Name of the default database
        master_username: Primary username for the database
        min_capacity: minimum ACU capacity (Serverless v2 only; ignored when cluster_type='provisioned')
        max_capacity: maximum ACU capacity (Serverless v2 only; ignored when cluster_type='provisioned')
        enable_cloudwatch_logs: Enable CloudWatch logs export
        db_subnet_group_name: Optional DB subnet group name. Required when
            the account does not have default VPC subnets (most production
            and corporate accounts). When None, RDS tries to auto-discover
            default subnets, which only works in accounts that have them.
        vpc_security_group_ids: Optional list of VPC security group IDs to
            attach to the cluster. When None, RDS falls back to the default
            VPC security group.
        cluster_type: Aurora cluster topology. 'serverless_v2' creates a
            Serverless v2 cluster with auto-scaling ACU (recommended for
            variable / bursty / cost-sensitive workloads). 'provisioned'
            creates a fixed-capacity cluster with a chosen instance class
            (recommended for steady-state production workloads with
            predictable load). Defaults to 'serverless_v2' to preserve
            existing behavior.
        db_instance_class: Writer instance class. Use 'db.serverless' (the
            default) for Serverless v2. For provisioned, choose a
            non-serverless class such as 'db.r6g.large', 'db.r6g.xlarge',
            'db.r7g.large', etc.

    Returns:
        Dictionary containing cluster information and secret ARN

    Raises:
        ValueError: when required arguments are empty, or when cluster_type
            and db_instance_class are inconsistent (Serverless v2 requires
            'db.serverless'; provisioned requires a non-serverless class).
    """
    if not region:
        raise ValueError('region is required')
    if not cluster_identifier:
        raise ValueError('cluster_identifier is required')
    if not engine_version:
        raise ValueError('engine_version is required')
    if not database_name:
        raise ValueError('database_name is required')

    if cluster_type not in ('serverless_v2', 'provisioned'):
        raise ValueError(
            f"cluster_type must be 'serverless_v2' or 'provisioned' (got '{cluster_type}')"
        )
    if cluster_type == 'serverless_v2' and db_instance_class != 'db.serverless':
        raise ValueError(
            "Serverless v2 clusters require db_instance_class='db.serverless' "
            f"(got '{db_instance_class}')"
        )
    if cluster_type == 'provisioned' and db_instance_class == 'db.serverless':
        raise ValueError(
            'Provisioned clusters require a non-serverless db_instance_class '
            "(e.g. 'db.r6g.large', 'db.r6g.xlarge', 'db.r7g.large')"
        )
    if cluster_type == 'provisioned' and db_instance_class.startswith('db.t'):
        logger.warning(
            f'db_instance_class={db_instance_class} is a burstable t-class instance. '
            'Burstable classes can exhaust CPU credits under sustained load and are '
            'not recommended for production transactional workloads.'
        )

    rds_client = internal_create_rds_client(region=region)

    tags = []
    tags.append({'Key': 'CreatedBy', 'Value': 'MCP'})

    enable_cloudwatch_logs_exports = []
    if enable_cloudwatch_logs:
        enable_cloudwatch_logs_exports = ['audit', 'error', 'general', 'slowquery']

    try:
        logger.info(
            f'Creating Aurora MySQL cluster:{cluster_identifier} '
            f'region:{region} engine_version:{engine_version} database_name:{database_name} '
            f'master_username:{master_username} '
            f'cluster_type:{cluster_type} db_instance_class:{db_instance_class} '
            f'db_subnet_group_name:{db_subnet_group_name} '
            f'vpc_security_group_ids:{vpc_security_group_ids}'
        )

        cluster_params = {
            'DBClusterIdentifier': cluster_identifier,
            'Engine': 'aurora-mysql',
            'EngineVersion': engine_version,
            'MasterUsername': master_username,
            'DatabaseName': database_name,
            'ManageMasterUserPassword': True,
            'Tags': tags,
            'DeletionProtection': False,
            'CopyTagsToSnapshot': True,
            'EnableHttpEndpoint': True,
            'EnableCloudwatchLogsExports': enable_cloudwatch_logs_exports,
        }

        # Only pass network parameters when the caller supplies them.
        # Passing empty/None values causes RDS to reject the request with
        # InvalidParameterCombination instead of falling back to defaults.
        if db_subnet_group_name:
            cluster_params['DBSubnetGroupName'] = db_subnet_group_name
        if vpc_security_group_ids:
            cluster_params['VpcSecurityGroupIds'] = list(vpc_security_group_ids)

        if cluster_type == 'serverless_v2':
            cluster_params['ServerlessV2ScalingConfiguration'] = {
                'MinCapacity': min_capacity,
                'MaxCapacity': max_capacity,
            }

        cluster_create_start_time = time.time()
        cluster_response = rds_client.create_db_cluster(**cluster_params)

        cluster_info = cluster_response['DBCluster']
        logger.info(
            f'Cluster {cluster_identifier} creation call started successfully. Status: {cluster_info["Status"]}'
        )

        logger.info('Waiting for cluster to become available...')
        waiter = rds_client.get_waiter('db_cluster_available')
        waiter.wait(
            DBClusterIdentifier=cluster_identifier, WaiterConfig={'Delay': 5, 'MaxAttempts': 120}
        )

        logger.info(f'Cluster {cluster_identifier} is now available')
        cluster_create_stop_time = time.time()
        elapsed_time = cluster_create_stop_time - cluster_create_start_time
        logger.info(f'Cluster creation {cluster_identifier} took {elapsed_time:.2f} seconds')

        instance_identifier = f'{cluster_identifier}-instance-1'
        logger.info(f'Creating writer instance: {instance_identifier}')

        instance_params = {
            'DBInstanceIdentifier': instance_identifier,
            'DBInstanceClass': db_instance_class,
            'Engine': 'aurora-mysql',
            'DBClusterIdentifier': cluster_identifier,
            'PubliclyAccessible': False,
            'Tags': tags,
            'CopyTagsToSnapshot': True,
        }

        instance_create_start_time = time.time()
        rds_client.create_db_instance(**instance_params)

        logger.info(f'Writer instance {instance_identifier} created successfully')

        logger.info(f'Waiting for instance {instance_identifier} to become available...')
        instance_waiter = rds_client.get_waiter('db_instance_available')
        instance_waiter.wait(
            DBInstanceIdentifier=instance_identifier,
            WaiterConfig={
                'Delay': 1,
                'MaxAttempts': 1800,
            },
        )

        logger.info(f'Instance {instance_identifier} is now available')
        instance_create_stop_time = time.time()
        elapsed_time = instance_create_stop_time - instance_create_start_time
        logger.info(f'Instance creation {instance_identifier} took {elapsed_time:.2f} seconds')

        final_cluster = rds_client.describe_db_clusters(DBClusterIdentifier=cluster_identifier)[
            'DBClusters'
        ][0]

        return final_cluster

    except ClientError as e:
        logger.error(
            f"AWS error creating serverless cluster '{cluster_identifier}': "
            f'{e.response["Error"]["Code"]} - {e.response["Error"]["Message"]}'
        )
        raise
    except Exception as e:
        logger.error(
            f"Error creating serverless cluster '{cluster_identifier}': {type(e).__name__}: {e}"
        )
        raise


def setup_aurora_iam_policy_for_current_user(
    db_user: str, cluster_resource_id: str, cluster_region: str
) -> Optional[str]:
    """Create or update IAM policy for Aurora access.

    Maintains one policy per user, adding new clusters as they're created.

    Args:
        db_user: MySQL username (must have IAM auth enabled in database)
        cluster_resource_id: The DBI resource ID (e.g., 'cluster-ABCD123XYZ')
        cluster_region: AWS region where the Aurora cluster is located

    Returns:
        Policy ARN if successful, None otherwise

    Raises:
        ValueError: If running as federated user, root, or invalid identity
    """
    if not db_user or not isinstance(db_user, str):
        raise ValueError('db_user must be a non-empty string')
    if not cluster_resource_id or not isinstance(cluster_resource_id, str):
        raise ValueError('cluster_resource_id must be a non-empty string')
    if not cluster_region or not isinstance(cluster_region, str):
        raise ValueError('cluster_region must be a non-empty string')

    sts = boto3.client('sts', config=Config(user_agent_extra=__user_agent__))
    iam = boto3.client('iam', config=Config(user_agent_extra=__user_agent__))

    try:
        identity = sts.get_caller_identity()
        account_id = identity['Account']
        arn = identity['Arn']
        user_id = identity['UserId']

        logger.info('Current Identity:')
        logger.info(f'  ARN: {arn}')
        logger.info(f'  Account: {account_id}')
        logger.info(f'  UserID: {user_id}')

    except Exception as e:
        logger.error(f'Error getting caller identity: {e}')
        raise

    current_user = None
    current_role = None
    identity_type = None

    if ':user/' in arn:
        current_user = arn.split(':user/')[-1].split('/')[-1]
        identity_type = 'user'
        logger.info('  Type: IAM User')
        logger.info(f'  Username: {current_user}')

    elif ':assumed-role/' in arn:
        parts = arn.split(':assumed-role/')[-1].split('/')
        current_role = parts[0]
        session_name = parts[1] if len(parts) > 1 else 'unknown'

        identity_type = 'role'
        logger.info('  Type: Assumed Role Session')
        logger.info(f'  Base Role: {current_role}')
        logger.info(f'  Session Name: {session_name}')
        logger.info(f'  -> Will attach policy to base role: {current_role}')
        logger.warning(
            f"Policy will be attached to role '{current_role}'\n"
            f'   This will grant Aurora access to ALL users/services that assume this role.'
        )

    elif ':federated-user/' in arn:
        logger.error('  Type: Federated User')
        raise ValueError(
            'Cannot attach policies to federated users.\n'
            'Please use the parent IAM user or role instead.'
        )

    elif ':root' in arn:
        logger.error('  Type: Root User')
        raise ValueError(
            'Cannot (and should not) attach policies to root user.\n'
            'Please use an IAM user instead.'
        )

    else:
        raise ValueError(f'Unexpected ARN format: {arn}')

    policy_name = f'AuroraIAMAuth-{db_user}'
    policy_arn = f'arn:aws:iam::{account_id}:policy/{policy_name}'

    new_resource_arn = (
        f'arn:aws:rds-db:{cluster_region}:{account_id}:dbuser:{cluster_resource_id}/{db_user}'
    )

    logger.info('\nPolicy Configuration:')
    logger.info(f'  Policy Name: {policy_name}')
    logger.info(f'  New Resource: {new_resource_arn}')
    logger.info(f'  Cluster Region: {cluster_region}')
    logger.info(f'  Cluster Resource ID: {cluster_resource_id}')

    try:
        existing_policy = iam.get_policy(PolicyArn=policy_arn)
        logger.info(f'\nPolicy already exists: {policy_name}')

        policy_version = iam.get_policy_version(
            PolicyArn=policy_arn, VersionId=existing_policy['Policy']['DefaultVersionId']
        )

        current_doc = policy_version['PolicyVersion']['Document']
        current_resources = current_doc['Statement'][0]['Resource']

        if isinstance(current_resources, str):
            current_resources = [current_resources]

        logger.info(f'  Current resources in policy: {len(current_resources)}')
        for idx, res in enumerate(current_resources, 1):
            logger.info(f'    {idx}. {res}')

        if new_resource_arn in current_resources:
            logger.info('\nCluster already included in policy - no update needed')
        else:
            current_resources.append(new_resource_arn)
            logger.info('\n-> Adding new cluster to policy...')

            updated_doc = {
                'Version': '2012-10-17',
                'Statement': [
                    {'Effect': 'Allow', 'Action': 'rds-db:connect', 'Resource': current_resources}
                ],
            }

            versions = iam.list_policy_versions(PolicyArn=policy_arn)['Versions']
            logger.info(f'  Current policy versions: {len(versions)}/5')

            if len(versions) >= 5:
                non_default_versions = [v for v in versions if not v['IsDefaultVersion']]
                if non_default_versions:
                    oldest_version = sorted(non_default_versions, key=lambda v: v['CreateDate'])[0]
                    logger.info(
                        f'  Deleting oldest version: {oldest_version["VersionId"]} (created {oldest_version["CreateDate"]})'
                    )
                    iam.delete_policy_version(
                        PolicyArn=policy_arn, VersionId=oldest_version['VersionId']
                    )

            new_version = iam.create_policy_version(
                PolicyArn=policy_arn,
                PolicyDocument=json.dumps(updated_doc, indent=2),
                SetAsDefault=True,
            )

            logger.info('Successfully updated policy')
            logger.info(f'  New version: {new_version["PolicyVersion"]["VersionId"]}')
            logger.info(f'  Total resources now: {len(current_resources)}')

    except iam.exceptions.NoSuchEntityException:
        logger.info("\nPolicy doesn't exist, creating new policy...")

        policy_document = {
            'Version': '2012-10-17',
            'Statement': [
                {'Effect': 'Allow', 'Action': 'rds-db:connect', 'Resource': [new_resource_arn]}
            ],
        }

        try:
            policy_response = iam.create_policy(
                PolicyName=policy_name,
                PolicyDocument=json.dumps(policy_document, indent=2),
                Description=f'IAM authentication for Aurora MySQL user {db_user} across all clusters',
            )
            policy_arn = policy_response['Policy']['Arn']
            logger.info(f'Successfully created new policy: {policy_name}')
            logger.info(f'  Policy ARN: {policy_arn}')

        except iam.exceptions.EntityAlreadyExistsException:
            logger.info('Policy was just created by another process')

        except Exception as e:
            logger.error(f'\nError creating policy: {e}')
            raise

    except Exception as e:
        logger.error(f'\nError checking/updating policy: {e}')
        trace_msg = traceback.format_exc()
        logger.error(f'Traceback: {trace_msg}')
        raise

    try:
        if identity_type == 'user':
            attached_policies = iam.list_attached_user_policies(UserName=current_user)
            already_attached = any(
                p['PolicyArn'] == policy_arn for p in attached_policies['AttachedPolicies']
            )

            if already_attached:
                logger.info(f'\nPolicy already attached to user: {current_user}')
            else:
                iam.attach_user_policy(UserName=current_user, PolicyArn=policy_arn)
                logger.info(f'\nSuccessfully attached policy to user: {current_user}')

            logger.info(f'\nAttached policies for user {current_user}:')
            attached_policies = iam.list_attached_user_policies(UserName=current_user)
            for policy in attached_policies['AttachedPolicies']:
                marker = '  -> ' if policy['PolicyArn'] == policy_arn else '    '
                logger.info(f'{marker}{policy["PolicyName"]}')

        elif identity_type == 'role':
            logger.info(f'\n-> Attempting to attach policy to base role: {current_role}')

            try:
                attached_policies = iam.list_attached_role_policies(RoleName=current_role)
                already_attached = any(
                    p['PolicyArn'] == policy_arn for p in attached_policies['AttachedPolicies']
                )

                if already_attached:
                    logger.info(f'\nPolicy already attached to role: {current_role}')
                else:
                    iam.attach_role_policy(RoleName=current_role, PolicyArn=policy_arn)
                    logger.info(f'\nSuccessfully attached policy to role: {current_role}')
                    logger.warning(
                        f"All users/services assuming role '{current_role}' now have Aurora access"
                    )

                logger.info(f'\nAttached policies for role {current_role}:')
                attached_policies = iam.list_attached_role_policies(RoleName=current_role)
                for policy in attached_policies['AttachedPolicies']:
                    marker = '  -> ' if policy['PolicyArn'] == policy_arn else '    '
                    logger.info(f'{marker}{policy["PolicyName"]}')

            except iam.exceptions.AccessDeniedException:
                logger.error(f"\nAccess Denied: Cannot attach policy to role '{current_role}'")
                logger.error("   Your session does not have 'iam:AttachRolePolicy' permission")
                logger.info(f'\nPolicy created successfully: {policy_arn}')
                logger.info('   But could not be attached automatically.')
                logger.info('\nMANUAL STEPS REQUIRED:')
                logger.info('\n Option 1: Have an administrator attach the policy to the role')
                logger.info('   aws iam attach-role-policy \\')
                logger.info(f'     --role-name {current_role} \\')
                logger.info(f'     --policy-arn {policy_arn}')
                return policy_arn

            except iam.exceptions.NoSuchEntityException:
                logger.error(f"\nRole '{current_role}' not found")
                raise

        return policy_arn

    except iam.exceptions.NoSuchEntityException:
        entity_name = current_user if identity_type == 'user' else current_role
        entity_type = 'User' if identity_type == 'user' else 'Role'
        logger.error(f"\nError: {entity_type} '{entity_name}' not found")
        raise

    except iam.exceptions.LimitExceededException:
        entity_name = current_user if identity_type == 'user' else current_role
        entity_type = 'user' if identity_type == 'user' else 'role'
        logger.error(f"\nError: Managed policy limit exceeded for {entity_type} '{entity_name}'")
        logger.error('Maximum 10 managed policies can be attached to a user or role')
        raise

    except Exception as e:
        logger.error(f'\nError attaching policy: {e}')
        trace_msg = traceback.format_exc()
        logger.error(f'Traceback: {trace_msg}')
        raise


def internal_create_serverless_cluster(*args, **kwargs):
    """Deprecated alias for :func:`internal_create_aurora_cluster`.

    The function was renamed to reflect that it now supports both Serverless v2
    and provisioned cluster topologies via the ``cluster_type`` parameter.
    The original name is retained for backward compatibility and will be
    removed in a future release.
    """
    warnings.warn(
        'internal_create_serverless_cluster is deprecated; use '
        'internal_create_aurora_cluster instead. The old name will be removed '
        'in a future release.',
        DeprecationWarning,
        stacklevel=2,
    )
    return internal_create_aurora_cluster(*args, **kwargs)

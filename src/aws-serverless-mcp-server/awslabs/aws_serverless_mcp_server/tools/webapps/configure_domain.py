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

"""Configure domain tool for AWS Serverless MCP Server."""

from awslabs.aws_serverless_mcp_server.tools.common.base_tool import BaseTool
from awslabs.aws_serverless_mcp_server.utils.aws_client_helper import get_aws_client
from loguru import logger
from mcp.server.mcpserver import Context, MCPServer
from pydantic import Field
from typing import Any, Dict, List, Optional, Tuple


def _find_public_hosted_zone(
    hosted_zones: List[Dict[str, Any]], domain_name: str
) -> Optional[Dict[str, Any]]:
    """Return the most specific public hosted zone that contains the domain.

    A zone contains the domain when the domain is the zone's name or a subdomain of it, compared
    label by label and without case (DNS names are case-insensitive, and Route 53 returns zone
    names with a trailing dot). So example.com contains app.example.com but not
    app.notexample.com. When several zones contain the domain (example.com and
    dev.example.com for app.dev.example.com), the longest name wins, because that is the zone
    DNS resolvers are sent to. Private zones are skipped: Route 53 can't create an alias record
    for a CloudFront distribution in a private hosted zone.

    Args:
        hosted_zones: HostedZones entries from Route 53 list_hosted_zones
        domain_name: Domain name the record is for

    Returns:
        Optional[Dict]: The matching hosted zone, or None if no public zone contains the domain
    """
    domain = domain_name.rstrip('.').lower()
    best_zone = None
    best_zone_name = ''
    for zone in hosted_zones:
        if zone.get('Config', {}).get('PrivateZone'):
            continue
        zone_name = zone.get('Name', '').rstrip('.').lower()
        if not zone_name:
            continue
        if domain != zone_name and not domain.endswith(f'.{zone_name}'):
            continue
        if len(zone_name) > len(best_zone_name):
            best_zone = zone
            best_zone_name = zone_name
    return best_zone


class ConfigureDomainTool(BaseTool):
    """Implementation of the configure_domain tool for AWS Serverless MCP Server."""

    def __init__(self, mcp: MCPServer, allow_write: bool):
        """Initialize the ConfigureDomainTool with a MCPServer instance."""
        super().__init__(allow_write=allow_write)
        mcp.tool(name='configure_domain')(self.configure_domain)
        self.allow_write = allow_write

    async def configure_domain(
        self,
        ctx: Context,
        project_name: str = Field(description='Project name'),
        domain_name: str = Field(
            description="""Custom domain name to use for the CloudFront distribution . You must already own the domain name
            and have a Route 53 hosted zone in your account. This tool does not register domain names."""
        ),
        create_certificate: Optional[bool] = Field(
            default=True, description='Whether to create a ACM certificate'
        ),
        create_route53_record: Optional[bool] = Field(
            default=True,
            description="""Whether to create a Route 53 record. When set to True, this tool creates a DNS A record
                that points to the CloudFront distribution associated with this project""",
        ),
        region: Optional[str] = Field(
            default=None, description='AWS region to use (e.g., us-east-1)'
        ),
    ) -> Dict[str, Any]:
        """Configures a custom domain for a deployed web application on AWS Serverless.

        Before using this tool, you must already own the domain name and have a Route53 hosted zone in your account.
        This tool does not register domain names.
        This tool sets up Route 53 DNS records, ACM certificates, and CloudFront custom domain mappings as needed.
        Use this tool after deploying your web application to associate it with your own domain name.

        Returns:
            Dict: Domain configuration result
        """
        self.checkToolAccess()
        try:
            # Log status update
            logger.info(f'Starting domain configuration for {project_name}...')

            # Validate parameters
            if not project_name:
                raise ValueError('project_name is required')

            if not domain_name:
                raise ValueError('domain_name is required')

            # Initialize AWS clients
            acm_client = get_aws_client('acm', region)
            cloudfront_client = get_aws_client('cloudfront', region=region)
            route53_client = get_aws_client('route53', region)

            # Step 1: Create or find ACM certificate
            certificate_arn = None
            if create_certificate:
                logger.info(f'Creating ACM certificate for {domain_name}...')
                certificate_arn = await self._create_acm_certificate(acm_client, domain_name)

                logger.info('Waiting for certificate validation...')
                await self._wait_for_certificate_validation(acm_client, certificate_arn)
            else:
                logger.info(f'Finding existing certificate for {domain_name}...')
                certificate_arn = await self._find_existing_certificate(acm_client, domain_name)

            # Step 2: Update CloudFront distribution with the custom domain
            logger.info(f'Updating CloudFront distribution for {project_name}...')
            distribution_id, distribution_domain = await self._update_cloudfront_distribution(
                cloudfront_client, project_name, domain_name, certificate_arn
            )

            # Step 3: Create Route53 records if requested
            route53_records = None
            if create_route53_record:
                logger.info(f'Creating Route 53 records for {domain_name}...')
                route53_records = await self._create_route53_record(
                    route53_client, domain_name, distribution_domain
                )

            return {
                'success': True,
                'status': 'configured',
                'project_name': project_name,
                'domain_name': domain_name,
                'certificate': {'arn': certificate_arn, 'status': 'ISSUED'},
                'cloudfront_distribution': {
                    'id': distribution_id,
                    'domain': distribution_domain,
                },
                'route53_records': route53_records,
            }
        except Exception as error:
            logger.error(f'Domain configuration failed: {error}')
            return {'success': False, 'error': str(error)}

    async def _create_acm_certificate(self, acm_client, domain_name: str) -> str:
        """Create an ACM certificate for the domain.

        Args:
            acm_client: ACM boto3 client
            domain_name: Domain name for the certificate

        Returns:
            str: Certificate ARN
        """
        try:
            # Request a certificate using the SDK
            logger.info(f'Requesting certificate for {domain_name} using ACM SDK...')

            response = acm_client.request_certificate(
                DomainName=domain_name, ValidationMethod='DNS'
            )

            certificate_arn = response.get('CertificateArn')

            if not certificate_arn:
                raise Exception('Failed to create ACM certificate: No ARN returned')

            logger.info(f'Certificate requested with ARN: {certificate_arn}')
            return certificate_arn
        except Exception as error:
            raise Exception(f'Failed to create ACM certificate: {str(error)}')

    async def _wait_for_certificate_validation(self, acm_client, certificate_arn: str) -> None:
        """Wait for certificate validation.

        Args:
            acm_client: ACM boto3 client
            certificate_arn: Certificate ARN to wait for
        """
        try:
            logger.info('Waiting for certificate validation...')

            # Use boto3 waiter for certificate validation
            waiter = acm_client.get_waiter('certificate_validated')
            waiter.wait(
                CertificateArn=certificate_arn,
                WaiterConfig={
                    'Delay': 30,
                    'MaxAttempts': 30,  # 15 minutes total
                },
            )

            logger.info('Certificate validated successfully.')
        except Exception as error:
            raise Exception(f'Certificate validation failed: {str(error)}')

    async def _find_existing_certificate(self, acm_client, domain_name: str) -> str:
        """Find an existing certificate for the domain.

        Args:
            acm_client: ACM boto3 client
            domain_name: Domain name to find certificate for

        Returns:
            str: Certificate ARN
        """
        try:
            # List certificates using SDK
            logger.info('Listing certificates using ACM SDK...')

            response = acm_client.list_certificates()

            # Find a certificate for the domain
            certificate = None
            for cert in response.get('CertificateSummaryList', []):
                if cert.get('DomainName') == domain_name and cert.get('Status') == 'ISSUED':
                    certificate = cert
                    break

            if not certificate:
                raise Exception(f'No existing certificate found for {domain_name}')

            certificate_arn = certificate.get('CertificateArn')
            if not certificate_arn:
                raise Exception('Certificate found but ARN is missing')

            logger.info(f'Found existing certificate with ARN: {certificate_arn}')
            return certificate_arn
        except Exception as error:
            raise Exception(f'Failed to find existing certificate: {str(error)}')

    async def _update_cloudfront_distribution(
        self, cloudfront_client, project_name: str, domain_name: str, certificate_arn: str
    ) -> Tuple[str, str]:
        """Update CloudFront distribution with custom domain.

        Args:
            cloudfront_client: CloudFront boto3 client
            project_name: Project name
            domain_name: Custom domain name
            certificate_arn: ACM certificate ARN

        Returns:
            Tuple[str, str]: Distribution ID and the domain name CloudFront assigned to the
                distribution (for example d111111abcdef8.cloudfront.net)
        """
        try:
            # Step 1: Find the CloudFront distribution for the project using SDK
            logger.info(
                f'Finding CloudFront distribution for {project_name} using CloudFront SDK...'
            )

            response = cloudfront_client.list_distributions()

            # Find the distribution by looking for origins that match the project name
            distribution = None
            for dist in response.get('DistributionList', {}).get('Items', []):
                origins = dist.get('Origins', {}).get('Items', [])
                for origin in origins:
                    if f'{project_name}-bucket' in origin.get('DomainName', ''):
                        distribution = dist
                        break
                if distribution:
                    break

            if not distribution:
                raise Exception(f'No CloudFront distribution found for {project_name}')

            distribution_id = distribution['Id']
            distribution_domain = distribution['DomainName']
            logger.info(
                f'Found CloudFront distribution: {distribution_id} ({distribution_domain})'
            )

            # Step 2: Get the distribution config using SDK
            config_response = cloudfront_client.get_distribution_config(Id=distribution_id)
            etag = config_response['ETag']
            config = config_response['DistributionConfig']

            if not etag or not config:
                raise Exception('Failed to get distribution configuration')

            # Step 3: Update the distribution config
            aliases = config.get('Aliases', {'Quantity': 0, 'Items': []})
            current_items = aliases.get('Items', [])

            # Add the new domain if it's not already there
            if domain_name not in current_items:
                current_items.append(domain_name)

            config['Aliases'] = {'Quantity': len(current_items), 'Items': current_items}

            # Update the SSL certificate
            config['ViewerCertificate'] = {
                'ACMCertificateArn': certificate_arn,
                'SSLSupportMethod': 'sni-only',
                'MinimumProtocolVersion': 'TLSv1.2_2021',
            }

            # Step 4: Update the distribution using SDK
            logger.info('Updating CloudFront distribution with custom domain...')

            cloudfront_client.update_distribution(
                Id=distribution_id, DistributionConfig=config, IfMatch=etag
            )

            logger.info('CloudFront distribution updated successfully.')

            return distribution_id, distribution_domain
        except Exception as error:
            raise Exception(f'Failed to update CloudFront distribution: {str(error)}')

    async def _create_route53_record(
        self, route53_client, domain_name: str, distribution_domain: str
    ) -> List[Dict[str, Any]]:
        """Create Route53 records for the domain.

        Args:
            route53_client: Route53 boto3 client
            domain_name: Domain name
            distribution_domain: Domain name CloudFront assigned to the distribution

        Returns:
            List[Dict]: Created Route53 records
        """
        try:
            # Step 1: Find the hosted zone for the domain using SDK
            logger.info(f'Finding Route 53 hosted zone for {domain_name} using Route53 SDK...')

            zones_response = route53_client.list_hosted_zones()

            # Find the public hosted zone that matches the domain
            hosted_zone = _find_public_hosted_zone(
                zones_response.get('HostedZones', []), domain_name
            )

            if not hosted_zone or not hosted_zone.get('Id'):
                raise Exception(f'No public Route 53 hosted zone found for {domain_name}')

            hosted_zone_id = hosted_zone['Id'].replace('/hostedzone/', '')
            logger.info(f'Found Route 53 hosted zone: {hosted_zone_id}')

            # Step 2: Create the record set using SDK
            changes = [
                {
                    'Action': 'UPSERT',
                    'ResourceRecordSet': {
                        'Name': domain_name,
                        'Type': 'A',
                        'AliasTarget': {
                            'HostedZoneId': 'Z2FDTNDATAQYW2',  # CloudFront's hosted zone ID
                            'DNSName': distribution_domain,
                            'EvaluateTargetHealth': False,
                        },
                    },
                }
            ]

            logger.info(f'Creating Route 53 record for {domain_name}...')

            route53_client.change_resource_record_sets(
                HostedZoneId=hosted_zone_id, ChangeBatch={'Changes': changes}
            )

            logger.info('Route 53 record created successfully.')

            return [
                {
                    'name': domain_name,
                    'type': 'A',
                    'alias': True,
                    'target': distribution_domain,
                }
            ]
        except Exception as error:
            raise Exception(f'Failed to create Route 53 records: {str(error)}')

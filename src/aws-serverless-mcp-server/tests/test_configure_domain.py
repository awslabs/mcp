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
"""Tests for the configure_domain module."""

import pytest
from awslabs.aws_serverless_mcp_server.tools.webapps.configure_domain import (
    ConfigureDomainTool,
    _find_public_hosted_zone,
)
from unittest.mock import AsyncMock, MagicMock, patch


class TestConfigureDomain:
    """Tests for the configure_domain function."""

    @pytest.mark.asyncio
    async def test_configure_domain_with_existing_certificate_and_route53(self):
        """Test configuring a domain with existing certificate and Route53 record creation."""
        # Mock boto3 session and clients
        mock_session = MagicMock()
        mock_acm_client = MagicMock()
        mock_cloudfront_client = MagicMock()
        mock_route53_client = MagicMock()

        mock_session.client.side_effect = lambda service, *args, **kwargs: {
            'acm': mock_acm_client,
            'cloudfront': mock_cloudfront_client,
            'route53': mock_route53_client,
        }[service]

        # Mock ACM list_certificates response
        mock_acm_client.list_certificates.return_value = {
            'CertificateSummaryList': [
                {
                    'CertificateArn': 'arn:aws:acm:us-east-1:000000000000:certificate/EXAMPLE-CERT-ID-1',
                    'DomainName': 'test.example.com',
                    'Status': 'ISSUED',
                }
            ]
        }

        # Mock CloudFront list_distributions response
        mock_cloudfront_client.list_distributions.return_value = {
            'DistributionList': {
                'Items': [
                    {
                        'Id': 'ABCDEF12345',  # pragma: allowlist secret
                        'ARN': 'arn:aws:cloudfront::000000000000:distribution/ABCDEF12345',
                        'Status': 'Deployed',
                        'DomainName': 'd1234abcdef.cloudfront.net',
                        'Origins': {
                            'Quantity': 1,
                            'Items': [
                                {
                                    'Id': 'S3Origin',
                                    'DomainName': 'test-project-bucket.s3.amazonaws.com',
                                    'S3OriginConfig': {'OriginAccessIdentity': ''},
                                }
                            ],
                        },
                    }
                ],
                'Quantity': 1,
            }
        }

        # Mock CloudFront get_distribution_config response
        mock_cloudfront_client.get_distribution_config.return_value = {
            'ETag': 'ETAGVALUE',
            'DistributionConfig': {
                'CallerReference': 'test-reference',
                'Origins': {
                    'Quantity': 1,
                    'Items': [
                        {
                            'Id': 'S3Origin',
                            'DomainName': 'test-project-bucket.s3.amazonaws.com',
                            'S3OriginConfig': {'OriginAccessIdentity': ''},
                        }
                    ],
                },
                'DefaultCacheBehavior': {
                    'TargetOriginId': 'S3Origin',
                    'ViewerProtocolPolicy': 'redirect-to-https',
                    'AllowedMethods': {'Quantity': 2, 'Items': ['GET', 'HEAD']},
                },
                'Comment': 'Test distribution',
                'Enabled': True,
            },
        }

        # Mock CloudFront update_distribution response
        mock_cloudfront_client.update_distribution.return_value = {
            'Distribution': {
                'Id': 'ABCDEF12345',  # pragma: allowlist secret
                'ARN': 'arn:aws:cloudfront::000000000000:distribution/ABCDEF12345',
                'Status': 'InProgress',
                'LastModifiedTime': '2023-05-21T12:00:00Z',
                'DomainName': 'd1234abcdef.cloudfront.net',
                'DistributionConfig': {
                    'CallerReference': 'test-reference',
                    'Aliases': {'Quantity': 1, 'Items': ['test.example.com']},
                    'ViewerCertificate': {
                        'ACMCertificateArn': 'arn:aws:acm:us-east-1:000000000000:certificate/EXAMPLE-CERT-ID-1',
                        'SSLSupportMethod': 'sni-only',
                        'MinimumProtocolVersion': 'TLSv1.2_2021',
                    },
                },
            }
        }

        # Mock Route53 list_hosted_zones response
        mock_route53_client.list_hosted_zones.return_value = {
            'HostedZones': [
                {
                    'Id': '/hostedzone/Z1234567890ABCDEFGHIJ',  # pragma: allowlist secret
                    'Name': 'example.com.',
                    'CallerReference': '1234567890',
                    'Config': {'PrivateZone': False},
                    'ResourceRecordSetCount': 10,
                }
            ]
        }

        # Mock Route53 change_resource_record_sets response
        mock_route53_client.change_resource_record_sets.return_value = {
            'ChangeInfo': {
                'Id': '/change/C1234567890ABCDEFGHIJ',  # pragma: allowlist secret
                'Status': 'PENDING',
                'SubmittedAt': '2023-05-21T12:00:00Z',
            }
        }

        with patch('boto3.Session', return_value=mock_session):
            # Call the function
            result = await ConfigureDomainTool(MagicMock(), True).configure_domain(
                AsyncMock(),
                project_name='test-project',
                domain_name='test.example.com',
                create_certificate=False,
                create_route53_record=True,
                region='us-east-1',
            )

            # Verify the result
            assert result['success'] is True
            assert result['status'] == 'configured'
            assert result['project_name'] == 'test-project'
            assert result['domain_name'] == 'test.example.com'
            assert (
                result['certificate']['arn']
                == 'arn:aws:acm:us-east-1:000000000000:certificate/EXAMPLE-CERT-ID-1'
            )
            assert result['certificate']['status'] == 'ISSUED'
            assert (
                result['cloudfront_distribution']['id']
                == 'ABCDEF12345'  # pragma: allowlist secret
            )
            assert result['cloudfront_distribution']['domain'] == 'd1234abcdef.cloudfront.net'
            assert result['route53_records'] is not None
            assert len(result['route53_records']) == 1
            assert result['route53_records'][0]['name'] == 'test.example.com'
            assert result['route53_records'][0]['type'] == 'A'
            assert result['route53_records'][0]['alias'] is True
            assert result['route53_records'][0]['target'] == 'd1234abcdef.cloudfront.net'

            # Verify ACM client was called with the correct parameters
            mock_acm_client.list_certificates.assert_called_once()

            # Verify CloudFront client was called with the correct parameters
            mock_cloudfront_client.list_distributions.assert_called_once()
            mock_cloudfront_client.get_distribution_config.assert_called_once_with(
                Id='ABCDEF12345'  # pragma: allowlist secret
            )

            mock_cloudfront_client.update_distribution.assert_called_once()
            args, kwargs = mock_cloudfront_client.update_distribution.call_args
            assert kwargs['Id'] == 'ABCDEF12345'  # pragma: allowlist secret
            assert kwargs['IfMatch'] == 'ETAGVALUE'
            assert kwargs['DistributionConfig']['Aliases']['Quantity'] == 1
            assert kwargs['DistributionConfig']['Aliases']['Items'] == ['test.example.com']
            assert (
                kwargs['DistributionConfig']['ViewerCertificate']['ACMCertificateArn']
                == 'arn:aws:acm:us-east-1:000000000000:certificate/EXAMPLE-CERT-ID-1'
            )

            # Verify Route53 client was called with the correct parameters
            mock_route53_client.list_hosted_zones.assert_called_once()
            mock_route53_client.change_resource_record_sets.assert_called_once()
            args, kwargs = mock_route53_client.change_resource_record_sets.call_args
            assert kwargs['HostedZoneId'] == 'Z1234567890ABCDEFGHIJ'
            assert kwargs['ChangeBatch']['Changes'][0]['Action'] == 'UPSERT'
            assert (
                kwargs['ChangeBatch']['Changes'][0]['ResourceRecordSet']['Name']
                == 'test.example.com'
            )
            assert kwargs['ChangeBatch']['Changes'][0]['ResourceRecordSet']['Type'] == 'A'
            assert (
                kwargs['ChangeBatch']['Changes'][0]['ResourceRecordSet']['AliasTarget']['DNSName']
                == 'd1234abcdef.cloudfront.net'
            )

    @pytest.mark.asyncio
    async def test_configure_domain_with_new_certificate(self):
        """Test configuring a domain with new certificate creation."""
        # Mock boto3 session and clients
        mock_session = MagicMock()
        mock_acm_client = MagicMock()
        mock_cloudfront_client = MagicMock()
        mock_route53_client = MagicMock()

        mock_session.client.side_effect = lambda service, *args, **kwargs: {
            'acm': mock_acm_client,
            'cloudfront': mock_cloudfront_client,
            'route53': mock_route53_client,
        }[service]

        # Mock ACM request_certificate response
        mock_acm_client.request_certificate.return_value = {
            'CertificateArn': 'arn:aws:acm:us-east-1:000000000000:certificate/EXAMPLE-CERT-ID-1'
        }

        # Mock ACM waiter
        mock_waiter = MagicMock()
        mock_acm_client.get_waiter.return_value = mock_waiter

        # Mock CloudFront list_distributions response
        mock_cloudfront_client.list_distributions.return_value = {
            'DistributionList': {
                'Items': [
                    {
                        'Id': 'ABCDEF12345',  # pragma: allowlist secret
                        'ARN': 'arn:aws:cloudfront::000000000000:distribution/ABCDEF12345',
                        'Status': 'Deployed',
                        'DomainName': 'd1234abcdef.cloudfront.net',
                        'Origins': {
                            'Quantity': 1,
                            'Items': [
                                {
                                    'Id': 'S3Origin',
                                    'DomainName': 'test-project-bucket.s3.amazonaws.com',
                                    'S3OriginConfig': {'OriginAccessIdentity': ''},
                                }
                            ],
                        },
                    }
                ],
                'Quantity': 1,
            }
        }

        # Mock CloudFront get_distribution_config response
        mock_cloudfront_client.get_distribution_config.return_value = {
            'ETag': 'ETAGVALUE',
            'DistributionConfig': {
                'CallerReference': 'test-reference',
                'Origins': {
                    'Quantity': 1,
                    'Items': [
                        {
                            'Id': 'S3Origin',
                            'DomainName': 'test-project-bucket.s3.amazonaws.com',
                            'S3OriginConfig': {'OriginAccessIdentity': ''},
                        }
                    ],
                },
                'DefaultCacheBehavior': {
                    'TargetOriginId': 'S3Origin',
                    'ViewerProtocolPolicy': 'redirect-to-https',
                    'AllowedMethods': {'Quantity': 2, 'Items': ['GET', 'HEAD']},
                },
                'Comment': 'Test distribution',
                'Enabled': True,
            },
        }

        # Mock CloudFront update_distribution response
        mock_cloudfront_client.update_distribution.return_value = {
            'Distribution': {
                'Id': 'ABCDEF12345',  # pragma: allowlist secret
                'ARN': 'arn:aws:cloudfront::000000000000:distribution/ABCDEF12345',
                'Status': 'InProgress',
                'LastModifiedTime': '2023-05-21T12:00:00Z',
                'DomainName': 'd1234abcdef.cloudfront.net',
                'DistributionConfig': {
                    'CallerReference': 'test-reference',
                    'Aliases': {'Quantity': 1, 'Items': ['test.example.com']},
                    'ViewerCertificate': {
                        'ACMCertificateArn': 'arn:aws:acm:us-east-1:000000000000:certificate/EXAMPLE-CERT-ID-1',
                        'SSLSupportMethod': 'sni-only',
                        'MinimumProtocolVersion': 'TLSv1.2_2021',
                    },
                },
            }
        }

        with patch('boto3.Session', return_value=mock_session):
            # Call the function
            result = await ConfigureDomainTool(MagicMock(), True).configure_domain(
                AsyncMock(),
                project_name='test-project',
                domain_name='test.example.com',
                create_certificate=True,
                create_route53_record=False,
                region='us-east-1',
            )

            # Verify the result
            assert result['success'] is True
            assert result['status'] == 'configured'
            assert result['project_name'] == 'test-project'
            assert result['domain_name'] == 'test.example.com'
            assert (
                result['certificate']['arn']
                == 'arn:aws:acm:us-east-1:000000000000:certificate/EXAMPLE-CERT-ID-1'
            )
            assert result['certificate']['status'] == 'ISSUED'
            assert (
                result['cloudfront_distribution']['id']
                == 'ABCDEF12345'  # pragma: allowlist secret
            )  # pragma: allowlist secret
            assert result['cloudfront_distribution']['domain'] == 'd1234abcdef.cloudfront.net'
            assert result['route53_records'] is None

            # Verify ACM client was called with the correct parameters
            mock_acm_client.request_certificate.assert_called_once_with(
                DomainName='test.example.com', ValidationMethod='DNS'
            )
            mock_acm_client.get_waiter.assert_called_once_with('certificate_validated')
            mock_waiter.wait.assert_called_once()

            # Verify CloudFront client was called with the correct parameters
            mock_cloudfront_client.list_distributions.assert_called_once()
            mock_cloudfront_client.get_distribution_config.assert_called_once_with(
                Id='ABCDEF12345'  # pragma: allowlist secret
            )

            mock_cloudfront_client.update_distribution.assert_called_once()
            args, kwargs = mock_cloudfront_client.update_distribution.call_args
            assert kwargs['Id'] == 'ABCDEF12345'  # pragma: allowlist secret
            assert kwargs['IfMatch'] == 'ETAGVALUE'
            assert kwargs['DistributionConfig']['Aliases']['Quantity'] == 1
            assert kwargs['DistributionConfig']['Aliases']['Items'] == ['test.example.com']
            assert (
                kwargs['DistributionConfig']['ViewerCertificate']['ACMCertificateArn']
                == 'arn:aws:acm:us-east-1:000000000000:certificate/EXAMPLE-CERT-ID-1'
            )

            # Verify Route53 client was not called
            mock_route53_client.change_resource_record_sets.assert_not_called()

    @pytest.mark.asyncio
    async def test_configure_domain_cloudfront_error(self):
        """Test configuring a domain with CloudFront error."""
        # Mock boto3 session and clients
        mock_session = MagicMock()
        mock_acm_client = MagicMock()
        mock_cloudfront_client = MagicMock()

        mock_session.client.side_effect = lambda service, *args, **kwargs: {
            'acm': mock_acm_client,
            'cloudfront': mock_cloudfront_client,
            'route53': MagicMock(),
        }[service]

        # Mock ACM list_certificates response
        mock_acm_client.list_certificates.return_value = {
            'CertificateSummaryList': [
                {
                    'CertificateArn': 'arn:aws:acm:us-east-1:000000000000:certificate/EXAMPLE-CERT-ID-1',
                    'DomainName': 'test.example.com',
                    'Status': 'ISSUED',
                }
            ]
        }

        # Mock CloudFront list_distributions to raise an exception
        error_message = 'The specified distribution does not exist'
        mock_cloudfront_client.list_distributions.side_effect = Exception(error_message)

        with patch('boto3.Session', return_value=mock_session):
            # Call the func
            # tion
            result = await ConfigureDomainTool(MagicMock(), True).configure_domain(
                AsyncMock(),
                project_name='test-project',
                domain_name='test.example.com',
                create_certificate=False,
                create_route53_record=False,
                region='us-east-1',
            )

            # Verify the result
            assert result['success'] is False
            assert error_message in result['error']

    @pytest.mark.asyncio
    async def test_configure_domain_allow_write_false(self):
        """Test configure_domain with allow_write=False."""
        # Initialize the tool with allow_write=False
        tool = ConfigureDomainTool(MagicMock(), allow_write=False)

        # Call the method and expect an exception
        with pytest.raises(Exception) as excinfo:
            await tool.configure_domain(
                AsyncMock(),
                project_name='test-project',
                domain_name='test.example.com',
                create_certificate=True,
                create_route53_record=True,
                region='us-east-1',
            )

        # Verify the exception message
        assert 'Write operations are not allowed' in str(excinfo.value)
        assert 'Set --allow-write flag to true to enable write operations' in str(excinfo.value)


def _zone(zone_id, name, private=False):
    """Build a HostedZones entry as Route 53 list_hosted_zones returns it."""
    return {
        'Id': f'/hostedzone/{zone_id}',
        'Name': name,
        'CallerReference': f'ref-{zone_id}',
        'Config': {'PrivateZone': private},
        'ResourceRecordSetCount': 2,
    }


async def _configure_domain_with_zones(domain_name, hosted_zones):
    """Run configure_domain with an existing certificate and the given hosted zones.

    Returns the tool result and the mocked Route 53 client.
    """
    mock_session = MagicMock()
    mock_acm_client = MagicMock()
    mock_cloudfront_client = MagicMock()
    mock_route53_client = MagicMock()
    mock_session.client.side_effect = lambda service, *args, **kwargs: {
        'acm': mock_acm_client,
        'cloudfront': mock_cloudfront_client,
        'route53': mock_route53_client,
    }[service]

    mock_acm_client.list_certificates.return_value = {
        'CertificateSummaryList': [
            {
                'CertificateArn': 'arn:aws:acm:us-east-1:000000000000:certificate/EXAMPLE-CERT-ID-2',
                'DomainName': domain_name,
                'Status': 'ISSUED',
            }
        ]
    }
    # A real distribution ID (E...) differs from the domain name CloudFront assigns (d....).
    mock_cloudfront_client.list_distributions.return_value = {
        'DistributionList': {
            'Items': [
                {
                    'Id': 'E2QWRUHAPOMQZL',
                    'DomainName': 'd111111abcdef8.cloudfront.net',
                    'Origins': {
                        'Quantity': 1,
                        'Items': [{'Id': 'S3Origin', 'DomainName': 'web-bucket.s3.amazonaws.com'}],
                    },
                }
            ],
            'Quantity': 1,
        }
    }
    mock_cloudfront_client.get_distribution_config.return_value = {
        'ETag': 'ETAG2',
        'DistributionConfig': {'CallerReference': 'ref', 'Enabled': True},
    }
    mock_route53_client.list_hosted_zones.return_value = {'HostedZones': hosted_zones}

    with patch('boto3.Session', return_value=mock_session):
        result = await ConfigureDomainTool(MagicMock(), True).configure_domain(
            AsyncMock(),
            project_name='web',
            domain_name=domain_name,
            create_certificate=False,
            create_route53_record=True,
            region='us-east-1',
        )
    return result, mock_route53_client


class TestConfigureDomainRoute53Record:
    """Tests for the Route 53 alias record that configure_domain creates."""

    @pytest.mark.asyncio
    async def test_alias_targets_the_distribution_domain_name(self):
        """The alias points at the domain CloudFront assigned, not at <distribution ID>.cloudfront.net."""
        result, route53 = await _configure_domain_with_zones(
            'app.example.com', [_zone('ZPUBLIC', 'example.com.')]
        )

        assert result['success'] is True
        record_set = route53.change_resource_record_sets.call_args.kwargs['ChangeBatch'][
            'Changes'
        ][0]['ResourceRecordSet']
        assert record_set['AliasTarget']['DNSName'] == 'd111111abcdef8.cloudfront.net'
        assert record_set['AliasTarget']['HostedZoneId'] == 'Z2FDTNDATAQYW2'
        assert result['cloudfront_distribution'] == {
            'id': 'E2QWRUHAPOMQZL',
            'domain': 'd111111abcdef8.cloudfront.net',
        }
        assert result['route53_records'][0]['target'] == 'd111111abcdef8.cloudfront.net'

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'domain_name, hosted_zones, expected_zone_id',
        [
            # example.com is listed first, but app.notexample.com is not inside it.
            (
                'app.notexample.com',
                [_zone('ZEXAMPLE', 'example.com.'), _zone('ZNOTEXAMPLE', 'notexample.com.')],
                'ZNOTEXAMPLE',
            ),
            # The delegated subdomain zone wins over its parent, whatever the list order.
            (
                'app.dev.example.com',
                [_zone('ZPARENT', 'example.com.'), _zone('ZDEV', 'dev.example.com.')],
                'ZDEV',
            ),
            # Split-horizon DNS: a private zone with the same name is skipped.
            (
                'app.example.com',
                [
                    _zone('ZPRIVATE', 'example.com.', private=True),
                    _zone('ZPUBLIC', 'example.com.'),
                ],
                'ZPUBLIC',
            ),
            # DNS names are case-insensitive.
            ('App.Example.COM', [_zone('ZPUBLIC', 'example.com.')], 'ZPUBLIC'),
        ],
    )
    async def test_record_goes_into_the_zone_that_serves_the_domain(
        self, domain_name, hosted_zones, expected_zone_id
    ):
        """The record is written to the most specific public zone that contains the domain."""
        result, route53 = await _configure_domain_with_zones(domain_name, hosted_zones)

        assert result['success'] is True
        route53.change_resource_record_sets.assert_called_once()
        assert (
            route53.change_resource_record_sets.call_args.kwargs['HostedZoneId']
            == expected_zone_id
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'hosted_zones',
        [
            [_zone('ZPRIVATE', 'example.com.', private=True)],
            [_zone('ZOTHER', 'ample.com.')],
            [],
        ],
    )
    async def test_no_public_zone_for_the_domain_is_an_error(self, hosted_zones):
        """With no public zone that contains the domain, no record is written anywhere."""
        result, route53 = await _configure_domain_with_zones('app.example.com', hosted_zones)

        assert result['success'] is False
        assert 'No public Route 53 hosted zone found for app.example.com' in result['error']
        route53.change_resource_record_sets.assert_not_called()


class TestFindPublicHostedZone:
    """Tests for _find_public_hosted_zone."""

    def test_apex_domain_matches_its_own_zone(self):
        """A record at the zone apex (example.com in example.com.) matches."""
        zone = _zone('ZPUBLIC', 'example.com.')
        assert _find_public_hosted_zone([zone], 'example.com') is zone

    def test_trailing_dot_on_the_domain_is_ignored(self):
        """A fully qualified domain name with a trailing dot matches too."""
        zone = _zone('ZPUBLIC', 'example.com.')
        assert _find_public_hosted_zone([zone], 'app.example.com.') is zone

    def test_zone_without_config_is_treated_as_public(self):
        """An entry without Config is not skipped."""
        zone = {'Id': '/hostedzone/ZPUBLIC', 'Name': 'example.com.'}
        assert _find_public_hosted_zone([zone], 'app.example.com') is zone

    def test_zone_without_name_is_skipped(self):
        """An entry without a name never matches."""
        assert _find_public_hosted_zone([{'Id': '/hostedzone/Z1'}], 'app.example.com') is None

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
"""Tests for validating and quoting values rendered into deployment templates and samconfig.toml."""

import pytest
import sys
import yaml
from awslabs.aws_serverless_mcp_server.models import (
    BackendConfiguration,
    DeployWebAppRequest,
    FrontendConfiguration,
)
from awslabs.aws_serverless_mcp_server.template.renderer import (
    render_template,
    yaml_safe_finalize,
)
from awslabs.aws_serverless_mcp_server.tools.webapps.utils.deploy_service import (
    build_and_deploy_application,
)
from pydantic import ValidationError
from unittest.mock import AsyncMock, patch


# A multi-line value that would add a top-level resource if written into the template unquoted.
MULTILINE_VALUE = """bootstrap
  ExtraResource:
    Type: AWS::SNS::Topic"""


class _CfnLoader(yaml.SafeLoader):
    """SafeLoader that tolerates CloudFormation intrinsic tags such as !Ref and !Sub."""


def _construct_cfn_tag(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


_CfnLoader.add_multi_constructor('!', _construct_cfn_tag)


def _backend(**overrides) -> dict:
    config = {
        'built_artifacts_path': '/path/to/artifacts',
        'runtime': 'nodejs22.x',
        'startup_script': 'bootstrap',
        'port': 8080,
    }
    config.update(overrides)
    return config


def _frontend(**overrides) -> dict:
    config = {'built_assets_path': '/path/to/assets'}
    config.update(overrides)
    return config


def _request(**overrides) -> dict:
    request = {
        'deployment_type': 'backend',
        'project_name': 'my-app',
        'project_root': '/path/to/project',
        'region': 'us-east-1',
        'backend_configuration': _backend(),
    }
    request.update(overrides)
    return request


class TestInputValidation:
    """Inputs that reach the template, samconfig.toml, or file paths are validated."""

    def test_multiline_value_is_rejected(self):
        """A multi-line value is rejected at the input boundary."""
        with pytest.raises(ValidationError):
            DeployWebAppRequest(
                **_request(backend_configuration=_backend(startup_script=MULTILINE_VALUE))
            )

    @pytest.mark.parametrize(
        'field',
        ['startup_script', 'built_artifacts_path', 'entry_point', 'runtime', 'stage', 'framework'],
    )
    def test_backend_fields_reject_line_breaks(self, field):
        """Every backend string field that reaches the template rejects line breaks."""
        with pytest.raises(ValidationError):
            BackendConfiguration(**_backend(**{field: 'value\n  Extra: true'}))

    @pytest.mark.parametrize(
        'field', ['index_document', 'error_document', 'custom_domain', 'certificate_arn']
    )
    def test_frontend_fields_reject_line_breaks(self, field):
        """Every frontend string field that reaches the template rejects line breaks."""
        with pytest.raises(ValidationError):
            FrontendConfiguration(**_frontend(**{field: 'value\n  Extra: true'}))

    def test_index_document_rejects_quote(self):
        """index_document is embedded in CloudFront Function JavaScript inside quotes."""
        with pytest.raises(ValidationError):
            FrontendConfiguration(**_frontend(index_document="index'.html"))

    @pytest.mark.parametrize(
        'project_name',
        ['../other', 'a/b', 'app"\nother = "x', 'my app', ''],
    )
    def test_project_name_rejects_unsafe_values(self, project_name):
        """project_name reaches the template description and samconfig.toml."""
        with pytest.raises(ValidationError):
            DeployWebAppRequest(**_request(project_name=project_name))

    @pytest.mark.parametrize('region', ['us-east-1"\nother = "x', 'not a region', '../x'])
    def test_region_rejects_unsafe_values(self, region):
        """Region is written into samconfig.toml."""
        with pytest.raises(ValidationError):
            DeployWebAppRequest(**_request(region=region))

    def test_environment_variable_name_rejects_unsafe_values(self):
        """Environment variable names are interpolated as YAML keys."""
        with pytest.raises(ValidationError):
            BackendConfiguration(**_backend(environment={'A: b\n  Extra': 'x'}))

    @pytest.mark.parametrize('name', ['PORT', 'AWS_LAMBDA_EXEC_WRAPPER'])
    def test_environment_rejects_template_reserved_names(self, name):
        """Names the template sets itself would produce a duplicate YAML key."""
        with pytest.raises(ValidationError, match='set by the deployment template'):
            BackendConfiguration(**_backend(environment={name: 'x'}))

    def test_table_name_is_reserved_only_with_database(self):
        """TABLE_NAME is only set by the template when a database is configured."""
        BackendConfiguration(**_backend(environment={'TABLE_NAME': 'existing-table'}))
        with pytest.raises(ValidationError, match='set by the deployment template'):
            BackendConfiguration(
                **_backend(
                    environment={'TABLE_NAME': 'x'},
                    database_configuration={'table_name': 'my-table'},
                )
            )

    @pytest.mark.parametrize(
        'path',
        [
            'C:\\Program Files (x86)\\app\\dist',
            '/Users/me/Projects (work)/dist',
            "/path/it's,here #1/100%/dist",
            '/path/a: b/dist',
            '/Users/张三/project/dist',
        ],
    )
    def test_paths_accept_printable_characters(self, path):
        """Paths are rendered as quoted strings, so any printable characters are allowed."""
        config = BackendConfiguration(**_backend(built_artifacts_path=path, entry_point=path))
        assert config.built_artifacts_path == path

    def test_typical_request_is_accepted(self):
        """Realistic inputs remain valid."""
        request = DeployWebAppRequest(
            **_request(
                deployment_type='fullstack',
                region='eu-west-1',
                backend_configuration=_backend(
                    built_artifacts_path='/Users/dev/my project/dist',
                    runtime='python3.13',
                    startup_script='run.sh',
                    framework='express',
                    stage='dev',
                    environment={'DATABASE_URL': 'postgres://u:p@host/db?x=1#frag'},
                ),
                frontend_configuration=_frontend(
                    framework='react',
                    index_document='app/index.html',
                    custom_domain='www.example.com',
                    certificate_arn='arn:aws:acm:us-east-1:000000000000:certificate/abc-123',
                ),
            )
        )
        assert request.project_name == 'my-app'


class TestRenderedTemplate:
    """Rendering guards every interpolation, independent of input validation."""

    @pytest.mark.parametrize(
        'value',
        ['a\nb', 'a\rb', 'a\x85b', 'a\u2028b', 'a\u2029b', 'a\x00b', 'a\x1bb', 'a\tb'],
    )
    def test_finalize_rejects_non_printable(self, value):
        """Every YAML line break and other control characters are rejected."""
        with pytest.raises(ValueError, match='non-printable character'):
            yaml_safe_finalize(value)

    @pytest.mark.parametrize('value', ['bootstrap', '/Users/张三/dist', 'a b: c', 512, None])
    def test_finalize_passes_printable_values(self, value):
        """Printable strings and non-string values are returned unchanged."""
        assert yaml_safe_finalize(value) == value

    @staticmethod
    def _unvalidated_request(**backend_overrides) -> DeployWebAppRequest:
        """Build a request that skips model validation, to exercise the renderer alone."""
        backend = BackendConfiguration.model_construct(
            **{**BackendConfiguration(**_backend()).model_dump(), **backend_overrides}
        )
        return DeployWebAppRequest.model_construct(
            **{**DeployWebAppRequest(**_request()).model_dump(), 'backend_configuration': backend}
        )

    @pytest.mark.asyncio
    async def test_renderer_rejects_unvalidated_multiline_value(self):
        """A multi-line value in an unquoted field that bypasses validation is rejected at render time."""
        request = self._unvalidated_request(runtime=MULTILINE_VALUE)
        with pytest.raises(Exception, match='non-printable character'):
            await render_template(request)

    @pytest.mark.asyncio
    async def test_quoted_handler_keeps_unvalidated_multiline_value(self):
        """A multi-line value in Handler stays a single string even without validation."""
        request = self._unvalidated_request(startup_script=MULTILINE_VALUE)
        rendered = yaml.load(await render_template(request), Loader=_CfnLoader)  # nosec B506
        assert set(rendered['Resources']) == {'ApiGateway', 'ApiFunction'}
        assert rendered['Resources']['ApiFunction']['Properties']['Handler'] == MULTILINE_VALUE

    @pytest.mark.parametrize(
        'path',
        [
            'C:\\Program Files (x86)\\app\\dist',
            "/path/it's,here #1/100%/dist",
            '/path/a: b/dist',
            '/Users/张三/project/dist',
        ],
    )
    @pytest.mark.asyncio
    async def test_paths_render_exact_values(self, path):
        """CodeUri and Handler keep their exact value, including YAML-significant characters."""
        request = DeployWebAppRequest(
            **_request(
                backend_configuration=_backend(
                    built_artifacts_path=path, startup_script='run (1).sh'
                )
            )
        )
        rendered = yaml.load(await render_template(request), Loader=_CfnLoader)  # nosec B506
        properties = rendered['Resources']['ApiFunction']['Properties']
        assert properties['CodeUri'] == path
        assert properties['Handler'] == 'run (1).sh'

    @pytest.mark.parametrize(
        'database_configuration',
        [
            {'table_name': 'tbl\n  Extra: true'},
            {'table_name': 'tbl', 'attribute_definitions': [{'name': 'id\n  X: y', 'type': 'S'}]},
            {'table_name': 'tbl', 'key_schema': [{'name': 'id', 'type': 'HASH\n  X: y'}]},
        ],
    )
    @pytest.mark.asyncio
    async def test_renderer_rejects_database_configuration_line_breaks(
        self, database_configuration
    ):
        """Database configuration values are not validated as a model; the renderer rejects them."""
        request = DeployWebAppRequest(
            **_request(
                backend_configuration=_backend(database_configuration=database_configuration)
            )
        )
        with pytest.raises(Exception, match='non-printable character'):
            await render_template(request)

    @pytest.mark.asyncio
    async def test_environment_values_are_quoted(self):
        """Environment values with YAML-significant characters keep their exact value."""
        values = {
            'URL': 'postgres://u:p@host/db?x=1#frag',
            'JSON': '{"a": [1, 2]}',
            'QUOTE': 'it\'s "quoted"',
            'NUMERIC': '0123',
        }
        request = DeployWebAppRequest(
            **_request(backend_configuration=_backend(environment=values))
        )
        rendered = yaml.load(await render_template(request), Loader=_CfnLoader)  # nosec B506
        variables = rendered['Resources']['ApiFunction']['Properties']['Environment']['Variables']
        for key, value in values.items():
            assert variables[key] == value

    @pytest.mark.asyncio
    async def test_backend_template_with_database_renders(self):
        """The typed database configuration renders the expected resources only."""
        request = DeployWebAppRequest(
            **_request(
                backend_configuration=_backend(
                    database_configuration={
                        'table_name': 'my-table',
                        'attribute_definitions': [{'name': 'id', 'type': 'S'}],
                        'key_schema': [{'name': 'id', 'type': 'HASH'}],
                    }
                )
            )
        )
        rendered = yaml.load(await render_template(request), Loader=_CfnLoader)  # nosec B506
        assert set(rendered['Resources']) == {'ApiGateway', 'ApiFunction', 'ApiDatabaseTable'}
        table = rendered['Resources']['ApiDatabaseTable']['Properties']
        assert table['TableName'] == 'my-table'
        assert table['KeySchema'] == [{'AttributeName': 'id', 'KeyType': 'HASH'}]


class TestSamConfig:
    """samconfig.toml values cannot break out of their assignment."""

    @pytest.mark.asyncio
    async def test_samconfig_is_valid_toml(self, tmp_path):
        """The generated samconfig.toml parses and contains exactly the expected values."""
        request = DeployWebAppRequest(**_request(project_root=str(tmp_path)))
        module = 'awslabs.aws_serverless_mcp_server.tools.webapps.utils.deploy_service'
        with (
            patch(f'{module}.run_command', new=AsyncMock(return_value=(b'', b''))),
            patch(f'{module}.get_stack_outputs', new=AsyncMock(return_value={})),
        ):
            await build_and_deploy_application(str(tmp_path), request)

        content = (tmp_path / 'samconfig.toml').read_text()
        if sys.version_info >= (3, 11):
            import tomllib

            params = tomllib.loads(content)['default']['deploy']['parameters']
            assert params == {
                'stack_name': 'my-app',
                'resolve_s3': True,
                'confirm_changeset': False,
                'capabilities': 'CAPABILITY_IAM',
                'region': 'us-east-1',
            }
        else:
            assert 'stack_name = "my-app"' in content

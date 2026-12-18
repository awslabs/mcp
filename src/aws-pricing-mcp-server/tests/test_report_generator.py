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

"""Tests for the report generator module."""

import errno
import os
import pytest
import threading
from awslabs.aws_pricing_mcp_server.helpers import CostAnalysisHelper
from awslabs.aws_pricing_mcp_server.report_generator import (
    _SUPPORTS_FD_ANCHORED_WRITE,
    OUTPUT_DIR_ENV_VAR,
    OutputPathError,
    ServiceInfo,
    _create_cost_calculation_table,
    _create_free_tier_info,
    _create_unit_pricing_details_table,
    _create_usage_cost_table,
    _extract_services_info,
    _format_value,
    _generate_csv_report,
    _generate_custom_data_report,
    _generate_pricing_data_report,
    _process_custom_sections,
    _process_recommendations,
    _validate_output_path,
    _write_confined_fd_anchored,
    _write_report_file,
    generate_cost_report,
)
from pathlib import Path


class TestReportGenerator:
    """Tests for the report generator module."""

    def test_extract_services_info_direct(self):
        """Test extracting services info from direct services data."""
        custom_cost_data = {
            'services': {
                'AWS Lambda': {
                    'estimated_cost': '$20.00',
                    'usage': '1M requests per month',
                    'unit_pricing': {
                        'requests': '$0.20 per 1M requests',
                        'compute': '$0.0000166667 per GB-second',
                    },
                }
            }
        }

        services_info, service_names = _extract_services_info(custom_cost_data)

        assert len(services_info) == 1
        assert 'AWS Lambda' in services_info
        assert services_info['AWS Lambda'].estimated_cost == '$20.00'
        assert services_info['AWS Lambda'].usage == '1M requests per month'
        assert services_info['AWS Lambda'].unit_pricing is not None
        assert len(services_info['AWS Lambda'].unit_pricing) == 2  # type: ignore

    def test_extract_services_info_nested(self):
        """Test extracting services info from nested cost data."""
        custom_cost_data = {
            'compute_costs': {
                'lambda_function': {'monthly_cost': 20.00, 'description': '1M requests per month'}
            }
        }

        services_info, service_names = _extract_services_info(custom_cost_data)

        assert len(services_info) == 1
        assert 'Lambda Function' in services_info
        assert services_info['Lambda Function'].estimated_cost == '$20.0'

    def test_create_unit_pricing_details_table(self):
        """Test creating unit pricing details table."""
        services_info = {
            'AWS Lambda': ServiceInfo(
                name='AWS Lambda',
                estimated_cost='$20.00',
                usage='1M requests per month',
                unit_pricing={
                    'requests': '$0.20 per 1M requests',
                    'compute': '$0.0000166667 per GB-second',
                },
            )
        }

        table = _create_unit_pricing_details_table(services_info)

        assert '| Service | Resource Type | Unit | Price | Free Tier |' in table
        assert 'AWS Lambda' in table
        assert '$0.20' in table
        assert 'requests' in table.lower()
        assert 'GB-second' in table

    def test_create_cost_calculation_table(self):
        """Test creating cost calculation table."""
        services_info = {
            'AWS Lambda': ServiceInfo(
                name='AWS Lambda',
                estimated_cost='$20.00',
                usage='1M requests per month',
                calculation_details='$0.20 × 100 requests',
            )
        }

        table, total_min, total_max, base_cost = _create_cost_calculation_table(services_info)

        assert '| Service | Usage | Calculation | Monthly Cost |' in table
        assert 'AWS Lambda' in table
        assert '$20.00' in table
        assert total_min == 20.0
        assert total_max == 20.0
        assert base_cost == 20.0

    def test_create_free_tier_info(self):
        """Test creating free tier information."""
        custom_cost_data = {
            'services': {
                'AWS Lambda': ServiceInfo(
                    name='AWS Lambda',
                    estimated_cost='$20.00',
                    usage='1M requests per month',
                    free_tier_info='1M free requests per month',
                )
            }
        }

        free_tier_info = _create_free_tier_info(custom_cost_data, custom_cost_data['services'])

        assert 'Free tier information by service:' in free_tier_info
        assert 'AWS Lambda' in free_tier_info
        assert '1M free requests per month' in free_tier_info

    def test_create_usage_cost_table(self):
        """Test creating usage cost table."""
        services_info = {
            'AWS Lambda': ServiceInfo(
                name='AWS Lambda',
                estimated_cost='$20.00',
                usage='1M requests per month',
                unit_pricing={},  # Initialize with empty dict instead of None
            )
        }

        table = _create_usage_cost_table(services_info)

        assert '| Service | Low Usage | Medium Usage | High Usage |' in table
        assert 'AWS Lambda' in table
        assert '$10' in table  # Low usage (50%)
        assert '$20' in table  # Medium usage (100%)
        assert '$40' in table  # High usage (200%)

    @pytest.mark.asyncio
    async def test_generate_custom_data_report(self, mock_context, temp_output_dir, monkeypatch):
        """Test generating a report from custom data."""
        monkeypatch.setenv('AWS_PRICING_MCP_OUTPUT_DIR', temp_output_dir)
        custom_cost_data = {
            'project_name': 'Test Project',
            'description': 'A test project',
            'services': {
                'AWS Lambda': {
                    'estimated_cost': '$20.00',
                    'usage': '1M requests per month',
                    'unit_pricing': {'requests': '$0.20 per 1M requests'},
                }
            },
        }

        output_file = os.path.join(temp_output_dir, 'report.md')
        report = await _generate_custom_data_report(
            custom_cost_data, output_file=output_file, ctx=mock_context
        )

        assert report is not None
        assert os.path.exists(output_file)

    @pytest.mark.asyncio
    async def test_generate_pricing_data_report(self, mock_context, sample_pricing_data_web):
        """Test generating a report from pricing data."""
        report = await _generate_pricing_data_report(
            pricing_data=sample_pricing_data_web,
            service_name='AWS Lambda',
            related_services=['DynamoDB'],
            ctx=mock_context,
        )

        assert report is not None

    @pytest.mark.asyncio
    async def test_generate_csv_report(self, mock_context, temp_output_dir, monkeypatch):
        """Test generating a CSV report."""
        monkeypatch.setenv('AWS_PRICING_MCP_OUTPUT_DIR', temp_output_dir)
        cost_data = {
            'project_name': 'Test Project',
            'services': {
                'AWS Lambda': {
                    'estimated_cost': '$20.00',
                    'usage': '1M requests per month',
                    'unit_pricing': {'requests': '$0.20 per 1M requests'},
                }
            },
        }

        output_file = os.path.join(temp_output_dir, 'report.csv')
        csv_content = await _generate_csv_report(
            cost_data, output_file=output_file, ctx=mock_context
        )

        assert csv_content is not None
        assert ',' in csv_content  # Verify it's CSV format
        assert os.path.exists(output_file)

        # Verify basic structure
        lines = csv_content.split('\n')
        assert len(lines) > 1  # Has header and data

    @pytest.mark.asyncio
    async def test_generate_cost_report_markdown(
        self, mock_context, sample_pricing_data_web, temp_output_dir, monkeypatch
    ):
        """Test the main generate_cost_report function with markdown output."""
        monkeypatch.setenv('AWS_PRICING_MCP_OUTPUT_DIR', temp_output_dir)
        output_file = os.path.join(temp_output_dir, 'report.md')
        report = await generate_cost_report(
            pricing_data=sample_pricing_data_web,
            service_name='AWS Lambda',
            related_services=['DynamoDB'],
            output_file=output_file,
            ctx=mock_context,
        )

        assert report is not None
        assert os.path.exists(output_file)

    @pytest.mark.asyncio
    async def test_generate_cost_report_markdown_uses_assumptions(
        self, mock_context, sample_pricing_data_web
    ):
        """Test that caller-supplied assumptions appear in the pricing data report."""
        report = await generate_cost_report(
            pricing_data=sample_pricing_data_web,
            service_name='AWS Lambda',
            assumptions=['512 MB memory', '3 million invocations per month'],
            ctx=mock_context,
        )

        assert '- 512 MB memory\n- 3 million invocations per month' in report
        # The built-in Lambda defaults are replaced, not mixed in
        assert 'Default memory allocation: 128 MB' not in report

    @pytest.mark.asyncio
    async def test_generate_cost_report_markdown_default_assumptions(
        self, mock_context, sample_pricing_data_web
    ):
        """Test that the service defaults are used when no assumptions are given."""
        report = await generate_cost_report(
            pricing_data=sample_pricing_data_web,
            service_name='AWS Lambda',
            ctx=mock_context,
        )

        assert '- Default memory allocation: 128 MB' in report

    @pytest.mark.asyncio
    async def test_generate_cost_report_csv(
        self, mock_context, sample_pricing_data_web, temp_output_dir, monkeypatch
    ):
        """Test the main generate_cost_report function with CSV output."""
        monkeypatch.setenv('AWS_PRICING_MCP_OUTPUT_DIR', temp_output_dir)
        output_file = os.path.join(temp_output_dir, 'report.csv')
        report = await generate_cost_report(
            pricing_data=sample_pricing_data_web,
            service_name='AWS Lambda',
            format='csv',
            output_file=output_file,
            ctx=mock_context,
        )

        assert report is not None
        assert ',' in report  # Verify it's CSV format
        assert os.path.exists(output_file)

        # Verify basic structure
        lines = report.split('\n')
        assert len(lines) > 1  # Has header and data

    @pytest.mark.asyncio
    async def test_generate_cost_report_error_handling(self, mock_context):
        """Test error handling in generate_cost_report."""
        report = await generate_cost_report(
            pricing_data={'status': 'error'}, service_name='Invalid Service', ctx=mock_context
        )

        assert '# Invalid Service Cost Analysis' in report

    def test_process_recommendations_with_prompt(self):
        """Test processing recommendations with a prompt template."""
        custom_cost_data = {
            'recommendations': {
                '_prompt': 'Generate recommendations for Lambda',
                'immediate': ['Optimize memory settings'],
                'best_practices': ['Monitor usage patterns'],
            }
        }

        immediate, best_practices = _process_recommendations(custom_cost_data, ['lambda'])

        assert len(immediate) > 0
        assert len(best_practices) > 0
        assert 'memory' in ' '.join(immediate).lower()
        assert 'monitor' in ' '.join(best_practices).lower()

    def test_process_recommendations_fallback(self):
        """Test recommendations fallback to Well-Architected framework."""
        custom_cost_data = {}
        immediate, best_practices = _process_recommendations(custom_cost_data, ['lambda'])

        assert len(immediate) > 0
        assert len(best_practices) > 0
        assert any('Lambda' in rec for rec in immediate + best_practices)

    def test_format_value_monetary(self):
        """Test formatting monetary values."""
        assert _format_value('total', 100) == '**$100**'
        assert _format_value('cost', 50.5) == '$50.5'
        assert _format_value('price', 25) == '$25'

    def test_format_value_non_monetary(self):
        """Test formatting non-monetary values."""
        assert _format_value('count', 100) == '100'
        assert _format_value('name', 'test') == 'test'
        assert _format_value('details', {'key': 'value'}) == 'See nested table below'

    def test_format_value_edge_cases(self):
        """Test formatting edge cases and invalid inputs."""
        # Test with None key (converted to empty string)
        assert _format_value('', 100) == '100'

        # Test with boolean key (converted to string)
        assert _format_value('true', 100) == '100'

        # Test with None value
        assert _format_value('key', None) == 'None'

        # Test with numeric key (converted to string)
        assert _format_value('123', 100) == '100'

    def test_process_custom_sections(self):
        """Test processing custom sections."""
        custom_data = {
            'usage_patterns': {
                'low': {'requests': 1000},
                'medium': {'requests': 5000},
                'high': {'requests': 10000},
            },
            'cost_factors': ['Requests', 'Duration'],
            'recommendations': {'immediate': ['Optimize now'], 'best_practices': ['Plan ahead']},
        }

        result = _process_custom_sections(custom_data)

        assert '## Detailed Cost Analysis' in result
        assert 'Usage Patterns' in result
        assert 'Cost Factors' in result
        assert 'Recommendations' in result
        assert 'Optimize now' in result
        assert 'Plan ahead' in result

    def test_generate_cost_table_with_invalid_input(self):
        """Test generating cost tables with invalid input."""
        tables = CostAnalysisHelper.generate_cost_table(
            {
                'service_name': 'Test Service',
                'service_description': 'Test Description',
                'unit_pricing': [],
                'free_tier': 'No free tier',
                'usage_levels': {'low': {}, 'medium': {}, 'high': {}},
                'key_cost_factors': [],
                'projected_costs': {},
                'recommendations': {'immediate': [], 'best_practices': []},
            }
        )

        assert 'unit_pricing_details_table' in tables
        assert 'cost_calculation_table' in tables
        assert 'usage_cost_table' in tables
        assert 'projected_costs_table' in tables

    def test_service_info_creation(self):
        """Test creating ServiceInfo objects."""
        service = ServiceInfo(
            name='AWS Lambda',
            estimated_cost='$20.00',
            usage='1M requests per month',
            unit_pricing={'requests': '$0.20 per 1M requests'},
            usage_quantities={'requests': '1M'},
            calculation_details='$0.20 × 1M requests',
            free_tier_info='1M free requests per month',
        )

        assert service.name == 'AWS Lambda'
        assert service.estimated_cost == '$20.00'
        assert service.usage == '1M requests per month'
        assert service.unit_pricing == {'requests': '$0.20 per 1M requests'}
        assert service.usage_quantities == {'requests': '1M'}
        assert service.calculation_details == '$0.20 × 1M requests'
        assert service.free_tier_info == '1M free requests per month'


class TestOutputPathValidation:
    """Tests for output_file path confinement.

    Reports may only be written within the permitted base directory; paths that
    resolve outside it, '..' traversal segments, and symlink escapes are
    rejected.
    """

    def test_valid_relative_path_is_contained(self, tmp_path, monkeypatch):
        """A normal relative path resolves inside the base directory."""
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))

        resolved = _validate_output_path('reports/cost.md')

        assert resolved == (tmp_path / 'reports' / 'cost.md').resolve()

    def test_absolute_path_within_base_is_allowed(self, tmp_path, monkeypatch):
        """An absolute path that stays inside the base is permitted."""
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))
        target = tmp_path / 'sub' / 'cost.md'

        resolved = _validate_output_path(str(target))

        assert resolved == target.resolve()

    def test_absolute_path_outside_base_is_rejected(self, tmp_path, monkeypatch):
        """An absolute path outside the base directory is rejected."""
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))

        with pytest.raises(OutputPathError):
            _validate_output_path('/etc/passwd')

    def test_parent_traversal_is_rejected(self, tmp_path, monkeypatch):
        """A leading '..' escape is rejected."""
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))

        with pytest.raises(OutputPathError, match=r'\.\.'):
            _validate_output_path('../escape.md')

    def test_nested_parent_traversal_is_rejected(self, tmp_path, monkeypatch):
        """A '..' segment nested within the path is rejected."""
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))

        with pytest.raises(OutputPathError):
            _validate_output_path('reports/../../escape.md')

    def test_symlink_escape_is_rejected(self, tmp_path, monkeypatch):
        """A symlink inside the base that points outside is rejected."""
        outside = tmp_path / 'outside'
        outside.mkdir()
        base = tmp_path / 'base'
        base.mkdir()
        (base / 'link').symlink_to(outside, target_is_directory=True)
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(base))

        with pytest.raises(OutputPathError):
            _validate_output_path('link/evil.md')

    def test_defaults_to_cwd_when_env_unset(self, tmp_path, monkeypatch):
        """With no env override, the base directory is the current working dir."""
        monkeypatch.delenv(OUTPUT_DIR_ENV_VAR, raising=False)
        monkeypatch.chdir(tmp_path)

        resolved = _validate_output_path('cost.md')

        assert resolved == (tmp_path / 'cost.md').resolve()

    def test_absolute_and_traversal_outside_base_rejected(self, tmp_path, monkeypatch):
        """Both an absolute path outside the base and a '../' escape are rejected."""
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))

        with pytest.raises(OutputPathError):
            _validate_output_path(str(tmp_path.parent / 'offlimits' / 'pwned.md'))
        with pytest.raises(OutputPathError):
            _validate_output_path('../../offlimits/pwned.md')

    @pytest.mark.asyncio
    async def test_write_report_file_writes_within_base(self, tmp_path, monkeypatch, mock_context):
        """_write_report_file creates parent dirs and writes inside the base."""
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))

        await _write_report_file('nested/out.md', 'hello', mock_context)

        written = tmp_path / 'nested' / 'out.md'
        assert written.read_text() == 'hello'
        mock_context.info.assert_awaited()

    @pytest.mark.asyncio
    async def test_write_report_file_rejects_traversal_and_writes_nothing(
        self, tmp_path, monkeypatch, mock_context
    ):
        """A rejected path raises and leaves no file behind."""
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))

        with pytest.raises(OutputPathError):
            await _write_report_file('../evil.md', 'pwned', mock_context)

        assert not (tmp_path.parent / 'evil.md').exists()

    @pytest.mark.asyncio
    async def test_generate_cost_report_raises_on_traversal(
        self, mock_context, sample_pricing_data_web, tmp_path, monkeypatch
    ):
        """End-to-end: a traversal output_file propagates OutputPathError."""
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))

        with pytest.raises(OutputPathError):
            await generate_cost_report(
                pricing_data=sample_pricing_data_web,
                service_name='AWS Lambda',
                output_file='../../../tmp/evil.md',
                ctx=mock_context,
            )

        assert not (tmp_path.parent / 'tmp' / 'evil.md').exists()


@pytest.mark.skipif(
    not _SUPPORTS_FD_ANCHORED_WRITE,
    reason='descriptor-anchored writes require dir_fd and O_NOFOLLOW (POSIX)',
)
class TestConfinedWrite:
    """Tests for writes that must stay inside the base when the base changes."""

    @pytest.mark.asyncio
    async def test_parent_dir_swapped_after_validation_does_not_escape(
        self, tmp_path, monkeypatch, mock_context
    ):
        """A directory swapped for an outside symlink after validation is refused."""
        base = tmp_path / 'base'
        base.mkdir()
        outside = tmp_path / 'outside'
        outside.mkdir()
        (base / 'slot').mkdir()
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(base))

        import awslabs.aws_pricing_mcp_server.report_generator as rg

        original_validate = rg._validate_output_path

        def validate_then_swap(output_file: str) -> Path:
            resolved = original_validate(output_file)
            (base / 'slot').rmdir()
            (base / 'slot').symlink_to(outside, target_is_directory=True)
            return resolved

        monkeypatch.setattr(rg, '_validate_output_path', validate_then_swap)

        with pytest.raises(OutputPathError):
            await rg._write_report_file('slot/out.md', 'pwned', mock_context)

        assert list(outside.iterdir()) == []

    def test_symlinked_parent_component_is_refused(self, tmp_path):
        """A parent component that is a symlink is not followed."""
        base = tmp_path / 'base'
        base.mkdir()
        outside = tmp_path / 'outside'
        outside.mkdir()
        (base / 'link').symlink_to(outside, target_is_directory=True)

        with pytest.raises(OSError):
            _write_confined_fd_anchored(base.resolve(), Path('link/out.md'), 'pwned')

        assert list(outside.iterdir()) == []

    def test_final_component_symlink_is_replaced_not_followed(self, tmp_path):
        """A symlink at the target name is replaced; its target is unchanged."""
        base = tmp_path / 'base'
        base.mkdir()
        outside_file = tmp_path / 'outside.md'
        outside_file.write_text('original')
        (base / 'out.md').symlink_to(outside_file)

        _write_confined_fd_anchored(base.resolve(), Path('out.md'), 'report')

        assert outside_file.read_text() == 'original'
        assert not (base / 'out.md').is_symlink()
        assert (base / 'out.md').read_text() == 'report'

    def test_final_component_hard_link_is_replaced_not_written_through(self, tmp_path):
        """A hard link at the target name is replaced; the linked file is unchanged."""
        base = tmp_path / 'base'
        base.mkdir()
        outside_file = tmp_path / 'outside.md'
        outside_file.write_text('original')
        os.link(outside_file, base / 'out.md')

        _write_confined_fd_anchored(base.resolve(), Path('out.md'), 'report')

        assert outside_file.read_text() == 'original'
        assert (base / 'out.md').read_text() == 'report'

    def test_final_component_fifo_does_not_block(self, tmp_path):
        """A FIFO at the target name is replaced instead of blocking the write."""
        base = tmp_path / 'base'
        base.mkdir()
        os.mkfifo(base / 'out.md')

        writer = threading.Thread(
            target=_write_confined_fd_anchored,
            args=(base.resolve(), Path('out.md'), 'report'),
            daemon=True,
        )
        writer.start()
        writer.join(timeout=5)

        assert not writer.is_alive()
        assert (base / 'out.md').read_text() == 'report'

    def test_no_temporary_files_left_behind(self, tmp_path):
        """A successful write leaves only the target file in the directory."""
        _write_confined_fd_anchored(tmp_path.resolve(), Path('reports/cost.md'), 'hello')

        assert [p.name for p in (tmp_path / 'reports').iterdir()] == ['cost.md']

    @pytest.mark.asyncio
    async def test_normal_nested_write_succeeds(self, tmp_path, monkeypatch, mock_context):
        """A normal nested report is written inside the base."""
        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))

        await _write_report_file('reports/nested/cost.md', 'hello', mock_context)

        assert (tmp_path / 'reports' / 'nested' / 'cost.md').read_text() == 'hello'
        mock_context.info.assert_awaited()

    def test_failed_write_removes_temporary_file(self, tmp_path, monkeypatch):
        """If the final rename fails, the error propagates and no temp file is left."""
        import awslabs.aws_pricing_mcp_server.report_generator as rg

        def failing_replace(*args, **kwargs):
            raise OSError(errno.EIO, 'simulated rename failure')

        monkeypatch.setattr(rg.os, 'replace', failing_replace)

        with pytest.raises(OSError, match='simulated rename failure'):
            _write_confined_fd_anchored(tmp_path.resolve(), Path('cost.md'), 'hello')

        assert list(tmp_path.iterdir()) == []


class TestWriteReportFileErrors:
    """Tests for how _write_report_file reports write failures."""

    @pytest.mark.asyncio
    async def test_symlink_loop_error_becomes_output_path_error(self, tmp_path, monkeypatch):
        """An ELOOP from the confined write is raised as OutputPathError."""
        import awslabs.aws_pricing_mcp_server.report_generator as rg

        def raise_eloop(*args, **kwargs):
            raise OSError(errno.ELOOP, 'Too many levels of symbolic links')

        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))
        monkeypatch.setattr(rg, '_SUPPORTS_FD_ANCHORED_WRITE', True)
        monkeypatch.setattr(rg, '_write_confined_fd_anchored', raise_eloop)

        with pytest.raises(OutputPathError):
            await rg._write_report_file('cost.md', 'hello')

    @pytest.mark.asyncio
    async def test_not_a_directory_error_becomes_output_path_error(self, tmp_path, monkeypatch):
        """A NotADirectoryError from the confined write is raised as OutputPathError."""
        import awslabs.aws_pricing_mcp_server.report_generator as rg

        def raise_enotdir(*args, **kwargs):
            raise NotADirectoryError(errno.ENOTDIR, 'Not a directory')

        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))
        monkeypatch.setattr(rg, '_SUPPORTS_FD_ANCHORED_WRITE', True)
        monkeypatch.setattr(rg, '_write_confined_fd_anchored', raise_enotdir)

        with pytest.raises(OutputPathError):
            await rg._write_report_file('cost.md', 'hello')

    @pytest.mark.asyncio
    async def test_other_os_errors_are_not_converted(self, tmp_path, monkeypatch):
        """Unrelated OS errors, such as permission denied, propagate unchanged."""
        import awslabs.aws_pricing_mcp_server.report_generator as rg

        def raise_eacces(*args, **kwargs):
            raise PermissionError(errno.EACCES, 'Permission denied')

        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))
        monkeypatch.setattr(rg, '_SUPPORTS_FD_ANCHORED_WRITE', True)
        monkeypatch.setattr(rg, '_write_confined_fd_anchored', raise_eacces)

        with pytest.raises(PermissionError):
            await rg._write_report_file('cost.md', 'hello')

    @pytest.mark.asyncio
    async def test_pathname_write_used_without_fd_support(self, tmp_path, monkeypatch):
        """Without dir_fd support, the report is written by validated pathname."""
        import awslabs.aws_pricing_mcp_server.report_generator as rg

        monkeypatch.setenv(OUTPUT_DIR_ENV_VAR, str(tmp_path))
        monkeypatch.setattr(rg, '_SUPPORTS_FD_ANCHORED_WRITE', False)

        await rg._write_report_file('reports/cost.md', 'hello')

        assert (tmp_path / 'reports' / 'cost.md').read_text() == 'hello'

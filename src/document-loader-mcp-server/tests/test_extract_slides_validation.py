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
"""Tests for extract_slides_as_images input validation and ordering."""

import os
import pytest
from awslabs.document_loader_mcp_server.server import (
    SlidesExtractionResponse,
    _resolve_output_dir,
    extract_slides_as_images,
    validate_output_dir,
)
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch


def _make_ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.error = AsyncMock()
    return ctx


@pytest.mark.asyncio
async def test_missing_pptx_reports_file_not_found_before_soffice(tmp_path):
    """A missing .pptx path should report File not found even if soffice is unavailable."""
    ctx = _make_ctx()
    missing = tmp_path / 'missing.pptx'
    out_dir = tmp_path / 'out'

    with (
        patch.dict(os.environ, {'DOCUMENT_BASE_DIR': str(tmp_path)}),
        patch('awslabs.document_loader_mcp_server.server._find_soffice', return_value=None),
    ):
        result = await extract_slides_as_images(ctx, str(missing), str(out_dir))

    assert isinstance(result, SlidesExtractionResponse)
    assert result.status == 'error'
    assert result.error_message is not None
    assert 'File not found' in result.error_message
    ctx.error.assert_not_awaited()


@pytest.mark.asyncio
async def test_outside_base_pptx_reports_access_denied_before_soffice(tmp_path):
    """A .pptx outside DOCUMENT_BASE_DIR should be denied before checking soffice."""
    ctx = _make_ctx()
    base = tmp_path / 'base'
    base.mkdir()
    outside = tmp_path / 'outside.pptx'
    outside.write_bytes(b'fake pptx')
    out_dir = base / 'out'

    with (
        patch.dict(os.environ, {'DOCUMENT_BASE_DIR': str(base)}),
        patch('awslabs.document_loader_mcp_server.server._find_soffice', return_value=None),
    ):
        result = await extract_slides_as_images(ctx, str(outside), str(out_dir))

    assert result.status == 'error'
    assert result.error_message == 'Access denied: path outside allowed directory'
    ctx.error.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'filename',
    ['memo.docx', 'legacy.doc', 'sheet.xlsx', 'sheet.xls', 'pic.png', 'photo.JPG', 'img.webp'],
)
async def test_non_slide_allowed_files_rejected_before_worker(tmp_path, filename):
    """Supported non-slide files should be rejected before starting background extraction."""
    ctx = _make_ctx()
    doc = tmp_path / filename
    doc.write_bytes(b'content')
    out_dir = tmp_path / 'slides'

    with (
        patch.dict(os.environ, {'DOCUMENT_BASE_DIR': str(tmp_path)}),
        patch('awslabs.document_loader_mcp_server.server._run_with_timeout') as mock_run,
    ):
        result = await extract_slides_as_images(ctx, str(doc), str(out_dir))

    assert result.status == 'error'
    assert result.slide_count == 0
    assert result.output_dir == ''
    assert result.error_message is not None
    assert 'Unsupported file type for slide extraction' in result.error_message
    assert '.pdf, .ppt, .pptx' in result.error_message
    mock_run.assert_not_called()
    ctx.error.assert_not_awaited()


@pytest.mark.parametrize('output_dir', ['', '   ', '\t\n'])
def test_validate_output_dir_rejects_empty_or_whitespace(tmp_path, output_dir):
    """Empty or whitespace-only output_dir must not resolve to the current working directory."""
    with patch.dict(os.environ, {'DOCUMENT_BASE_DIR': str(Path.cwd().resolve())}):
        error = validate_output_dir(output_dir)

    assert error == 'Output directory cannot be empty'


@pytest.mark.parametrize('output_dir', ['', '   '])
def test_resolve_output_dir_rejects_empty_or_whitespace(output_dir):
    """Defense-in-depth: _resolve_output_dir also rejects empty or whitespace-only paths."""
    with pytest.raises(ValueError, match='Output directory cannot be empty'):
        _resolve_output_dir(output_dir)


@pytest.mark.asyncio
@pytest.mark.parametrize('output_dir', ['', '   '])
async def test_extract_slides_rejects_empty_output_dir_without_running_worker(
    tmp_path, monkeypatch, output_dir
):
    """extract_slides_as_images should reject empty output_dir instead of writing to CWD."""
    ctx = _make_ctx()
    monkeypatch.chdir(tmp_path)
    pdf = tmp_path / 'deck.pdf'
    pdf.write_bytes(b'%PDF-1.4\n')

    with (
        patch.dict(os.environ, {}, clear=False),
        patch('awslabs.document_loader_mcp_server.server._run_with_timeout') as mock_run,
    ):
        os.environ.pop('DOCUMENT_BASE_DIR', None)
        result = await extract_slides_as_images(ctx, str(pdf), output_dir)

    assert result.status == 'error'
    assert result.error_message == 'Output directory cannot be empty'
    mock_run.assert_not_called()
    ctx.error.assert_not_awaited()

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
"""Document Loader MCP Server."""

import asyncio
import contextlib
import functools
import ntpath
import os
import pandas as pd
import pdfplumber
import secrets
import shutil
import signal
import stat
import subprocess  # nosec B404 - subprocess used with fixed command, no shell=True
import sys
import tempfile
import threading
import time
from datetime import datetime
from fastmcp import FastMCP
from fastmcp.server.context import Context
from fastmcp.utilities.types import Image
from loguru import logger
from markitdown import DocumentConverter, DocumentConverterResult, MarkItDown, StreamInfo
from markitdown.converters import HtmlConverter
from pathlib import Path
from pdf2image import convert_from_path
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pydantic import BaseModel, Field
from typing import Any, BinaryIO, Callable, Iterator, List, Optional, TypeVar


# Set up logging
logger.remove()
logger.add(sys.stderr, level=os.getenv('FASTMCP_LOG_LEVEL', 'WARNING'))

# Initialize FastMCP server with a unique name to avoid old tool registry
mcp = FastMCP('Document Loader')


# Security Constants
DEFAULT_MAX_FILE_SIZE = 50 * 1024 * 1024  # 50MB limit


def _get_max_file_size() -> int:
    """Get max file size from environment or use default.

    The MAX_FILE_SIZE_MB env var is specified in megabytes for ergonomics.
    """
    env_val = os.getenv('MAX_FILE_SIZE_MB')
    if env_val:
        try:
            size_mb = int(env_val)
            if size_mb > 0:
                return size_mb * 1024 * 1024
            logger.warning(
                f'MAX_FILE_SIZE_MB must be positive, using default: '
                f'{DEFAULT_MAX_FILE_SIZE // (1024 * 1024)}MB'
            )
        except ValueError:
            logger.warning(
                f'Invalid MAX_FILE_SIZE_MB value: {env_val}, using default: '
                f'{DEFAULT_MAX_FILE_SIZE // (1024 * 1024)}MB'
            )
    return DEFAULT_MAX_FILE_SIZE


# Base directory for file access security - configurable via environment.
# Secure by default: restricts file access to the current working directory.
# Set DOCUMENT_BASE_DIR to define the sandbox explicitly, e.g.
#   production: DOCUMENT_BASE_DIR="/var/app/documents"
#
# The sandbox is ALWAYS enforced. There is intentionally no implicit bypass
# based on ambient environment signals (e.g. CI, GITHUB_ACTIONS,
# PYTEST_CURRENT_TEST): those are set unconditionally by CI platforms and
# would silently disable path containment in exactly the automated,
# unattended environments where it matters most. Tests that require broader
# access set DOCUMENT_BASE_DIR explicitly (see tests/conftest.py).
def _get_base_directory() -> Path:
    """Get base directory with secure defaults.

    Honors the DOCUMENT_BASE_DIR environment variable when set; otherwise
    restricts access to the current working directory. The returned path is
    resolved so that containment checks compare canonical (symlink-free)
    paths.
    """
    env_base = os.getenv('DOCUMENT_BASE_DIR')
    if env_base:
        return Path(env_base).resolve()

    # Production default: restrict to current working directory.
    return Path.cwd().resolve()


_ENV_TRUE_VALUES = {'1', 'true', 'yes', 'on'}
_ENV_FALSE_VALUES = {'', '0', 'false', 'no', 'off'}


def _legacy_office_conversion_disabled() -> bool:
    """Whether DISABLE_LEGACY_OFFICE_CONVERSION turns off soffice conversion of .doc and .ppt files.

    An unrecognized value turns conversion off and logs a warning, so a mistyped
    value meant to disable conversion does not leave it running.
    """
    value = os.getenv('DISABLE_LEGACY_OFFICE_CONVERSION', '').strip().lower()
    if value in _ENV_TRUE_VALUES:
        return True
    if value in _ENV_FALSE_VALUES:
        return False
    logger.warning(
        f'Unrecognized DISABLE_LEGACY_OFFICE_CONVERSION value {value!r}, so legacy .doc and '
        '.ppt conversion stays off. Use true or false.'
    )
    return True


def _legacy_conversion_disabled_message(suffix: str) -> str:
    """Error message for a legacy .doc or .ppt file when DISABLE_LEGACY_OFFICE_CONVERSION is on."""
    return (
        f'Converting legacy {suffix} files is disabled by the DISABLE_LEGACY_OFFICE_CONVERSION '
        'environment variable.'
    )


# Timeout Constants
DEFAULT_TIMEOUT_SECONDS = 30  # 30 second default timeout
MAX_TIMEOUT_SECONDS = 300  # 5 minute maximum timeout
MIN_TIMEOUT_SECONDS = 5  # 5 second minimum timeout
DEFAULT_SOFFICE_TIMEOUT_SECONDS = 120  # 2 minute default for soffice subprocess


def _get_soffice_timeout() -> int:
    """Get soffice subprocess timeout from environment or use default.

    The SOFFICE_TIMEOUT_SECONDS env var controls how long the soffice
    subprocess is allowed to run before being killed.
    """
    env_val = os.getenv('SOFFICE_TIMEOUT_SECONDS')
    if env_val:
        try:
            timeout = int(env_val)
            if MIN_TIMEOUT_SECONDS <= timeout <= MAX_TIMEOUT_SECONDS:
                return timeout
            logger.warning(
                f'SOFFICE_TIMEOUT_SECONDS must be between {MIN_TIMEOUT_SECONDS} and '
                f'{MAX_TIMEOUT_SECONDS}, using default: {DEFAULT_SOFFICE_TIMEOUT_SECONDS}s'
            )
        except ValueError:
            logger.warning(
                f'Invalid SOFFICE_TIMEOUT_SECONDS value: {env_val}, using default: '
                f'{DEFAULT_SOFFICE_TIMEOUT_SECONDS}s'
            )
    return DEFAULT_SOFFICE_TIMEOUT_SECONDS


IMAGE_EXTENSIONS = {
    '.png',
    '.jpg',
    '.jpeg',
    '.gif',
    '.bmp',
    '.tiff',
    '.tif',
    '.webp',
}
ALLOWED_EXTENSIONS = {
    '.pdf',
    '.docx',
    '.doc',
    '.xlsx',
    '.xls',
    '.pptx',
    '.ppt',
} | IMAGE_EXTENSIONS


# File extensions each read_document file_type reads. The legacy and current
# Office extensions of one application are accepted for either file_type.
FILE_TYPE_EXTENSIONS = {
    'pdf': {'.pdf'},
    'docx': {'.docx', '.doc'},
    'doc': {'.docx', '.doc'},
    'xlsx': {'.xlsx', '.xls'},
    'xls': {'.xlsx', '.xls'},
    'pptx': {'.pptx', '.ppt'},
    'ppt': {'.pptx', '.ppt'},
}


# Pydantic Models for Request/Response Validation
class DocumentReadResponse(BaseModel):
    """Response from document reading operations."""

    status: str = Field(..., description='Status of the operation (success/error)')
    content: str = Field(..., description='Extracted content from the document')
    file_path: str = Field(..., description='Path to the processed file')
    error_message: Optional[str] = Field(None, description='Error message if operation failed')


class SlidesExtractionResponse(BaseModel):
    """Response from slide image extraction operations."""

    status: str = Field(..., description='Status of the operation (success/error)')
    slide_images: List[str] = Field(
        default_factory=list, description='List of file paths to extracted slide images'
    )
    slide_count: int = Field(0, description='Number of slides extracted')
    file_path: str = Field(..., description='Path to the source file')
    output_dir: str = Field('', description='Directory containing the extracted slide images')
    error_message: Optional[str] = Field(None, description='Error message if operation failed')


T = TypeVar('T')


class WorkCancelledError(Exception):
    """Raised inside a worker thread after its tool call has timed out."""


class _CancelToken:
    """Stops a worker thread at its next checkpoint once its tool call has timed out.

    The lock makes cancel() and finish() exclusive: either the worker finishes
    first and its result is kept, or the call is cancelled first and finish()
    raises, so a worker never reports success after its timeout fired.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._finished = False

    def check(self) -> None:
        """Raise WorkCancelledError if the call has been cancelled."""
        if self._cancelled:
            raise WorkCancelledError('work cancelled after the tool call timed out')

    def finish(self) -> None:
        """Mark the work finished, or raise WorkCancelledError if it was cancelled first."""
        with self._lock:
            self.check()
            self._finished = True

    def cancel(self) -> bool:
        """Cancel the work. Return False if the worker had already finished."""
        with self._lock:
            if self._finished:
                return False
            self._cancelled = True
            return True


def _check_cancelled(cancel: Optional[_CancelToken]) -> None:
    if cancel is not None:
        cancel.check()


def _discard_result(future: 'asyncio.Future[Any]') -> None:
    # Retrieve the abandoned worker's outcome so asyncio does not log it as unhandled.
    if not future.cancelled():
        future.exception()


async def _run_with_timeout(func: Callable[..., T], *args: Any, timeout_seconds: float) -> T:
    """Run blocking work in a thread, and stop it at its next checkpoint on timeout.

    ``func`` must accept a ``cancel`` keyword argument and call ``cancel.check()``
    between steps. Raises ``asyncio.TimeoutError`` if the work does not finish in time.

    The timeout error is returned right away; the worker stops at its next checkpoint,
    so any cleanup it does (such as removing written slides) completes shortly after.
    A single blocking step, such as one markitdown conversion, runs to its end.
    """
    cancel = _CancelToken()
    loop = asyncio.get_running_loop()
    future = loop.run_in_executor(None, functools.partial(func, *args, cancel=cancel))
    try:
        return await asyncio.wait_for(asyncio.shield(future), timeout=timeout_seconds)
    except asyncio.TimeoutError:
        if cancel.cancel():
            future.add_done_callback(_discard_result)
            raise
        # The worker finished just as the timeout fired, so its result is complete.
        return await future
    except asyncio.CancelledError:
        cancel.cancel()
        future.add_done_callback(_discard_result)
        raise


def _is_pdf_password_error(error: Exception) -> bool:
    """Return True if a PDF could not be opened because it needs a password.

    pdfplumber wraps pdfminer's PDFPasswordIncorrect in its own exception, whose
    message is empty, so the cause has to be read from the exception's arguments.
    """
    return isinstance(error, PDFPasswordIncorrect) or any(
        isinstance(arg, PDFPasswordIncorrect) for arg in error.args
    )


def _extract_pdf_text_sync(file_path: str, cancel: Optional[_CancelToken] = None) -> str:
    """Synchronous PDF text extraction for thread pool execution."""
    text_content = ''
    try:
        opened = pdfplumber.open(file_path)
    except Exception as e:
        if _is_pdf_password_error(e):
            raise ValueError(
                'the PDF needs a password to open. Remove the password and try again.'
            ) from e
        raise
    with opened as pdf:
        for page_num, page in enumerate(pdf.pages, 1):
            _check_cancelled(cancel)
            text_content += f'\n--- Page {page_num} ---\n'
            page_text = page.extract_text()
            if page_text:
                text_content += page_text
    return text_content.strip()


def _format_excel_column(column: pd.Series) -> pd.Series:
    """Write whole numbers in full, other numbers with 15 digits, and plain dates without a time."""
    only_dates = all(
        value.time() == datetime.min.time() for value in column if isinstance(value, datetime)
    )

    def format_cell(value: Any) -> Any:
        if isinstance(value, int):
            return str(value)
        if isinstance(value, float) and pd.notna(value):  # pandas reads error cells as NaN
            return f'{value:.15g}'
        if isinstance(value, datetime) and only_dates:
            return value.date()
        return value

    return column.map(format_cell)


class _ExcelConverter(DocumentConverter):
    """Convert .xlsx and .xls files to markdown tables without guessing column types.

    markitdown's own converter lets pandas guess one type per column and round when printing,
    so the text 012345678901 becomes 12345678901 and the number 1234567.891234 becomes
    1.234568e+06. If this converter cannot read a file, markitdown tries its own converters.
    """

    def accepts(self, file_stream: BinaryIO, stream_info: StreamInfo, **kwargs: Any) -> bool:
        """Accept files with an Excel extension."""
        return (stream_info.extension or '').lower() in FILE_TYPE_EXTENSIONS['xlsx']

    def convert(
        self, file_stream: BinaryIO, stream_info: StreamInfo, **kwargs: Any
    ) -> DocumentConverterResult:
        """Convert every sheet to a heading and a table, like markitdown's own converter."""
        # dtype=object keeps text as text, and keep_default_na=False keeps "NA" and blanks.
        sheets = pd.read_excel(file_stream, sheet_name=None, dtype=object, keep_default_na=False)
        sections = []
        for name, sheet in sheets.items():
            html = sheet.apply(_format_excel_column).to_html(index=False)
            sections.append(f'## {name}\n{HtmlConverter().convert_string(html).markdown.strip()}')
        return DocumentConverterResult(markdown='\n\n'.join(sections))


def _markitdown_text(file_path: str) -> str:
    """Convert a file to markdown with markitdown, reading Excel files with _ExcelConverter."""
    converter = MarkItDown()
    converter.register_converter(_ExcelConverter())
    return converter.convert(file_path).text_content


# Legacy binary Office files are OLE2 compound files, which start with this signature.
_OLE2_SIGNATURE = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'
# markitdown has no reader for binary Word and PowerPoint files, so soffice converts them
# to the OOXML format first. Binary Excel files are left to markitdown, which reads them.
_LEGACY_OFFICE_TARGETS = {'.doc': 'docx', '.ppt': 'pptx'}


def _has_ole2_signature(source: BinaryIO) -> bool:
    """Whether the open file starts with the OLE2 compound file signature."""
    return source.read(len(_OLE2_SIGNATURE)) == _OLE2_SIGNATURE


class LegacyOfficeConversionUnavailableError(RuntimeError):
    """Raised when a legacy .doc or .ppt file needs soffice, but conversion is off or soffice is missing."""


def _open_inside_base_directory(file_path: str) -> BinaryIO:
    """Open ``file_path`` for reading after checking it again against the base directory.

    ``validate_file_path`` ran earlier, so the path could have been replaced by
    a link since. The path is resolved and checked again, and the opened file
    must be the file at the resolved path, not a link put there in between.
    """
    resolved_path = Path(file_path).resolve(strict=True)
    if not _is_within_base_directory(resolved_path):
        logger.warning(
            f'Path traversal attempt blocked: {file_path} -> {resolved_path}, '
            f'outside base directory {_get_base_directory()}'
        )
        raise PermissionError('Access denied: path outside allowed directory')
    source = open(resolved_path, 'rb')
    try:
        if not os.path.samestat(os.fstat(source.fileno()), os.lstat(resolved_path)):
            raise PermissionError('Access denied: file changed while it was being opened')
    except BaseException:
        source.close()
        raise
    return source


def _copy_with_size_limit(source: BinaryIO, dest_path: str, max_bytes: int) -> None:
    """Copy the rest of ``source`` to a new file, stopping once it passes ``max_bytes``."""
    copied = 0
    with open(dest_path, 'xb') as dest:
        while chunk := source.read(1024 * 1024):
            copied += len(chunk)
            if copied > max_bytes:
                raise ValueError('File grew past the size limit while it was being read')
            dest.write(chunk)


def _convert_document_sync(file_path: str, cancel: Optional[_CancelToken] = None) -> str:
    """Synchronous document conversion for thread pool execution.

    A legacy .doc or .ppt file is opened once. Its signature is read from that
    handle and the same bytes are copied into a private temp directory, and that
    copy is what soffice converts. So soffice converts exactly the bytes that
    were checked, and never opens the caller's path.
    """
    _check_cancelled(cancel)
    suffix = Path(file_path).suffix.lower()
    target = _LEGACY_OFFICE_TARGETS.get(suffix)
    if target is None:
        return _markitdown_text(file_path)

    temp_dir = tempfile.mkdtemp(prefix='docloader_soffice_')
    try:
        input_path = os.path.join(temp_dir, f'input{suffix}')
        with _open_inside_base_directory(file_path) as source:
            # A .doc or .ppt that is not an OLE2 file, such as a renamed DOCX,
            # is left to markitdown as before.
            if not _has_ole2_signature(source):
                target = None
            else:
                if _legacy_office_conversion_disabled():
                    raise LegacyOfficeConversionUnavailableError(
                        _legacy_conversion_disabled_message(suffix)
                    )
                soffice_error = _check_soffice_available(f'read legacy {suffix} files')
                if soffice_error:
                    raise LegacyOfficeConversionUnavailableError(soffice_error)
                source.seek(0)
                _copy_with_size_limit(source, input_path, _get_max_file_size())
        if target is None:
            return _markitdown_text(file_path)

        _check_cancelled(cancel)
        with _short_soffice_errors():
            converted_path = _convert_with_soffice(input_path, temp_dir, target, cancel=cancel)
        _check_cancelled(cancel)
        return _markitdown_text(converted_path)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _load_image_sync(file_path: str, cancel: Optional[_CancelToken] = None) -> Image:
    """Synchronous image loading for thread pool execution."""
    _check_cancelled(cancel)
    return Image(path=file_path)


def _is_within_base_directory(resolved_path: Path) -> bool:
    """Check if resolved path is within the allowed base directory."""
    # Get base directory dynamically to support testing
    base_dir = _get_base_directory()
    try:
        resolved_path.relative_to(base_dir)
        return True
    except ValueError:
        return False


def validate_output_dir(output_dir: str) -> Optional[str]:
    """Validate output directory is within the allowed base directory."""
    try:
        resolved = Path(output_dir).resolve()
        if not _is_within_base_directory(resolved):
            base_dir = _get_base_directory()
            logger.warning(
                f'Output dir traversal attempt blocked: {output_dir} -> {resolved}, '
                f'outside base directory {base_dir}'
            )
            return 'Access denied: output directory outside allowed directory'
        return None
    except Exception as e:
        error_msg = f'Error validating output directory {output_dir}: {str(e)}'
        logger.error(error_msg)
        return error_msg


def validate_file_path(ctx: Context, file_path: str) -> Optional[str]:
    """Validate file path for security constraints."""
    try:
        path = Path(file_path)

        # Check if file exists
        if not path.exists():
            return f'File not found at {file_path}'

        # Check if it's actually a file (not a directory)
        if not path.is_file():
            return f'Path is not a file: {file_path}'

        # Check file size — read dynamically so env var changes take effect
        max_file_size = _get_max_file_size()
        file_size = path.stat().st_size
        if file_size > max_file_size:
            size_mb = file_size / (1024 * 1024)
            max_mb = max_file_size / (1024 * 1024)
            return (
                f'File too large: {size_mb:.1f}MB (max: {max_mb:.0f}MB). '
                f'To increase the limit, set the MAX_FILE_SIZE_MB environment variable '
                f'(e.g., MAX_FILE_SIZE_MB=200).'
            )

        # Check file extension
        if path.suffix.lower() not in ALLOWED_EXTENSIONS:
            return f'Unsupported file type: {path.suffix}. Allowed: {", ".join(sorted(ALLOWED_EXTENSIONS))}'

        # Enhanced security checks - Prevent path traversal attacks
        try:
            resolved_path = path.resolve(strict=True)

            # NEW: Check if resolved path is within base directory
            if not _is_within_base_directory(resolved_path):
                base_dir = _get_base_directory()
                logger.warning(
                    f'Path traversal attempt blocked: {file_path} -> {resolved_path}, outside base directory {base_dir}'
                )
                return 'Access denied: path outside allowed directory'

        except (OSError, RuntimeError):
            return f'Invalid file path: {file_path}'

        return None  # Validation passed

    except Exception as e:
        error_msg = f'Error validating file path {file_path}: {str(e)}'
        logger.error(error_msg)
        return error_msg


def _file_type_mismatch(file_path: str, file_type: str) -> Optional[str]:
    """Return an error if a supported file is not the kind file_type names.

    Only the extension in ``file_path`` is compared, so nothing is read from
    disk. Extensions outside ALLOWED_EXTENSIONS are left to validate_file_path,
    which reports them as unsupported.
    """
    suffix = Path(file_path).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS or suffix in FILE_TYPE_EXTENSIONS[file_type]:
        return None
    if suffix in IMAGE_EXTENSIONS:
        return f'{suffix} is an image file, not a document. Use read_image to load it.'
    return (
        f"File extension {suffix} does not match file_type '{file_type}'. "
        f"Use file_type='{suffix.lstrip('.')}'."
    )


async def _convert_with_markitdown(
    ctx: Context, file_path: str, file_type: str, timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
) -> DocumentReadResponse:
    """Helper function to convert documents to markdown using MarkItDown."""
    # Validate file path for security
    validation_error = validate_file_path(ctx, file_path)
    if validation_error:
        return DocumentReadResponse(
            status='error', content='', file_path=file_path, error_message=validation_error
        )

    try:
        # Run conversion in thread pool with timeout
        content = await _run_with_timeout(
            _convert_document_sync, file_path, timeout_seconds=timeout_seconds
        )

        return DocumentReadResponse(
            status='success', content=content, file_path=file_path, error_message=None
        )

    except LegacyOfficeConversionUnavailableError as e:
        return DocumentReadResponse(
            status='error', content='', file_path=file_path, error_message=str(e)
        )

    except asyncio.TimeoutError:
        error_msg = (
            f'{file_type} conversion timed out after {timeout_seconds} seconds for {file_path}'
        )
        logger.error(error_msg)
        await ctx.error(error_msg)
        return DocumentReadResponse(
            status='error', content='', file_path=file_path, error_message=error_msg
        )
    except FileNotFoundError:
        error_msg = f'Could not find {file_type} at {file_path}'
        logger.error(error_msg)
        await ctx.error(error_msg)
        return DocumentReadResponse(
            status='error', content='', file_path=file_path, error_message=error_msg
        )
    except Exception as e:
        error_msg = f'Error reading {file_type} {file_path}: {str(e)}'
        logger.error(error_msg)
        await ctx.error(error_msg)
        return DocumentReadResponse(
            status='error', content='', file_path=file_path, error_message=error_msg
        )


async def _read_pdf_content(
    ctx: Context, file_path: str, timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
) -> DocumentReadResponse:
    """Helper function to read PDF content using pdfplumber."""
    # Validate file path for security
    validation_error = validate_file_path(ctx, file_path)
    if validation_error:
        return DocumentReadResponse(
            status='error', content='', file_path=file_path, error_message=validation_error
        )

    try:
        # Run PDF extraction in thread pool with timeout
        text_content = await _run_with_timeout(
            _extract_pdf_text_sync, file_path, timeout_seconds=timeout_seconds
        )

        return DocumentReadResponse(
            status='success', content=text_content, file_path=file_path, error_message=None
        )

    except asyncio.TimeoutError:
        error_msg = f'PDF processing timed out after {timeout_seconds} seconds for {file_path}'
        logger.error(error_msg)
        await ctx.error(error_msg)
        return DocumentReadResponse(
            status='error', content='', file_path=file_path, error_message=error_msg
        )
    except FileNotFoundError:
        error_msg = f'Could not find PDF file at {file_path}'
        logger.error(error_msg)
        await ctx.error(error_msg)
        return DocumentReadResponse(
            status='error', content='', file_path=file_path, error_message=error_msg
        )
    except Exception as e:
        error_msg = f'Error reading PDF file {file_path}: {str(e)}'
        logger.error(error_msg)
        await ctx.error(error_msg)
        return DocumentReadResponse(
            status='error', content='', file_path=file_path, error_message=error_msg
        )


@mcp.tool()
async def read_document(
    ctx: Context,
    file_path: str = Field(..., description='Path to the document file to read'),
    file_type: str = Field(
        ..., description="Type of document: 'pdf', 'docx', 'doc', 'xlsx', 'xls', 'pptx', or 'ppt'"
    ),
    timeout_seconds: int = Field(
        DEFAULT_TIMEOUT_SECONDS, description='Timeout in seconds (min: 5, max: 300)', ge=5, le=300
    ),
) -> DocumentReadResponse:
    """Extract content from various document formats (PDF, Word, Excel, PowerPoint)."""
    # Normalize file_type to lowercase
    file_type = file_type.lower()

    # Validate file_type parameter
    supported_types = {'pdf', 'docx', 'doc', 'xlsx', 'xls', 'pptx', 'ppt'}
    if file_type not in supported_types:
        return DocumentReadResponse(
            status='error',
            content='',
            file_path=file_path,
            error_message=f'Unsupported file_type: {file_type}. Supported types: {", ".join(sorted(supported_types))}',
        )

    # Reject a supported file of another kind, such as an image or a PDF
    # passed with file_type='docx', before a parser is chosen for it. The path
    # is validated first so a missing or out-of-bounds file is reported as such.
    error_message = validate_file_path(ctx, file_path) or _file_type_mismatch(file_path, file_type)
    if error_message:
        return DocumentReadResponse(
            status='error', content='', file_path=file_path, error_message=error_message
        )

    # Handle PDF files with pdfplumber
    if file_type == 'pdf':
        return await _read_pdf_content(ctx, file_path, timeout_seconds)

    # Handle Office documents with markitdown
    elif file_type in {'docx', 'doc'}:
        return await _convert_with_markitdown(ctx, file_path, 'Word document', timeout_seconds)
    elif file_type in {'xlsx', 'xls'}:
        return await _convert_with_markitdown(ctx, file_path, 'Excel file', timeout_seconds)
    elif file_type in {'pptx', 'ppt'}:
        return await _convert_with_markitdown(ctx, file_path, 'PowerPoint file', timeout_seconds)

    # This should never be reached due to validation above, but pyright needs explicit return
    return DocumentReadResponse(
        status='error',
        content='',
        file_path=file_path,
        error_message=f'Unsupported file_type: {file_type}. This should not happen.',
    )


@mcp.tool()
async def read_image(
    ctx: Context,
    file_path: str = Field(
        ...,
        description='Absolute path to the image file (supports PNG, JPG, JPEG, GIF, BMP, TIFF, WEBP)',
    ),
    timeout_seconds: int = Field(
        DEFAULT_TIMEOUT_SECONDS, description='Timeout in seconds (min: 5, max: 300)', ge=5, le=300
    ),
) -> Image:
    """Load an image file and return it to the LLM for viewing and analysis."""
    # Validate file path for security
    validation_error = validate_file_path(ctx, file_path)
    if validation_error:
        raise ValueError(validation_error)

    # validate_file_path also accepts the document types read_document handles
    suffix = Path(file_path).suffix.lower()
    if suffix not in IMAGE_EXTENSIONS:
        raise ValueError(
            f'Unsupported image type: {suffix}. Allowed: {", ".join(sorted(IMAGE_EXTENSIONS))}'
        )

    try:
        # Run image loading in thread pool with timeout
        image = await _run_with_timeout(
            _load_image_sync, file_path, timeout_seconds=timeout_seconds
        )
        return image

    except asyncio.TimeoutError:
        error_msg = f'Image loading timed out after {timeout_seconds} seconds for {file_path}'
        logger.error(error_msg)
        await ctx.error(error_msg)
        raise RuntimeError(error_msg)
    except Exception as e:
        error_msg = f'Error loading image {file_path}: {str(e)}'
        logger.error(error_msg)
        await ctx.error(error_msg)
        raise RuntimeError(error_msg) from e


# Known soffice paths for macOS app bundles (not on $PATH by default)
_SOFFICE_KNOWN_PATHS = [
    '/Applications/LibreOffice.app/Contents/MacOS/soffice',
    '/Applications/OpenOffice.app/Contents/MacOS/soffice',
    os.path.expanduser('~/Applications/LibreOffice.app/Contents/MacOS/soffice'),
    os.path.expanduser('~/Applications/OpenOffice.app/Contents/MacOS/soffice'),
]


def _find_soffice() -> Optional[str]:
    """Find the soffice binary.

    Checks $PATH first, then known macOS app bundle locations.
    Returns the full path to soffice, or None if not found.
    """
    path = shutil.which('soffice')
    if path:
        return path
    for known_path in _SOFFICE_KNOWN_PATHS:
        if os.path.isfile(known_path) and os.access(known_path, os.X_OK):
            return known_path
    return None


def _check_soffice_available(purpose: str = 'use slide image extraction') -> Optional[str]:
    """Check if LibreOffice/OpenOffice soffice binary is available.

    Returns None if available, or an error message string if not.
    """
    if _find_soffice() is None:
        return (
            'LibreOffice/OpenOffice (soffice) is not installed or not found. '
            f'Install it to {purpose}:\n'
            '- Ubuntu/Debian: sudo apt install libreoffice\n'
            '- macOS: brew install --cask libreoffice\n'
            '- Windows: https://www.libreoffice.org/download/'
        )
    return None


# How often a running soffice conversion checks whether its call was cancelled.
SOFFICE_POLL_INTERVAL_SECONDS = 0.2
# How long to wait for output pipes to close after the soffice process tree is killed.
SOFFICE_REAP_TIMEOUT_SECONDS = 5


def _taskkill_path() -> str:
    """Return the full path of taskkill.exe, so a copy in the working directory is never run."""
    system_root = os.environ.get('SystemRoot') or os.environ.get('windir') or 'C:\\Windows'
    return ntpath.join(system_root, 'System32', 'taskkill.exe')


def _kill_process_tree(proc: 'subprocess.Popen[bytes]') -> None:
    """Kill a process and every process it started, then reap it.

    ``proc`` must have been started in its own session (POSIX) or process group
    (Windows). The tree is only signalled while ``proc`` has not been reaped: after that its
    pid may belong to an unrelated process.
    """
    try:
        if proc.returncode is None:
            if sys.platform == 'win32':
                # /T also ends the child processes soffice started.
                subprocess.run(  # nosec B603 - fixed command, pid is an int from Popen
                    [_taskkill_path(), '/F', '/T', '/PID', str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=SOFFICE_REAP_TIMEOUT_SECONDS,
                )
            else:
                os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning(f'Could not stop the soffice process tree, killing soffice only: {e}')
    with contextlib.suppress(OSError):
        proc.kill()
    try:
        proc.communicate(timeout=SOFFICE_REAP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        logger.warning('soffice output pipes did not close after the process tree was killed')
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=SOFFICE_REAP_TIMEOUT_SECONDS)


class SofficeConversionError(RuntimeError):
    """Raised when soffice fails, times out or writes no output, without its command line."""


@contextlib.contextmanager
def _short_soffice_errors() -> Iterator[None]:
    """Turn soffice failures into short error messages and log the details.

    The command line holds full temp and profile paths, which tool callers do
    not need, so it goes to the log and not into the error response.
    """
    try:
        yield
    except subprocess.CalledProcessError as e:
        stderr = e.stderr.decode(errors='replace') if isinstance(e.stderr, bytes) else e.stderr
        logger.error(f'soffice exited with {e.returncode}: command={e.cmd!r} stderr={stderr!r}')
        raise SofficeConversionError(
            f'soffice could not convert the file (exit {e.returncode})'
        ) from e
    except subprocess.TimeoutExpired as e:
        logger.error(f'soffice timed out after {e.timeout} seconds: command={e.cmd!r}')
        raise SofficeConversionError(
            f'soffice did not finish converting the file within {e.timeout:g} seconds'
        ) from e
    except FileNotFoundError as e:
        logger.error(f'soffice produced no converted file: {e}')
        raise SofficeConversionError('soffice did not produce a converted file') from e


# Settings written into each throwaway soffice profile before soffice starts, as
# (configuration path, property, value). Macros never run, links to locations
# that are not trusted are blocked, and Writer never updates links on load.
# Impress has no link update setting.
_SOFFICE_PROFILE_SETTINGS = (
    ('/org.openoffice.Office.Common/Security/Scripting', 'DisableMacrosExecution', 'true'),
    ('/org.openoffice.Office.Common/Security/Scripting', 'MacroSecurityLevel', '3'),
    ('/org.openoffice.Office.Common/Security/Scripting', 'BlockUntrustedRefererLinks', 'true'),
    # 0 is never, as in com.sun.star.document.LinkUpdateModes.NEVER.
    ('/org.openoffice.Office.Writer/Content/Update', 'Link', '0'),
)


def _write_soffice_profile_settings(profile_dir: str) -> None:
    """Write ``_SOFFICE_PROFILE_SETTINGS`` as the profile's user/registrymodifications.xcu."""
    items = ''.join(
        f'<item oor:path="{path}"><prop oor:name="{name}" oor:op="fuse">'
        f'<value>{value}</value></prop></item>\n'
        for path, name, value in _SOFFICE_PROFILE_SETTINGS
    )
    user_dir = Path(profile_dir) / 'user'
    user_dir.mkdir()
    (user_dir / 'registrymodifications.xcu').write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<oor:items xmlns:oor="http://openoffice.org/2001/registry" '
        'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
        f'{items}</oor:items>\n',
        encoding='utf-8',
    )


def _convert_to_pdf_with_soffice(
    file_path: str,
    temp_dir: str,
    timeout_seconds: Optional[int] = None,
    cancel: Optional[_CancelToken] = None,
) -> str:
    """Convert a PPTX file to PDF using LibreOffice/OpenOffice headless mode."""
    return _convert_with_soffice(file_path, temp_dir, 'pdf', timeout_seconds, cancel)


def _convert_with_soffice(
    file_path: str,
    temp_dir: str,
    target_format: str,
    timeout_seconds: Optional[int] = None,
    cancel: Optional[_CancelToken] = None,
) -> str:
    """Convert a file to ``target_format`` using LibreOffice/OpenOffice headless mode.

    ``target_format`` is a file extension without the dot, such as 'pdf' or 'docx'.
    soffice runs in its own process group. If it exceeds ``timeout_seconds`` or
    ``cancel`` fires, the whole process tree is killed, including processes
    soffice started, before TimeoutExpired or WorkCancelledError is raised.
    """
    if timeout_seconds is None:
        timeout_seconds = _get_soffice_timeout()
    soffice_path = _find_soffice()
    if not soffice_path:
        raise RuntimeError('soffice binary not found')
    _check_cancelled(cancel)
    # A throwaway user profile per conversion keeps runs apart from each other and
    # from a LibreOffice the user has open, which would otherwise make soffice
    # hand the job to that instance and exit without converting.
    profile_dir = tempfile.mkdtemp(prefix='docloader_soffice_profile_')
    try:
        _write_soffice_profile_settings(profile_dir)
        return _run_soffice_conversion(
            soffice_path, file_path, temp_dir, target_format, profile_dir, timeout_seconds, cancel
        )
    finally:
        shutil.rmtree(profile_dir, ignore_errors=True)


def _run_soffice_conversion(
    soffice_path: str,
    file_path: str,
    temp_dir: str,
    target_format: str,
    profile_dir: str,
    timeout_seconds: int,
    cancel: Optional[_CancelToken],
) -> str:
    """Run one soffice conversion with ``profile_dir`` as its user profile."""
    cmd = [
        soffice_path,
        f'-env:UserInstallation={Path(profile_dir).as_uri()}',
        '--headless',
        '--norestore',
        '--nolockcheck',
        '--convert-to',
        target_format,
        file_path,
        '--outdir',
        temp_dir,
    ]
    # Start soffice in its own group so the whole tree can be killed together.
    proc = subprocess.Popen(  # nosec B603 - fixed command with no shell=True, args are not user-controlled
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == 'win32' else 0,
        start_new_session=sys.platform != 'win32',
    )
    deadline = time.monotonic() + timeout_seconds
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(cmd, timeout_seconds)
            try:
                stdout, stderr = proc.communicate(
                    timeout=min(SOFFICE_POLL_INTERVAL_SECONDS, remaining)
                )
                break
            except subprocess.TimeoutExpired:
                _check_cancelled(cancel)
    except BaseException:
        _kill_process_tree(proc)
        raise
    if proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, cmd, output=stdout, stderr=stderr)
    output_path = os.path.join(temp_dir, f'{Path(file_path).stem}.{target_format}')
    if not os.path.isfile(output_path):
        raise FileNotFoundError(
            f'{target_format.upper()} file not found after soffice conversion: {output_path}'
        )
    return output_path


class UnsafeOutputPathError(PermissionError):
    """Raised when a slide output path is not safe to write to."""


# Prefix for the temporary files slides are written to before being moved
# into place. Hidden, and distinct from the final slide_N names.
_SLIDE_TEMP_PREFIX = '.docloader_slide_'

# Windows reparse tags with this bit set are "name surrogates" (symbolic
# links, junctions/mount points): they redirect to another location. Other
# reparse points (for example cloud file placeholders) do not, and are allowed.
_REPARSE_TAG_NAME_SURROGATE = 0x20000000


def _is_link_or_reparse_point(st: os.stat_result) -> bool:
    """Return True if an lstat result is a symlink or a redirecting reparse point."""
    if stat.S_ISLNK(st.st_mode):
        return True
    attributes = getattr(st, 'st_file_attributes', 0)
    reparse_flag = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
    if attributes & reparse_flag:
        return bool(getattr(st, 'st_reparse_tag', 0) & _REPARSE_TAG_NAME_SURROGATE)
    return False


def _supports_fd_relative_writes() -> bool:
    """Return True if the OS supports no-follow, directory-relative file operations."""
    # os.replace shares its implementation with os.rename, but CPython lists only
    # os.rename in os.supports_dir_fd. Checking os.replace here would always fail.
    return (
        hasattr(os, 'O_NOFOLLOW')
        and hasattr(os, 'O_DIRECTORY')
        and {os.open, os.mkdir, os.stat, os.unlink, os.rename} <= os.supports_dir_fd
    )


def _resolve_output_dir(output_dir: str) -> tuple[Path, Path]:
    """Resolve the output directory once and re-check it is inside the base directory.

    Returns:
        A ``(base_dir, resolved_output_dir)`` tuple of resolved paths.
    """
    base_dir = _get_base_directory()
    resolved = Path(output_dir).resolve()
    try:
        resolved.relative_to(base_dir)
    except ValueError:
        logger.warning(
            f'Output dir outside base directory blocked: {output_dir} -> {resolved}, '
            f'base directory {base_dir}'
        )
        raise UnsafeOutputPathError(
            'Access denied: output directory outside allowed directory'
        ) from None
    return base_dir, resolved


# Mode for output directories this tool creates (the umask still applies).
_OUTPUT_DIR_MODE = 0o755


def _open_output_dir_fd(base_dir: Path, resolved_dir: Path) -> int:
    """Create (if needed) and open the output directory without following links.

    Walks from the base directory one component at a time, opening each with
    O_NOFOLLOW relative to its parent's descriptor, so a component replaced by
    a symlink after validation is refused rather than followed.
    """
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_CLOEXEC', 0)
    fd = os.open(base_dir, flags)
    try:
        for part in resolved_dir.relative_to(base_dir).parts:
            with contextlib.suppress(FileExistsError):
                os.mkdir(part, _OUTPUT_DIR_MODE, dir_fd=fd)
            try:
                next_fd = os.open(part, flags | os.O_NOFOLLOW, dir_fd=fd)
            except OSError:
                st = os.stat(part, dir_fd=fd, follow_symlinks=False)
                if _is_link_or_reparse_point(st):
                    raise UnsafeOutputPathError(
                        'Access denied: output directory path contains a symbolic link'
                    ) from None
                raise
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _prepare_output_dir_path(base_dir: Path, resolved_dir: Path) -> None:
    """Portable fallback: create the output directory and verify it has no links.

    Used where directory-relative, no-follow operations are not available
    (for example Windows).
    """
    # os.makedirs applies `mode` only to the last directory, so create each one.
    current = base_dir
    for part in resolved_dir.relative_to(base_dir).parts:
        current = current / part
        with contextlib.suppress(FileExistsError):
            os.mkdir(current, _OUTPUT_DIR_MODE)
    _verify_output_dir_path(base_dir, resolved_dir)


def _verify_output_dir_path(base_dir: Path, resolved_dir: Path) -> None:
    """Portable fallback: check that no component of the output directory is a link.

    Run when the directory is prepared and again before each slide write, to
    narrow the window in which a component could be swapped. Path-based APIs
    cannot close that window fully.
    """
    current = base_dir
    for part in resolved_dir.relative_to(base_dir).parts:
        current = current / part
        if _is_link_or_reparse_point(os.lstat(current)):
            raise UnsafeOutputPathError(
                'Access denied: output directory path contains a symbolic link'
            )
    if resolved_dir.resolve(strict=True) != resolved_dir:
        raise UnsafeOutputPathError('Access denied: output directory changed during extraction')


def _check_slide_target(name: str, dir_fd: Optional[int], dir_path: Path) -> None:
    """Refuse to write a slide whose final path already exists as a link."""
    try:
        if dir_fd is not None:
            st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        else:
            st = os.lstat(dir_path / name)
    except FileNotFoundError:
        return
    if _is_link_or_reparse_point(st):
        raise UnsafeOutputPathError(
            f'Access denied: {name} in output directory is a symbolic link'
        )


def _write_slide(
    page,
    name: str,
    image_format: str,
    dir_fd: Optional[int],
    dir_path: Path,
    base_dir: Optional[Path] = None,
):
    """Write one slide image safely.

    The image is saved to a new, exclusively created temporary file in the
    output directory and then atomically moved onto the final name. A link
    placed at the final name after the check is replaced, not followed.
    """
    if dir_fd is None and base_dir is not None:
        _verify_output_dir_path(base_dir, dir_path)
    _check_slide_target(name, dir_fd, dir_path)
    temp_name = f'{_SLIDE_TEMP_PREFIX}{secrets.token_hex(8)}.tmp'
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_CLOEXEC', 0)
        | getattr(os, 'O_BINARY', 0)
    )
    if dir_fd is not None:
        fd = os.open(temp_name, flags, 0o666, dir_fd=dir_fd)
    else:
        fd = os.open(dir_path / temp_name, flags, 0o666)
    try:
        with os.fdopen(fd, 'wb') as temp_file:
            page.save(temp_file, image_format)
        if dir_fd is not None:
            os.replace(temp_name, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        else:
            if base_dir is not None:
                _verify_output_dir_path(base_dir, dir_path)
            os.replace(dir_path / temp_name, dir_path / name)
    except BaseException:
        with contextlib.suppress(OSError):
            if dir_fd is not None:
                os.unlink(temp_name, dir_fd=dir_fd)
            else:
                os.unlink(dir_path / temp_name)
        raise


def _remove_slides(
    names: List[str], dir_fd: Optional[int], dir_path: Path, base_dir: Path
) -> None:
    """Best-effort removal of slides written by a failed extraction."""
    if dir_fd is None:
        try:
            _verify_output_dir_path(base_dir, dir_path)
        except OSError:
            return
    for name in names:
        with contextlib.suppress(OSError):
            if dir_fd is not None:
                os.unlink(name, dir_fd=dir_fd)
            else:
                os.unlink(dir_path / name)


def _extract_slides_sync(
    file_path: str,
    output_dir: str,
    dpi: int = 200,
    output_format: str = 'png',
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    cancel: Optional[_CancelToken] = None,
) -> List[str]:
    """Synchronous slide extraction for thread pool execution.

    Converts PPTX to PDF via soffice, then PDF pages to images via pdf2image.
    For PDF input, converts pages to images directly.

    Slides are written only inside the resolved output directory, which must
    be inside the base directory. Existing symlinks at slide paths are refused.

    If ``cancel`` fires, no further slide is started and the slides this call
    wrote are removed before WorkCancelledError propagates. This happens as the
    worker stops, so shortly after the caller's timeout error is returned.
    """
    suffix = Path(file_path).suffix.lower()
    temp_dir = None
    dir_fd = None
    try:
        _check_cancelled(cancel)
        if suffix in {'.pptx', '.ppt'}:
            temp_dir = tempfile.mkdtemp(prefix='docloader_soffice_')
            with _short_soffice_errors():
                pdf_path = _convert_to_pdf_with_soffice(
                    file_path, temp_dir, timeout_seconds, cancel
                )
        elif suffix == '.pdf':
            pdf_path = file_path
        else:
            raise ValueError(f'Unsupported file type for slide extraction: {suffix}')

        base_dir, resolved_dir = _resolve_output_dir(output_dir)
        if _supports_fd_relative_writes():
            dir_fd = _open_output_dir_fd(base_dir, resolved_dir)
        else:
            _prepare_output_dir_path(base_dir, resolved_dir)

        _check_cancelled(cancel)
        pages = convert_from_path(pdf_path, dpi=dpi, timeout=timeout_seconds)
        _check_cancelled(cancel)
        names = [f'slide_{i + 1}.{output_format}' for i in range(len(pages))]
        # Check every target before writing any, so a refused link does not
        # leave a partial set of slides behind.
        for name in names:
            _check_slide_target(name, dir_fd, resolved_dir)

        written = []
        try:
            for page, name in zip(pages, names):
                _check_cancelled(cancel)
                _write_slide(page, name, output_format.upper(), dir_fd, resolved_dir, base_dir)
                written.append(name)
            if cancel is not None:
                cancel.finish()
        except BaseException:
            # An error response reports no slides, so remove the ones this call wrote.
            _remove_slides(written, dir_fd, resolved_dir, base_dir)
            raise
        return [os.path.join(output_dir, name) for name in written]
    finally:
        if dir_fd is not None:
            os.close(dir_fd)
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


@mcp.tool()
async def extract_slides_as_images(
    ctx: Context,
    file_path: str = Field(..., description='Path to a PPTX, PPT, or PDF file'),
    output_dir: str = Field(..., description='Directory to save extracted slide images'),
    dpi: int = Field(200, description='Image resolution in DPI (default: 200)', ge=72, le=600),
    timeout_seconds: int = Field(
        120, description='Timeout in seconds (min: 5, max: 300)', ge=5, le=300
    ),
) -> SlidesExtractionResponse:
    """Extract slides/pages as individual PNG images from PPTX, PPT, or PDF files.

    Requires LibreOffice (soffice) for PPTX/PPT conversion and poppler-utils
    (pdftoppm) for PDF-to-image rendering. Use read_image to view individual
    slide images from the output.
    """
    # Check soffice availability for presentation files
    suffix = Path(file_path).suffix.lower()
    if suffix == '.ppt' and _legacy_office_conversion_disabled():
        return SlidesExtractionResponse(
            status='error',
            slide_count=0,
            file_path=file_path,
            output_dir='',
            error_message=_legacy_conversion_disabled_message(suffix),
        )
    if suffix in {'.pptx', '.ppt'}:
        soffice_error = _check_soffice_available()
        if soffice_error:
            return SlidesExtractionResponse(
                status='error',
                slide_count=0,
                file_path=file_path,
                output_dir='',
                error_message=soffice_error,
            )

    # Validate file path
    validation_error = validate_file_path(ctx, file_path)
    if validation_error:
        return SlidesExtractionResponse(
            status='error',
            slide_count=0,
            file_path=file_path,
            output_dir='',
            error_message=validation_error,
        )

    # Validate output directory against base directory
    output_dir_error = validate_output_dir(output_dir)
    if output_dir_error:
        return SlidesExtractionResponse(
            status='error',
            slide_count=0,
            file_path=file_path,
            output_dir='',
            error_message=output_dir_error,
        )

    try:
        slide_files = await _run_with_timeout(
            _extract_slides_sync,
            file_path,
            output_dir,
            dpi,
            'png',
            timeout_seconds,
            timeout_seconds=timeout_seconds,
        )
        return SlidesExtractionResponse(
            status='success',
            slide_images=slide_files,
            slide_count=len(slide_files),
            file_path=file_path,
            output_dir=output_dir,
            error_message=None,
        )
    except UnsafeOutputPathError as e:
        error_msg = str(e)
        logger.warning(f'Slide extraction refused for {output_dir}: {error_msg}')
        await ctx.error(error_msg)
        return SlidesExtractionResponse(
            status='error',
            slide_count=0,
            file_path=file_path,
            output_dir='',
            error_message=error_msg,
        )
    except asyncio.TimeoutError:
        error_msg = f'Slide extraction timed out after {timeout_seconds} seconds for {file_path}'
        logger.error(error_msg)
        await ctx.error(error_msg)
        return SlidesExtractionResponse(
            status='error',
            slide_count=0,
            file_path=file_path,
            output_dir='',
            error_message=error_msg,
        )
    except Exception as e:
        error_msg = f'Error extracting slides from {file_path}: {str(e)}'
        logger.error(error_msg)
        await ctx.error(error_msg)
        return SlidesExtractionResponse(
            status='error',
            slide_count=0,
            file_path=file_path,
            output_dir='',
            error_message=error_msg,
        )


def main():
    """Main entry point for the MCP server."""
    mcp.run()


if __name__ == '__main__':
    main()

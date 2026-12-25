# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- `read_document` now reads legacy binary Word (`.doc`) and PowerPoint (`.ppt`)
  files. markitdown has no reader for them, so every such file failed with
  "No converter attempted a conversion". They are now converted to DOCX or PPTX
  with LibreOffice (soffice) and then read. Without LibreOffice, the error says
  that it is needed. `.doc` and `.ppt` files that are really DOCX or PPTX are
  read as before (#5313). soffice converts a private copy of the bytes that
  were checked, runs headless with a throwaway profile that has macros and
  link updates turned off, and reports failures without its command line.
  `DISABLE_LEGACY_OFFICE_CONVERSION` turns legacy conversion off, also for
  `.ppt` files in `extract_slides_as_images`.
- `read_document` now says when a PDF needs a password to open. It used to
  return `Error reading PDF file <path>: ` with nothing after the colon.
  PDFs that only restrict copying or printing are read as before.
- `extract_slides_as_images` now writes slide images only inside the resolved
  output directory under `DOCUMENT_BASE_DIR`. Each slide is written to a new
  temporary file in that directory and then moved into place.
- `extract_slides_as_images` now removes the slides it already wrote when it
  fails partway, so an error response matches an output directory with no new
  slides (#5082).
- When a tool times out, its background work now stops at the next page or
  step instead of running on. `extract_slides_as_images` writes no further
  slides after a timeout and removes the ones it wrote, and the PDF to image
  step uses its own `timeout` (#5083). The timeout error is returned right
  away and the cleanup completes as the worker stops, shortly after. A single
  markitdown conversion cannot be stopped partway, and the PDF to image
  timeout counts from when poppler starts.
- `extract_slides_as_images` now stops the soffice conversion when the tool
  times out or the call is cancelled. soffice runs in its own process group and
  the whole process tree, including any process it started, is killed before the
  conversion's temporary folder is removed. A conversion that finishes, or that
  fails or exceeds `SOFFICE_TIMEOUT_SECONDS`, behaves as before (#5104).
- `read_image` now rejects files that are not images. It used to accept any
  type `read_document` supports and return, for example, a PDF as an image
  with MIME type `application/pdf`.
- `read_document` now returns an error when the file is not the kind that
  `file_type` names. It used to return `success` with empty content for an
  image, and a PDF parser error for a Word file read with `file_type='pdf'`.
  The error names the `file_type` to use, or `read_image` for an image (#5249).
- `read_document` now keeps the words of a PDF apart when they are separated by
  small gaps instead of space characters, as in many LaTeX papers. It used to
  return text like "Theinvoiceisdue". The gap that starts a new word now depends
  on the font size, so text with letter spacing wider than about 0.15 em can now
  be split into single letters at any size. Before, this depended on the size:
  text with 0.2 em spacing was split at 24 pt, but not at 12 pt or below. This
  needs pdfplumber 0.10.4 or later.

### Changed
- `read_document` now returns an error when a supported document's extension
  does not match `file_type`. A PDF read with `file_type='docx'` or
  `file_type='xlsx'` used to be converted anyway; call it with
  `file_type='pdf'` instead (#5249).
- `extract_slides_as_images` now returns an error if a slide file path in the
  output directory already exists as a symlink. Output file names, image
  content, and the response format are unchanged.

## [1.0.21] - 2026-09-01

### Security
- Fixed a path containment bypass in the `DOCUMENT_BASE_DIR` sandbox (CVE pending).
  `_get_base_directory()` previously returned the filesystem root (`/`) whenever
  the ambient `CI`, `GITHUB_ACTIONS`, or `PYTEST_CURRENT_TEST` environment
  variables were present, silently disabling path containment for
  `read_document`, `read_image`, and `extract_slides_as_images`. Because CI
  platforms set these variables unconditionally, standard CI/CD deployments lost
  the sandbox with no log warning, leaving only the file-extension allowlist as a
  guard. The sandbox is now always enforced: file access is restricted to
  `DOCUMENT_BASE_DIR` when set, otherwise the current working directory, with no
  environment-based bypass.
- Base directory paths are now resolved to canonical (symlink-free) form before
  containment checks.

### Fixed
- Deployments relying on the default (current working directory) sandbox no
  longer have it disabled when running under CI. Deployments that need broader
  access must set `DOCUMENT_BASE_DIR` explicitly.

## [1.0.0] - 2025-09-10

### Added
- Initial public release of Document Loader MCP Server for AWS Labs MCP repository
- PDF text extraction using pdfplumber
- Word document processing (DOCX/DOC) using markitdown
- Excel spreadsheet reading (XLSX/XLS) using markitdown
- PowerPoint presentation processing (PPTX/PPT) using markitdown
- Image loading support for PNG, JPG, JPEG, GIF, BMP, TIFF, WEBP formats
- Comprehensive test suite with sample document generation
- FastMCP framework integration for MCP protocol support

### Features
- `read_document`: Unified document processing tool supporting PDF, Word, Excel, and PowerPoint formats
- `read_image`: Load and display image files for LLM analysis

### Technical Details
- Built with FastMCP framework for MCP protocol compliance
- Uses pdfplumber for reliable PDF text extraction
- Uses markitdown library for Office document conversion
- Supports Python 3.10+ with comprehensive error handling
- Includes automated test generation for validation

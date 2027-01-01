# Document Loader MCP Server

Model Context Protocol (MCP) server for document parsing and content extraction

This MCP server provides tools to parse and extract content from various document formats including PDF, Word documents, Excel spreadsheets, PowerPoint presentations, and images.

## Features

- **PDF Text Extraction**: Extract text content from PDF files using pdfplumber
- **Word Document Processing**: Convert DOCX/DOC files to markdown using markitdown
- **Excel Spreadsheet Reading**: Parse XLSX/XLS files and convert to markdown
- **PowerPoint Presentation Processing**: Extract content from PPTX/PPT files
- **Image Loading**: Load and display various image formats (PNG, JPG, GIF, BMP, TIFF, WEBP)
- **Slide Image Extraction**: Extract individual slides/pages as PNG images from PPTX, PPT, or PDF files using LibreOffice and poppler

## Prerequisites

### Installation Requirements

1. Install `uv` from [Astral](https://docs.astral.sh/uv/getting-started/installation/) or the [GitHub README](https://github.com/astral-sh/uv#installation)
2. Install Python 3.10 or newer using `uv python install 3.10` (or a more recent version)

### Optional: Slide Image Extraction and Legacy Office Files

The `extract_slides_as_images` tool, and `read_document` for legacy binary `.doc` and `.ppt` files, require external system packages:

- **LibreOffice** (for PPTX/PPT → PDF conversion, and DOC/PPT → DOCX/PPTX conversion before reading):
  - Ubuntu/Debian: `sudo apt install libreoffice`
  - macOS: `brew install --cask libreoffice`
  - Windows: [Download from libreoffice.org](https://www.libreoffice.org/download/)
- **poppler-utils** (for PDF → image rendering):
  - Ubuntu/Debian: `sudo apt install poppler-utils`
  - macOS: `brew install poppler`
  - Windows: [Download from GitHub](https://github.com/oschwartz10612/poppler-windows/releases) and add to PATH

## Installation

| Kiro | Cursor | VS Code |
|:----:|:------:|:-------:|
| [![Add to Kiro](https://kiro.dev/images/add-to-kiro.svg)](https://kiro.dev/launch/mcp/add?name=awslabs.document-loader-mcp-server&config=%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22awslabs.document-loader-mcp-server%40latest%22%5D%2C%22env%22%3A%7B%22FASTMCP_LOG_LEVEL%22%3A%22ERROR%22%7D%7D) | [![Install MCP Server](https://cursor.com/deeplink/mcp-install-light.svg)](https://cursor.com/en/install-mcp?name=awslabs.document-loader-mcp-server&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJhd3NsYWJzLmRvY3VtZW50LWxvYWRlci1tY3Atc2VydmVyQGxhdGVzdCJdLCJlbnYiOnsiRkFTVE1DUF9MT0dfTEVWRUwiOiJFUlJPUiJ9LCJkaXNhYmxlZCI6ZmFsc2UsImF1dG9BcHByb3ZlIjpbXX0%3D) | [![Install on VS Code](https://img.shields.io/badge/Install_on-VS_Code-FF9900?style=flat-square&logo=visualstudiocode&logoColor=white)](https://insiders.vscode.dev/redirect/mcp/install?name=Document%20Loader%20MCP%20Server&config=%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22awslabs.document-loader-mcp-server%40latest%22%5D%2C%22env%22%3A%7B%22FASTMCP_LOG_LEVEL%22%3A%22ERROR%22%7D%2C%22disabled%22%3Afalse%2C%22autoApprove%22%3A%5B%5D%7D) |

Configure the MCP server in your MCP client configuration:

```json
{
  "mcpServers": {
    "awslabs.document-loader-mcp-server": {
      "command": "uvx",
      "args": ["awslabs.document-loader-mcp-server@latest"],
      "env": {
        "FASTMCP_LOG_LEVEL": "ERROR"
      },
      "disabled": false,
      "autoApprove": []
    }
  }
}
```

For Kiro MCP configuration, see the [Kiro IDE documentation](https://kiro.dev/docs/mcp/configuration/) or the [Kiro CLI documentation](https://kiro.dev/docs/cli/mcp/configuration/) for details.

For global configuration, edit `~/.kiro/settings/mcp.json`. For project-specific configuration, edit `.kiro/settings/mcp.json` in your project directory.

## Available Tools

- `read_document`: Extract content from various document formats by specifying file_path and file_type ('pdf', 'docx', 'doc', 'xlsx', 'xls', 'pptx', 'ppt'). Legacy binary `.doc` and `.ppt` files are converted with [LibreOffice](https://www.libreoffice.org/) first, so reading them requires LibreOffice. Each conversion runs headless on a private copy of the file, with a throwaway LibreOffice profile that has macros and link updates turned off; set `DISABLE_LEGACY_OFFICE_CONVERSION` to turn it off
- `read_image`: Load image files for LLM viewing and analysis. BMP and TIFF files are converted to PNG, because models such as Claude accept only PNG, JPEG, GIF and WEBP. A TIFF with several pages, or with signed, 32-bit or floating-point pixels, returns an error
- `extract_slides_as_images`: Extract slides/pages as individual PNG images from PPTX, PPT, or PDF files. Requires [LibreOffice](https://www.libreoffice.org/) (for PPTX/PPT) and [poppler-utils](https://poppler.freedesktop.org/) (for PDF-to-image rendering)

## Environment Variables

- `FASTMCP_LOG_LEVEL`: Set logging level (ERROR, INFO, DEBUG)
- `MAX_FILE_SIZE_MB`: Maximum allowed file size in megabytes (default: 50). Must be a positive integer.
- `DISABLE_LEGACY_OFFICE_CONVERSION`: Set to `true`, `1`, `yes` or `on` to stop LibreOffice from running on legacy binary `.doc` and `.ppt` files, in `read_document` and in `extract_slides_as_images`. Those calls then return an error; DOCX, PPTX and the other formats are unaffected. `false`, `0`, `no`, `off` or unset leave conversion on (the default). Any other value turns conversion off and logs a warning.
- `DOCUMENT_BASE_DIR`: Base directory that constrains all file access (`read_document`, `read_image`, and both the input and output paths of `extract_slides_as_images`). Every resolved path must be inside this directory or the request is denied. Defaults to the current working directory. Set it explicitly (e.g. `/var/app/documents`) to define your sandbox. The sandbox is always enforced — there is no automatic bypass, including under CI (`CI`, `GITHUB_ACTIONS`) or test (`PYTEST_CURRENT_TEST`) environments.

## Development

### Setup

```bash
# Clone the repository
git clone https://github.com/awslabs/mcp.git
cd mcp/src/document-loader-mcp-server

# Install dependencies
uv sync

# Install in development mode
uv pip install -e .
```

### Testing

```bash
# Run tests
uv run pytest

# Run with coverage
uv run pytest --cov=awslabs.document_loader_mcp_server
```

The test suite includes:

- Server functionality validation
- Document parsing tests with generated sample files
- Error handling verification

### Sample Documents

The test suite automatically generates sample documents for testing:

- PDF with multi-page content
- DOCX with formatted text and lists
- XLSX with multiple sheets and data
- PPTX with slides and content
- Various image formats

## Docker

You can also run this server in a Docker container. The image speaks MCP over
**stdio** (the Dockerfile does not expose an HTTP port), so use `--interactive`
and omit `-p`. Mount a host docs folder so tools can see files, and set
`DOCUMENT_BASE_DIR` to that mount (paths you pass to tools are container paths like `/docs/report.pdf`). Add `:ro` to the mount if you only read documents;
leave it writable for `extract_slides_as_images`.

```bash
docker build -t awslabs/document-loader-mcp-server .
docker run --rm --interactive \
  -v "$PWD/docs:/docs" \
  -e DOCUMENT_BASE_DIR=/docs \
  -e FASTMCP_LOG_LEVEL=ERROR \
  awslabs/document-loader-mcp-server
```

Example MCP client config:

```json
{
  "mcpServers": {
    "awslabs.document-loader-mcp-server": {
      "command": "docker",
      "args": [
        "run", "--rm", "--interactive",
        "-v", "/path/to/docs:/docs",
        "-e", "DOCUMENT_BASE_DIR=/docs",
        "-e", "FASTMCP_LOG_LEVEL=ERROR",
        "awslabs/document-loader-mcp-server"
      ]
    }
  }
}
```

## License

This project is licensed under the Apache License 2.0 - see the [LICENSE](https://github.com/awslabs/mcp/blob/main/src/document-loader-mcp-server/LICENSE) file for details.

## Contributing

We welcome contributions! Please see [CONTRIBUTING.md](https://github.com/awslabs/mcp/blob/main/CONTRIBUTING.md) for details.

## Support

For issues and questions, please use the [GitHub issue tracker](https://github.com/awslabs/mcp/issues).

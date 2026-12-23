# Migration Guide: AWS Knowledge MCP Server to AWS MCP Server

This guide helps you migrate from the AWS Knowledge MCP Server (`https://knowledge-mcp.global.api.aws`) to the [AWS MCP Server](https://docs.aws.amazon.com/agent-toolkit/latest/userguide/getting-started-aws-mcp-server.html), part of the Agent Toolkit for AWS.

## Why We're Deprecating

The AWS MCP Server is a managed remote MCP server that includes the same five AWS knowledge tools. It also adds AWS API access through `run_script`, which runs with your own IAM credentials. That gives you one server for documentation, skills, regional availability and AWS API calls. Running both servers at once exposes two copies of each knowledge tool, and the [AWS MCP Server setup guide](https://docs.aws.amazon.com/agent-toolkit/latest/userguide/getting-started-aws-mcp-server.html) recommends removing the AWS Knowledge MCP Server from your MCP client configuration to avoid tool conflicts.

## Installing the Replacement

Follow [Setting up the AWS MCP Server](https://docs.aws.amazon.com/agent-toolkit/latest/userguide/getting-started-aws-mcp-server.html). It covers every supported client and Region. The AWS MCP Server supports two authentication methods.

### Option A: OAuth

Connect directly, with no local proxy. Your MCP client opens a browser window to AWS Sign-in on first use. Your IAM role or user needs the `AWSMCPSignInOAuthAccessPolicy` managed policy. For example, in Kiro CLI:

```bash
kiro-cli mcp add --name aws-mcp --url https://aws-mcp.us-east-1.api.aws/mcp
```

Some clients, such as Cursor, Claude Desktop, Kiro IDE and Visual Studio Code, need `?oauth=initialize` appended to the URL. The setup guide lists which clients need it.

### Option B: SigV4 with the MCP Proxy for AWS

Use the [MCP Proxy for AWS](https://github.com/aws/mcp-proxy-for-aws) with your AWS CLI credentials:

```json
{
  "mcpServers": {
    "aws-mcp": {
      "command": "uvx",
      "args": [
        "mcp-proxy-for-aws-cli@latest",
        "https://aws-mcp.us-east-1.api.aws/mcp",
        "--metadata", "AWS_REGION=us-west-2"
      ]
    }
  }
}
```

### Using the knowledge tools without AWS credentials

The AWS Knowledge MCP Server needed no authentication. If you only use documentation search and skills, and don't have or want AWS credentials, add `--skip-auth` to the proxy `args`:

```json
{
  "mcpServers": {
    "aws-mcp": {
      "command": "uvx",
      "args": [
        "mcp-proxy-for-aws-cli@latest",
        "https://aws-mcp.us-east-1.api.aws/mcp",
        "--skip-auth"
      ]
    }
  }
}
```

With `--skip-auth`, the proxy sends unsigned requests when it finds no AWS credentials, and still signs requests when credentials are available. Without credentials, only the features that don't require authentication work, such as documentation search and skills. Tools that call AWS APIs in your account, such as `aws___run_script`, require credentials.

## Tool-by-Tool Migration

Each tool has a direct equivalent on the AWS MCP Server. The tool names carry an `aws___` prefix. Ask your agent the same questions; you don't need to change prompts.

| AWS Knowledge MCP Server tool | AWS MCP Server tool |
|---|---|
| `search_documentation` | `aws___search_documentation` |
| `read_documentation` | `aws___read_documentation` |
| `list_regions` | `aws___list_regions` |
| `get_regional_availability` | `aws___get_regional_availability` |
| `retrieve_skill` | `aws___retrieve_skill` |

`aws___search_documentation` searches AWS documentation, API references, best practices, service guides and skills. Use its topic filter to search skills only, as with the previous server. For details on every tool, see [Understanding the MCP Server tools](https://docs.aws.amazon.com/agent-toolkit/latest/userguide/understanding-mcp-server-tools.html).

## Workflow Change

### Before (AWS Knowledge MCP Server)

```json
{
  "mcpServers": {
    "aws-knowledge-mcp-server": {
      "url": "https://knowledge-mcp.global.api.aws",
      "type": "http"
    }
  }
}
```

### After (AWS MCP Server)

1. Remove the `aws-knowledge-mcp-server` entry from your MCP client configuration.
2. Add the AWS MCP Server using one of the options above.
3. Restart your MCP client and confirm that tools such as `aws___search_documentation` and `aws___retrieve_skill` are listed.

## Summary of Gaps

| Feature | Status | Workaround |
|---|---|---|
| Connect with a URL and no authentication or local software | Changed | Use OAuth (no local software, but requires AWS Sign-in), or the proxy with `--skip-auth` (no credentials, but requires `uvx`) |
| Single global endpoint (`knowledge-mcp.global.api.aws`) | Changed | Choose a Regional endpoint, such as `https://aws-mcp.us-east-1.api.aws/mcp`. The setup guide lists the supported Regions. |
| Strands Agents SDK documentation (strandsagents.com) in `search_documentation` and `read_documentation` | Not verified | The AWS MCP Server documentation describes `aws___read_documentation` as covering AWS documentation pages. Check whether Strands content is returned before relying on it. |
| Tool names | Changed | Tools are prefixed with `aws___` (for example, `aws___search_documentation`) |

## Removing the Old Server

Once you've verified the replacement meets your needs:

1. Remove `aws-knowledge-mcp-server` from your MCP configuration.
2. Restart your MCP client so the agent stops seeing duplicate knowledge tools.
3. This page will no longer receive updates.

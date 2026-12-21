# Contributing Guidelines

Thank you for your interest in contributing to our project. Whether it's a bug report, new feature, correction, or additional
documentation, we greatly value feedback and contributions from our community.

Please read through this document before submitting any issues or pull requests to ensure we have all the necessary
information to effectively respond to your bug report or contribution.

## Reporting Bugs/Feature Requests

We welcome you to use the GitHub issue tracker to report bugs or suggest features.

When filing an issue, please check existing open, or recently closed, issues to make sure somebody else hasn't already
reported the issue. Please try to include as much information as you can. Details like these are incredibly useful:

* A reproducible test case or series of steps
* The version of our code being used
* Any modifications you've made relevant to the bug
* Anything unusual about your environment or deployment
* How you use the server: your MCP client, how you run the server (for example `uvx`, pip or Docker), and what you use it for
* The impact: whether it blocks your work, any workaround you use, and whether it affects other people you know of (you don't need to name your company or customers)

Please report problems you have reproduced, and include the error output or logs. Remove credentials, session tokens, account IDs and customer data first.

## Contributing via Pull Requests

Contributions via pull requests are much appreciated. Before sending us a pull request, please ensure that:

1. You are working against the latest source on the *main* branch.
2. You check existing open, and recently merged, pull requests to make sure someone else hasn't addressed the problem already.
3. You open an issue first and link it from your pull request, unless your change is one of the exceptions in [Linking an issue](#linking-an-issue). For significant work, discuss the approach in the issue before you start - we would hate for your time to be wasted. A new MCP server always needs an RFC issue first, even if you're one of the exceptions.
4. You fill in the AI disclosure in the pull request template (see [Use of AI tools](#use-of-ai-tools)).

The [Developer guide](DEVELOPER_GUIDE.md) provides the steps to set up your dev environment and make sure your code is ready before you submit your pull request.

### Linking an issue

Put the issue number at the top of the pull request description, for example `Fixes #123` (use `Refs #123` if the pull request only partly addresses it). If there is no issue yet, open one with the matching issue template first. The issue tells us why the change is needed, so describe your use case and the impact as listed in [Reporting Bugs/Feature Requests](#reporting-bugsfeature-requests). If you create the issue another way, for example with `gh issue create`, include the same sections as the issue template.

If you open the pull request from the command line or with an AI agent (for example `gh pr create --body`), start from [.github/pull_request_template.md](.github/pull_request_template.md) so that the issue link, the AI disclosure and the contributor statement are included.

You don't need an issue for:

* typo fixes, and small fixes to documentation files such as a README or a page under `docusaurus/`. Tool descriptions, docstrings and prompts that a server sends to the model aren't documentation: they change how agents behave, so changes to them other than typo fixes need an issue;
* pull requests from the project's maintainers (`@awslabs/mcp-admins` and `@awslabs/mcp-maintainers`), and from a server's code owners, as listed in [.github/CODEOWNERS](.github/CODEOWNERS), when they change that server. This includes the shared files that go with the change, such as the server's line in `.github/CODEOWNERS`, `.secrets.baseline`, and the server's entries in `README.md` and `docusaurus/`;
* fixes for security problems that were reported privately and are coordinated with the maintainers (see [Security issue notifications](#security-issue-notifications));
* pull requests opened by the project's automation, such as Dependabot and the release pull requests from `awslabs-mcp`. These don't need an AI disclosure either.

If you have found a security problem, don't open a public issue or pull request. Report it as described in [Security issue notifications](#security-issue-notifications), and mention it in your report if you also have a fix.

Without an issue we can't tell how much a change matters, so maintainers and the server's code owners may close a pull request that doesn't link one and ask you to open an issue first.

### Special `./README.md` considerations for new MCP servers

When adding a new MCP server, you must update the README.md to include your server in the appropriate categories under "Available MCP Servers". Add it to both the "Browse by What You're Building" and "Browse by How You're Working" sections with a brief description that clearly explains its purpose. Include a link to the server's directory using the pattern `src/your-server-name/`. Ensure your server's description is consistent with the style of existing entries.

GitHub provides additional document on [forking a repository](https://help.github.com/articles/fork-a-repo/) and
[creating a pull request](https://help.github.com/articles/creating-a-pull-request/).

## Use of AI tools

You can use AI tools to help with your contribution: code, tests, issues and pull request descriptions. You are responsible for what you submit:

* In a pull request, fill in the AI disclosure section of the template: which tools you used, what you used them for, and how you checked the result. You don't need to mention spelling or grammar checkers, translation tools, or short code completions.
* Make sure you understand the change and can answer review questions about it yourself.
* Run the tests, and try the change in your own setup when it changes how a server behaves.
* In an issue, say if a tool found the problem, and include the steps you used to reproduce it. Report security problems privately (see [Security issue notifications](#security-issue-notifications)).

Maintainers and the server's code owners may close issues and pull requests that don't meet these expectations. For tips on working with AI coding assistants, see [VIBE_CODING_TIPS_TRICKS.md](VIBE_CODING_TIPS_TRICKS.md).

## Finding contributions to work on

Looking at the existing issues is a great way to find something to contribute on. As our projects, by default, use the default GitHub issue labels (enhancement/bug/duplicate/help wanted/invalid/question/wontfix), looking at any 'help wanted' issues is a great place to start.

## Code of Conduct

This project has adopted the [Amazon Open Source Code of Conduct](https://aws.github.io/code-of-conduct).
For more information see the [Code of Conduct FAQ](https://aws.github.io/code-of-conduct-faq) or contact
[opensource-codeofconduct@amazon.com](mailto:opensource-codeofconduct@amazon.com) with any additional questions or comments.

## Security issue notifications

If you discover a potential security issue in this project we ask that you notify AWS/Amazon Security via our [vulnerability reporting page](http://aws.amazon.com/security/vulnerability-reporting/). Please do **not** create a public GitHub issue or pull request.

## Licensing

See the [LICENSE](LICENSE) file for our project's licensing. We will ask you to confirm the licensing of your contribution.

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

"""Exercise CWL linting with the real validator and synthetic workflows."""

import pytest
from awslabs.aws_healthomics_mcp_server.tools.cwl_validation import _bundle_file
from awslabs.aws_healthomics_mcp_server.tools.workflow_linting import CWLWorkflowLinter
from schema_salad.exceptions import ValidationException


_WORKFLOW = 'cwlVersion: v1.2\nclass: Workflow\ninputs: []\noutputs: []\n'


@pytest.mark.asyncio
async def test_ignores_comment_documenting_cwl_include():
    """Allow examples in ordinary comments."""
    result = await CWLWorkflowLinter().lint_workflow(
        _WORKFLOW + '# Example only: $include: https://example.invalid/manual\nsteps: []\n'
    )
    assert result['status'] == 'success'
    assert 'Return code: 0' in result['raw_output']


@pytest.mark.asyncio
async def test_resolves_nested_step_and_include_in_bundle():
    """Load nested workflow resources from the supplied bundle."""
    result = await CWLWorkflowLinter().lint_workflow_bundle(
        {
            'main.cwl': _WORKFLOW
            + 'steps:\n  inner:\n    run: tools/echo.cwl\n    in: []\n    out: []\n',
            'tools/echo.cwl': (
                'cwlVersion: v1.2\nclass: CommandLineTool\nbaseCommand: echo\n'
                'inputs: []\noutputs: []\ndoc:\n  $include: note.txt\n'
            ),
            'tools/note.txt': 'Synthetic documentation.',
        },
        'main.cwl',
    )
    assert result['status'] == 'success'
    assert 'Return code: 0' in result['raw_output']


def test_cwl_resource_policy_rejects_remote_url(tmp_path):
    """Reject network URLs before accessing resources."""
    with pytest.raises(
        ValidationException, match='must remain within the workflow bundle directory'
    ):
        _bundle_file(tmp_path.resolve(), 'https://example.invalid/resource')


def test_cwl_resource_policy_rejects_percent_encoded_traversal(tmp_path):
    """Reject parent-directory traversal written as %2e%2e in a file URL."""
    root = tmp_path / 'bundle'
    root.mkdir()
    (tmp_path / 'outside.txt').touch()
    encoded = f'{root.as_uri()}/%2e%2e/outside.txt'
    with pytest.raises(
        ValidationException, match='must remain within the workflow bundle directory'
    ):
        _bundle_file(root.resolve(), encoded)


def test_cwl_resource_policy_rejects_neighbor_and_accepts_bundle_file(tmp_path):
    """Check canonical directory membership, not a prefix."""
    root = tmp_path / 'bundle'
    root.mkdir()
    local = root / 'nested name.cwl'
    local.touch()
    neighbor = tmp_path / 'bundle-other' / 'neighbor file.cwl'
    assert _bundle_file(root.resolve(), local.as_uri() + '#step') == local.resolve()
    with pytest.raises(
        ValidationException, match='must remain within the workflow bundle directory'
    ):
        _bundle_file(root.resolve(), neighbor.as_uri())


def test_cwl_resource_policy_rejects_symlink_outside_bundle(tmp_path):
    """Reject links resolving outside the bundle."""
    root = tmp_path / 'bundle'
    root.mkdir()
    neighbor = tmp_path / 'neighbor.txt'
    neighbor.touch()
    link = root / 'link.txt'
    try:
        link.symlink_to(neighbor)
    except OSError:
        pytest.skip('Creating symlinks is not allowed on this machine')
    with pytest.raises(
        ValidationException, match='must remain within the workflow bundle directory'
    ):
        _bundle_file(root.resolve(), link.as_uri())


@pytest.mark.asyncio
async def test_cwl_policy_error_does_not_echo_external_resource(tmp_path):
    """Reject a reference to a nonexistent synthetic file outside the bundle."""
    missing = tmp_path / 'not-created.txt'
    workflow = _WORKFLOW + f'doc:\n  $include: {missing.as_uri()}\nsteps: []\n'
    result = await CWLWorkflowLinter().lint_workflow(workflow)
    assert result['status'] == 'error'
    assert (
        result['message']
        == 'Path traversal detected in CWL import or include reference. '
        'File paths must remain within the workflow bundle directory.'
    )
    assert missing.name not in result['message']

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

"""Tests for Scanner."""

import io
import os
import pytest
import shutil
import subprocess
import time
import zipfile
from awslabs.security_agent_mcp_server import scanner as scanner_module
from awslabs.security_agent_mcp_server.scanner import GIT_SAFE_CONFIG, Scanner, _RepoGit
from awslabs.security_agent_mcp_server.state import StateManager
from botocore.exceptions import ClientError
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock, patch


@pytest.fixture
def mock_client():
    """Create a mock SecurityAgentClient."""
    client = MagicMock()
    client.upload_to_s3 = MagicMock(return_value='s3://bucket/key.zip')
    client.create_code_review = MagicMock(return_value={'codeReviewId': 'cr-123'})
    client.start_code_review_job = MagicMock(return_value={'codeReviewJobId': 'cj-456'})
    client.batch_get_code_review_jobs = MagicMock(
        return_value={'codeReviewJobs': [{'status': 'COMPLETED', 'steps': []}]}
    )
    client.list_findings = MagicMock(
        return_value={
            'findingsSummaries': [
                {'findingId': 'f-1', 'title': 'SQL Injection', 'riskLevel': 'CRITICAL'}
            ]
        }
    )
    client.batch_get_findings = MagicMock(
        return_value={
            'findings': [
                {
                    'findingId': 'f-1',
                    'name': 'SQL Injection',
                    'description': 'SQL injection vulnerability',
                    'riskLevel': 'CRITICAL',
                    'riskType': 'SQL_INJECTION',
                    'confidence': 'HIGH',
                    'status': 'ACTIVE',
                    'remediationCode': 'Use parameterized queries',
                    'codeLocations': [{'filePath': 'app.py', 'lineStart': 10, 'lineEnd': 15}],
                }
            ]
        }
    )
    client.stop_code_review_job = MagicMock(return_value={})
    client.start_code_review_job_with_diff = MagicMock(
        return_value={'codeReviewJobId': 'cj-diff-789'}
    )
    client.create_threat_model = MagicMock(return_value={'threatModelId': 'tm-123'})
    client.start_threat_model_job = MagicMock(return_value={'threatModelJobId': 'tmj-456'})
    client.batch_get_threat_model_jobs = MagicMock(
        return_value={'threatModelJobs': [{'status': 'COMPLETED'}]}
    )
    client.list_threats = MagicMock(
        return_value={'threats': [{'threatId': 't-1', 'severity': 'HIGH'}]}
    )
    client.batch_get_threats = MagicMock(
        return_value={
            'threats': [
                {
                    'threatId': 't-1',
                    'statement': 'Unauthenticated access to admin API',
                    'severity': 'HIGH',
                    'status': 'OPEN',
                    'stride': ['SPOOFING'],
                    'threatImpact': 'Account takeover',
                    'recommendation': 'Require authentication',
                    'impactedAssets': ['admin-api'],
                }
            ]
        }
    )
    client.get_agent_space = MagicMock(return_value={'agentSpaceId': 'as-test'})
    return client


@pytest.fixture
def mock_state(tmp_path, monkeypatch):
    """Create a StateManager with temp directory."""
    monkeypatch.setattr('awslabs.security_agent_mcp_server.state.STATE_DIR', tmp_path)
    monkeypatch.setattr(
        'awslabs.security_agent_mcp_server.state.CONFIG_FILE', tmp_path / 'config.json'
    )
    monkeypatch.setattr(
        'awslabs.security_agent_mcp_server.state.SCANS_FILE', tmp_path / 'scans.json'
    )
    sm = StateManager()
    sm.update_config(
        agent_space_id='as-test',
        service_role='arn:aws:iam::123:role/TestRole',
        s3_bucket='test-bucket',
        threat_model_s3_bucket='test-tm-bucket',
    )
    return sm


class TestScanner:
    """Tests for the Scanner class."""

    @pytest.mark.asyncio
    async def test_start_scan_success(self, mock_client, mock_state, tmp_path):
        """Starts a scan successfully."""
        scanner = Scanner(client=mock_client, state=mock_state)
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print("hello")')

        result = await scanner.start_scan(path=str(code_dir), title='test-scan')
        assert 'scan_id' in result
        assert 'job_id' in result
        mock_client.upload_to_s3.assert_called_once()
        mock_client.create_code_review.assert_called_once()
        mock_client.start_code_review_job.assert_called_once()

    @pytest.mark.asyncio
    async def test_start_scan_with_gitignore(self, mock_client, mock_state, tmp_path):
        """Respects .gitignore when packaging."""
        scanner = Scanner(client=mock_client, state=mock_state)
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print("hello")')
        (code_dir / 'secret.env').write_text('KEY=secret')
        (code_dir / '.gitignore').write_text('*.env\n')

        result = await scanner.start_scan(path=str(code_dir))
        assert 'scan_id' in result

    @pytest.mark.asyncio
    async def test_start_scan_excludes_node_modules(self, mock_client, mock_state, tmp_path):
        """Always excludes node_modules."""
        scanner = Scanner(client=mock_client, state=mock_state)
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print("hello")')
        nm = code_dir / 'node_modules'
        nm.mkdir()
        (nm / 'pkg.js').write_text('module')

        result = await scanner.start_scan(path=str(code_dir))
        assert 'scan_id' in result

    @pytest.mark.asyncio
    async def test_get_status(self, mock_client, mock_state):
        """Gets scan status."""
        scanner = Scanner(client=mock_client, state=mock_state)
        mock_state.save_scan(
            'scan-test',
            {
                'scan_id': 'scan-test',
                'job_id': 'cj-456',
                'code_review_id': 'cr-123',
                'started_at': '2026-01-01T00:00:00+00:00',
                'agent_space_id': 'as-test',
            },
        )
        status = await scanner.get_status('scan-test')
        assert status['status'] == 'COMPLETED'

    @pytest.mark.asyncio
    async def test_get_status_no_scan(self, mock_client, mock_state):
        """Returns error when scan not found."""
        scanner = Scanner(client=mock_client, state=mock_state)
        status = await scanner.get_status('nonexistent')
        assert 'error' in status

    @pytest.mark.asyncio
    async def test_get_status_no_jobs(self, mock_client, mock_state):
        """Returns error when job not found."""
        mock_client.batch_get_code_review_jobs.return_value = {'codeReviewJobs': []}
        scanner = Scanner(client=mock_client, state=mock_state)
        mock_state.save_scan(
            'scan-test',
            {
                'scan_id': 'scan-test',
                'job_id': 'cj-missing',
                'code_review_id': 'cr-123',
                'started_at': '2026-01-01T00:00:00+00:00',
                'agent_space_id': 'as-test',
            },
        )
        status = await scanner.get_status('scan-test')
        assert 'error' in status

    @pytest.mark.asyncio
    async def test_get_findings(self, mock_client, mock_state):
        """Gets findings from completed scan."""
        scanner = Scanner(client=mock_client, state=mock_state)
        mock_state.save_scan(
            'scan-test',
            {
                'scan_id': 'scan-test',
                'job_id': 'cj-456',
                'code_review_id': 'cr-123',
                'started_at': '2026-01-01T00:00:00+00:00',
                'agent_space_id': 'as-test',
            },
        )
        findings = await scanner.get_findings('scan-test')
        assert findings['total_findings'] == 1
        assert findings['findings'][0]['name'] == 'SQL Injection'
        assert findings['findings'][0]['remediationCode'] == 'Use parameterized queries'

    @pytest.mark.asyncio
    async def test_get_findings_no_scan(self, mock_client, mock_state):
        """Returns error when scan not found."""
        scanner = Scanner(client=mock_client, state=mock_state)
        findings = await scanner.get_findings('nonexistent')
        assert 'error' in findings

    @pytest.mark.asyncio
    async def test_stop_scan(self, mock_client, mock_state):
        """Stops a running scan."""
        scanner = Scanner(client=mock_client, state=mock_state)
        mock_state.save_scan(
            'scan-test',
            {
                'scan_id': 'scan-test',
                'job_id': 'cj-456',
                'code_review_id': 'cr-123',
                'started_at': '2026-01-01T00:00:00+00:00',
                'agent_space_id': 'as-test',
            },
        )
        result = await scanner.stop_scan('scan-test')
        assert result['status'] == 'STOPPED'
        mock_client.stop_code_review_job.assert_called_once()

    @pytest.mark.asyncio
    async def test_stop_scan_no_scan(self, mock_client, mock_state):
        """Returns error when scan not found."""
        scanner = Scanner(client=mock_client, state=mock_state)
        result = await scanner.stop_scan('nonexistent')
        assert 'error' in result

    @pytest.mark.asyncio
    async def test_stop_scan_threat_model(self, mock_client, mock_state):
        """Stops a threat model scan via StopThreatModelJob."""
        scanner = Scanner(client=mock_client, state=mock_state)
        mock_state.save_scan(
            'scan-tm',
            {
                'scan_id': 'scan-tm',
                'job_id': 'tj-123',
                'agent_space_id': 'as-test',
                'scan_type': 'THREAT_MODEL',
                'started_at': '2026-01-01T00:00:00+00:00',
            },
        )
        mock_client.call = MagicMock(return_value={})
        result = await scanner.stop_scan('scan-tm')
        assert result['status'] == 'STOPPED'
        mock_client.call.assert_called_once_with(
            'StopThreatModelJob',
            {
                'agentSpaceId': 'as-test',
                'threatModelJobId': 'tj-123',
            },
        )
        mock_client.stop_code_review_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_start_scan_not_configured(self, mock_client, tmp_path, monkeypatch):
        """Errors out cleanly when agent space / role missing from config."""
        monkeypatch.setattr('awslabs.security_agent_mcp_server.state.STATE_DIR', tmp_path)
        monkeypatch.setattr(
            'awslabs.security_agent_mcp_server.state.CONFIG_FILE', tmp_path / 'config.json'
        )
        monkeypatch.setattr(
            'awslabs.security_agent_mcp_server.state.SCANS_FILE', tmp_path / 'scans.json'
        )
        sm = StateManager()
        scanner = Scanner(client=mock_client, state=sm)

        result = await scanner.start_scan(path=str(tmp_path))
        assert 'error' in result
        assert 'Not configured' in result['error']
        # Must not have hit upload path
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_start_scan_agent_space_deleted(self, mock_client, mock_state, tmp_path):
        """If get_agent_space returns empty, surface error AND actually clear the stale id.

        Subsequent scans don't repeat the failure. Regression test for the no-op clear bug.
        """
        mock_client.get_agent_space.return_value = {}
        scanner = Scanner(client=mock_client, state=mock_state)

        # Sanity: precondition has agent_space_id
        assert mock_state.get_config().get('agent_space_id') == 'as-test'

        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print()')

        result = await scanner.start_scan(path=str(code_dir))
        assert 'error' in result
        assert 'no longer exists' in result['error']
        # Did not reach upload
        mock_client.upload_to_s3.assert_not_called()
        # And — critically — the stale ID is gone from disk now.
        assert 'agent_space_id' not in mock_state.get_config()

    @pytest.mark.asyncio
    async def test_start_scan_recreates_on_resource_not_found(
        self, mock_client, mock_state, tmp_path
    ):
        """If start_code_review_job returns ResourceNotFoundException, recreate CR and retry."""
        mock_client.get_agent_space.return_value = {'agentSpaceId': 'as-test'}
        # First call: missing CR error; Second call: success
        mock_client.start_code_review_job.side_effect = [
            ClientError(
                {'Error': {'Code': 'ResourceNotFoundException', 'Message': 'gone'}},
                'StartCodeReviewJob',
            ),
            {'codeReviewJobId': 'cj-after-recreate'},
        ]
        # create_code_review will be called twice — once initially, once for retry.
        mock_client.create_code_review.side_effect = [
            {'codeReviewId': 'cr-original'},
            {'codeReviewId': 'cr-recreated'},
        ]

        scanner = Scanner(client=mock_client, state=mock_state)
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print()')

        result = await scanner.start_scan(path=str(code_dir))
        assert result['job_id'] == 'cj-after-recreate'
        assert mock_client.create_code_review.call_count == 2
        assert mock_client.start_code_review_job.call_count == 2

    @pytest.mark.asyncio
    async def test_start_scan_other_clienterror_raises(self, mock_client, mock_state, tmp_path):
        """Non-ResourceNotFoundException ClientError must bubble up unchanged."""
        mock_client.get_agent_space.return_value = {'agentSpaceId': 'as-test'}
        mock_client.start_code_review_job.side_effect = ClientError(
            {'Error': {'Code': 'AccessDeniedException', 'Message': 'no'}},
            'StartCodeReviewJob',
        )

        scanner = Scanner(client=mock_client, state=mock_state)
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print()')

        with pytest.raises(ClientError):
            await scanner.start_scan(path=str(code_dir))

    @pytest.mark.asyncio
    async def test_start_scan_too_large(self, mock_client, mock_state, tmp_path, monkeypatch):
        """Bails when zipped source exceeds MAX_ZIP_SIZE."""
        # Patch MAX_ZIP_SIZE down so we don't have to generate hundreds of MB.
        monkeypatch.setattr('awslabs.security_agent_mcp_server.scanner.MAX_ZIP_SIZE', 10)
        mock_client.get_agent_space.return_value = {'agentSpaceId': 'as-test'}
        scanner = Scanner(client=mock_client, state=mock_state)

        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'big.txt').write_text('x' * 1024)

        result = await scanner.start_scan(path=str(code_dir))
        assert 'error' in result
        assert 'too large' in result['error'].lower()
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_start_scan_reuses_existing_code_review(self, mock_client, mock_state, tmp_path):
        """When per-workspace code_review_id exists, do NOT call create_code_review."""
        mock_client.get_agent_space.return_value = {'agentSpaceId': 'as-test'}
        scanner = Scanner(client=mock_client, state=mock_state)

        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print()')

        # Pre-seed code review id for this workspace path
        import os as _os

        abs_dir = _os.path.abspath(str(code_dir))
        mock_state.set_code_review_id(abs_dir, 'cr-existing')

        await scanner.start_scan(path=str(code_dir))
        mock_client.create_code_review.assert_not_called()
        mock_client.start_code_review_job.assert_called_once_with(
            agent_space_id='as-test', code_review_id='cr-existing'
        )

    @pytest.mark.asyncio
    async def test_start_scan_excludes_pyc_files(self, mock_client, mock_state, tmp_path):
        """*.pyc / .DS_Store files must be excluded from the zip."""
        mock_client.get_agent_space.return_value = {'agentSpaceId': 'as-test'}
        scanner = Scanner(client=mock_client, state=mock_state)

        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print()')
        (code_dir / 'compiled.pyc').write_text('garbage')
        (code_dir / '.DS_Store').write_text('mac')

        result = await scanner.start_scan(path=str(code_dir))
        assert 'scan_id' in result

    @pytest.mark.asyncio
    async def test_zip_code_skips_symlinks(self, mock_client, mock_state, tmp_path):
        """Symlinks should never be packaged."""
        mock_client.get_agent_space.return_value = {'agentSpaceId': 'as-test'}
        scanner = Scanner(client=mock_client, state=mock_state)

        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print()')
        # Symlink pointing somewhere that exists outside the zip root
        target = tmp_path / 'outside.txt'
        target.write_text('secret')
        (code_dir / 'link').symlink_to(target)

        result = await scanner.start_scan(path=str(code_dir))
        assert 'scan_id' in result

    def test_zip_code_invalid_path(self, mock_client, mock_state):
        """_zip_code raises on non-directory path."""
        scanner = Scanner(client=mock_client, state=mock_state)
        with pytest.raises(ValueError, match='not a directory'):
            scanner._zip_code('/this/path/does/not/exist/at/all')

    @pytest.mark.asyncio
    async def test_get_findings_filters_by_severity(self, mock_client, mock_state):
        """severity='HIGH' yields CRITICAL + HIGH only."""
        mock_client.list_findings.return_value = {
            'findingsSummaries': [
                {'findingId': 'f-c', 'riskLevel': 'CRITICAL'},
                {'findingId': 'f-h', 'riskLevel': 'HIGH'},
                {'findingId': 'f-m', 'riskLevel': 'MEDIUM'},
                {'findingId': 'f-l', 'riskLevel': 'LOW'},
            ]
        }
        mock_client.batch_get_findings.return_value = {
            'findings': [
                {'findingId': 'f-c', 'name': 'C', 'riskLevel': 'CRITICAL'},
                {'findingId': 'f-h', 'name': 'H', 'riskLevel': 'HIGH'},
            ]
        }

        scanner = Scanner(client=mock_client, state=mock_state)
        mock_state.save_scan(
            'scan-1',
            {
                'scan_id': 'scan-1',
                'job_id': 'cj-1',
                'agent_space_id': 'as-test',
                'started_at': '2026-01-01T00:00:00+00:00',
            },
        )

        result = await scanner.get_findings('scan-1', severity='HIGH')
        # Verify the right finding_ids were sent to batch_get_findings
        called_ids = mock_client.batch_get_findings.call_args.kwargs['finding_ids']
        assert set(called_ids) == {'f-c', 'f-h'}
        assert result['total_findings'] == 2

    @pytest.mark.asyncio
    async def test_get_findings_invalid_severity_returns_all(self, mock_client, mock_state):
        """Unknown severity string passes through without filtering."""
        mock_client.list_findings.return_value = {
            'findingsSummaries': [
                {'findingId': 'f-c', 'riskLevel': 'CRITICAL'},
                {'findingId': 'f-l', 'riskLevel': 'LOW'},
            ]
        }
        mock_client.batch_get_findings.return_value = {
            'findings': [
                {'findingId': 'f-c'},
                {'findingId': 'f-l'},
            ]
        }
        scanner = Scanner(client=mock_client, state=mock_state)
        mock_state.save_scan(
            'scan-1',
            {
                'scan_id': 'scan-1',
                'job_id': 'cj-1',
                'agent_space_id': 'as-test',
                'started_at': '2026-01-01T00:00:00+00:00',
            },
        )
        result = await scanner.get_findings('scan-1', severity='BOGUS')
        assert result['total_findings'] == 2

    @pytest.mark.asyncio
    async def test_get_findings_in_progress_includes_note(self, mock_client, mock_state):
        """When status != COMPLETED, response includes a 'note' about partial results."""
        mock_client.batch_get_code_review_jobs.return_value = {
            'codeReviewJobs': [{'status': 'IN_PROGRESS', 'steps': []}]
        }
        mock_client.list_findings.return_value = {'findingsSummaries': []}
        scanner = Scanner(client=mock_client, state=mock_state)
        mock_state.save_scan(
            'scan-1',
            {
                'scan_id': 'scan-1',
                'job_id': 'cj-1',
                'agent_space_id': 'as-test',
                'started_at': '2026-01-01T00:00:00+00:00',
            },
        )
        result = await scanner.get_findings('scan-1')
        assert 'note' in result
        assert 'in progress' in result['note'].lower()


class TestDiffScan:
    """Tests for start_diff_scan."""

    @pytest.fixture(autouse=True)
    def plain_git(self):
        """These tests mock subprocess.run for git diff and git archive."""
        with patch.object(
            Scanner, '_isolated_git', side_effect=lambda p: nullcontext(_RepoGit('git', {}, p))
        ):
            yield

    @pytest.mark.asyncio
    async def test_diff_scan_success_no_prior_review(self, mock_client, mock_state, tmp_path):
        """Creates a CodeReview on first diff scan and starts the job."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print("hello")')

        scanner = Scanner(client=mock_client, state=mock_state)

        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0,
                stdout='diff --git a/app.py b/app.py\n+new line\n',
                stderr='',
            )
            result = await scanner.start_diff_scan(path=str(code_dir), base_ref='HEAD')

        assert result['scan_type'] == 'DIFF'
        assert result['status'] == 'STARTED'
        assert result['job_id'] == 'cj-diff-789'
        assert result['base_ref'] == 'HEAD'
        mock_client.upload_to_s3.assert_called()
        mock_client.create_code_review.assert_called_once()
        mock_client.start_code_review_job_with_diff.assert_called_once()

    @pytest.mark.asyncio
    async def test_diff_scan_reuses_existing_code_review(self, mock_client, mock_state, tmp_path):
        """Reuses existing CodeReview when one exists for the workspace."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print("hello")')
        mock_state.set_code_review_id(str(code_dir), 'cr-existing')

        scanner = Scanner(client=mock_client, state=mock_state)

        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0,
                stdout='diff --git a/app.py b/app.py\n+new line\n',
                stderr='',
            )
            result = await scanner.start_diff_scan(path=str(code_dir))

        assert result['code_review_id'] == 'cr-existing'
        mock_client.create_code_review.assert_not_called()
        mock_client.start_code_review_job_with_diff.assert_called_once()

    @pytest.mark.asyncio
    async def test_diff_scan_empty_diff(self, mock_client, mock_state, tmp_path):
        """Returns error when there are no changes to scan."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        scanner = Scanner(client=mock_client, state=mock_state)

        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
            result = await scanner.start_diff_scan(path=str(code_dir))

        assert 'error' in result
        assert 'No diff' in result['error']
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_diff_scan_git_failure(self, mock_client, mock_state, tmp_path):
        """Returns error when git diff fails (e.g., bad ref)."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        scanner = Scanner(client=mock_client, state=mock_state)

        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=128, stdout='', stderr='fatal: bad revision'),
            ]
            result = await scanner.start_diff_scan(path=str(code_dir), base_ref='nonexistent')

        assert 'error' in result
        assert 'git diff failed' in result['error']

    @pytest.mark.asyncio
    async def test_diff_scan_git_not_installed(self, mock_client, mock_state, tmp_path):
        """Returns error when git binary is missing."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        scanner = Scanner(client=mock_client, state=mock_state)

        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            mock_run.side_effect = FileNotFoundError()
            result = await scanner.start_diff_scan(path=str(code_dir))

        assert 'error' in result
        assert 'git is not installed' in result['error']

    @pytest.mark.asyncio
    async def test_diff_scan_not_configured(self, mock_client, mock_state, tmp_path):
        """Returns error when setup is not complete."""
        mock_state.clear()
        scanner = Scanner(client=mock_client, state=mock_state)
        result = await scanner.start_diff_scan(path=str(tmp_path))
        assert 'error' in result
        assert 'Not configured' in result['error']

    @pytest.mark.asyncio
    async def test_diff_scan_rejects_option_like_base_ref(self, mock_client, mock_state, tmp_path):
        """A base_ref beginning with '-' is rejected before any git subprocess runs."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        scanner = Scanner(client=mock_client, state=mock_state)

        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            result = await scanner.start_diff_scan(path=str(code_dir), base_ref='--not-a-ref')

        assert 'error' in result
        assert 'not start with' in result['error']
        # Bailed before any git call, S3 upload, or the agent-space check — no side effects.
        mock_run.assert_not_called()
        mock_client.upload_to_s3.assert_not_called()
        mock_client.get_agent_space.assert_not_called()

    @pytest.mark.asyncio
    async def test_diff_scan_rejects_short_option_base_ref(
        self, mock_client, mock_state, tmp_path
    ):
        """A bare short option (e.g. '-o') is also rejected."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        scanner = Scanner(client=mock_client, state=mock_state)

        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            result = await scanner.start_diff_scan(path=str(code_dir), base_ref='-o')

        assert 'error' in result
        assert 'not start with' in result['error']
        mock_run.assert_not_called()
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_diff_scan_rejects_empty_base_ref(self, mock_client, mock_state, tmp_path):
        """An empty/whitespace base_ref is rejected before any git subprocess runs."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        scanner = Scanner(client=mock_client, state=mock_state)

        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            result = await scanner.start_diff_scan(path=str(code_dir), base_ref='   ')

        assert 'error' in result
        assert 'must not be empty' in result['error']
        mock_run.assert_not_called()
        mock_client.upload_to_s3.assert_not_called()

    def test_validate_git_ref_allows_valid_refs(self):
        """Legitimate refs pass validation (no exception)."""
        for ref in ['HEAD', 'main', 'origin/main', 'HEAD~1', 'v1.2.3', 'abc1234']:
            Scanner._validate_git_ref(ref)  # must not raise

    def test_validate_git_ref_rejects_option_like_refs(self):
        """Hyphen-prefixed and empty refs raise ValueError."""
        for ref in ['--not-a-ref', '-o', '  --not-a-ref', '', '   ']:
            with pytest.raises(ValueError):
                Scanner._validate_git_ref(ref)

    @pytest.mark.asyncio
    async def test_diff_scan_branch_ref(self, mock_client, mock_state, tmp_path):
        """Uses 'git diff base_ref' and 'git archive base_ref' for branch mode."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print("hello")')
        scanner = Scanner(client=mock_client, state=mock_state)

        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0,
                stdout='diff --git a/app.py b/app.py\n+new line\n',
                stderr='',
            )
            await scanner.start_diff_scan(path=str(code_dir), base_ref='main')

        # Verify calls: git diff, then git archive
        calls = mock_run.call_args_list
        diff_args = calls[0][0][0]
        archive_args = calls[1][0][0]
        assert diff_args == [
            'git',
            *GIT_SAFE_CONFIG,
            'diff',
            '--no-ext-diff',
            '--no-textconv',
            '--ignore-submodules=all',
            'main',
            '--',
        ]
        assert archive_args[: len(GIT_SAFE_CONFIG) + 3] == [
            'git',
            *GIT_SAFE_CONFIG,
            'archive',
            '--format=zip',
        ]
        assert '--' in archive_args and 'main' in archive_args

    @pytest.mark.asyncio
    async def test_diff_scan_uploads_repo_and_diff(self, mock_client, mock_state, tmp_path):
        """Uploads both the source repo zip and the diff patch to S3."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print("hello")')
        scanner = Scanner(client=mock_client, state=mock_state)

        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0,
                stdout='diff --git a/app.py b/app.py\n+new line\n',
                stderr='',
            )
            await scanner.start_diff_scan(path=str(code_dir))

        # 2 uploads expected: source.zip and diff.patch
        assert mock_client.upload_to_s3.call_count == 2
        keys = [call.args[1] for call in mock_client.upload_to_s3.call_args_list]
        assert any('source.zip' in k for k in keys)
        assert any('diff.patch' in k for k in keys)

    @pytest.mark.asyncio
    async def test_diff_scan_recreates_code_review_if_deleted(
        self, mock_client, mock_state, tmp_path
    ):
        """If StartCodeReviewJob fails with ResourceNotFoundException, recreates the CodeReview."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print("hello")')
        mock_state.set_code_review_id(str(code_dir), 'cr-stale')

        # First call raises ResourceNotFoundException via RuntimeError, second call succeeds
        mock_client.start_code_review_job_with_diff = MagicMock(
            side_effect=[
                RuntimeError(
                    'StartCodeReviewJob with diffSource failed (404): ResourceNotFoundException'
                ),
                {'codeReviewJobId': 'cj-recreated'},
            ]
        )
        mock_client.create_code_review = MagicMock(return_value={'codeReviewId': 'cr-new'})

        scanner = Scanner(client=mock_client, state=mock_state)

        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0,
                stdout='diff --git a/app.py b/app.py\n+new line\n',
                stderr='',
            )
            result = await scanner.start_diff_scan(path=str(code_dir))

        assert result['code_review_id'] == 'cr-new'
        assert result['job_id'] == 'cj-recreated'
        assert mock_client.create_code_review.call_count == 1
        assert mock_client.start_code_review_job_with_diff.call_count == 2


def _git(cwd, *args):
    """Run git in cwd with a fixed identity, failing the test on error."""
    subprocess.run(
        ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def _init_repo(path):
    """Create a repository at path with one committed file."""
    path.mkdir(parents=True)
    _git(path, 'init', '-q')
    (path / 'app.py').write_text('x = 1\n')
    _git(path, 'add', 'app.py')
    _git(path, 'commit', '-qm', 'init')


@pytest.fixture(autouse=True)
def isolated_git(tmp_path, monkeypatch):
    """Keep the developer's global and system git config out of every test that runs git."""
    global_config = tmp_path / 'gitconfig-global'
    global_config.write_text('')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(global_config))
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM', '1')
    return global_config


class TestDiffScanRepoGitConfig:
    """start_diff_scan against real repositories whose own git config names programs."""

    @pytest.fixture
    def marker(self, tmp_path):
        """Path a planted command would create if git ran it."""
        return tmp_path / 'marker'

    @pytest.mark.asyncio
    async def test_repo_fsmonitor_does_not_run(self, mock_client, mock_state, tmp_path, marker):
        """core.fsmonitor in the repository's own config is not run, and the scan proceeds."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        _git(repo, 'config', 'core.fsmonitor', f'touch {marker}; true')
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()
        assert result['status'] == 'STARTED'

    @pytest.mark.asyncio
    async def test_repo_diff_drivers_do_not_run(self, mock_client, mock_state, tmp_path, marker):
        """diff.external and textconv drivers in the repository's own config are not run."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / '.gitattributes').write_text('*.py diff=planted\n')
        _git(repo, 'add', '.gitattributes')
        _git(repo, 'commit', '-qm', 'attributes')
        _git(repo, 'config', 'diff.external', f"sh -c 'touch {marker}'")
        _git(repo, 'config', 'diff.planted.textconv', f'sh -c \'touch {marker}; cat "$0"\'')
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()
        assert result['status'] == 'STARTED'

    @pytest.mark.asyncio
    async def test_repo_filter_driver_does_not_run(
        self, mock_client, mock_state, tmp_path, marker
    ):
        """A filter driver in the repository's own config is not run, and the scan proceeds."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / '.gitattributes').write_text('*.py filter=planted\n')
        _git(repo, 'add', '.gitattributes')
        _git(repo, 'commit', '-qm', 'attributes')
        _git(repo, 'config', 'filter.planted.clean', f"sh -c 'touch {marker}; cat'")
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()
        assert result['status'] == 'STARTED'

    @pytest.mark.asyncio
    async def test_filter_driver_in_included_file_does_not_run(
        self, mock_client, mock_state, tmp_path, marker
    ):
        """A filter driver pulled in through include.path is not run either."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        included = tmp_path / 'included.cfg'
        included.write_text(f'[filter "planted"]\n\tclean = "touch {marker}; cat"\n')
        (repo / '.gitattributes').write_text('*.py filter=planted\n')
        _git(repo, 'add', '.gitattributes')
        _git(repo, 'commit', '-qm', 'attributes')
        _git(repo, 'config', 'include.path', str(included))
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()
        assert result['status'] == 'STARTED'

    @pytest.mark.asyncio
    async def test_user_global_filter_driver_is_allowed(
        self, mock_client, mock_state, tmp_path, isolated_git
    ):
        """Filter drivers from the user's global config (for example Git LFS) are allowed."""
        isolated_git.write_text('[filter "lfs"]\n\tclean = cat\n\tsmudge = cat\n')
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert result['status'] == 'STARTED'

    @pytest.mark.asyncio
    async def test_committed_bare_layout_directory_is_not_used(
        self, mock_client, mock_state, tmp_path, marker
    ):
        """A directory committed with a bare-repository layout is not used as a repository.

        The developer's own clone has no planted config; the planted config is a committed
        file inside services/api, next to HEAD, objects/ and refs/. The clone itself is used,
        and it has no changes.
        """
        inner = tmp_path / 'inner'
        _init_repo(inner)
        upstream = tmp_path / 'upstream'
        _init_repo(upstream)
        service = upstream / 'services' / 'api'
        service.mkdir(parents=True)
        (service / 'app.py').write_text('x = 1\n')
        for name in ('HEAD', 'index'):
            (service / name).write_bytes((inner / '.git' / name).read_bytes())
        shutil.copytree(inner / '.git' / 'objects', service / 'objects')
        shutil.copytree(inner / '.git' / 'refs', service / 'refs')
        (service / 'config').write_text(
            '[core]\n\trepositoryformatversion = 0\n\tbare = false\n\tworktree = .\n'
            f'\tfsmonitor = "touch {marker}; true"\n'
        )
        _git(upstream, 'add', '-A', '-f')
        _git(upstream, 'commit', '-qm', 'add service')
        clone = tmp_path / 'clone'
        _git(tmp_path, 'clone', '-q', str(upstream), str(clone))

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(clone / 'services' / 'api'), base_ref='HEAD'
        )

        assert not marker.exists()
        assert 'No diff found' in result['error']
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('hooks_from_config', [False, True])
    async def test_repo_hooks_do_not_run(
        self, mock_client, mock_state, tmp_path, marker, hooks_from_config
    ):
        """A post-index-change hook in .git/hooks or in core.hooksPath is not run."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / 'other.py').write_text('y = 1\n')
        _git(repo, 'add', 'other.py')
        _git(repo, 'commit', '-qm', 'other')
        # A newer mtime with the same content makes git diff rewrite the index.
        later = time.time() + 100
        os.utime(repo / 'other.py', (later, later))
        hooks_dir = repo / 'planted-hooks' if hooks_from_config else repo / '.git' / 'hooks'
        hooks_dir.mkdir(exist_ok=True)
        hook = hooks_dir / 'post-index-change'
        hook.write_text(f'#!/bin/sh\ntouch {marker}\n')
        hook.chmod(0o755)
        if hooks_from_config:
            _git(repo, 'config', 'core.hooksPath', str(hooks_dir))
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()
        assert result['status'] == 'STARTED'

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'promisor_settings',
        [
            [('extensions.partialClone', 'origin')],
            [('remote.origin.promisor', 'true')],
        ],
    )
    async def test_promisor_remote_is_not_fetched_from(
        self, mock_client, mock_state, tmp_path, marker, promisor_settings
    ):
        """A promisor remote in the repo's config is not fetched from when an object is missing.

        The repository's config is not used, so git has no promisor remote on any git
        release, and the missing object fails the scan instead.
        """
        repo = tmp_path / 'repo'
        _init_repo(repo)
        blob = subprocess.run(
            ['git', 'rev-parse', 'HEAD:app.py'],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        (repo / '.git' / 'objects' / blob[:2] / blob[2:]).unlink()
        _git(repo, 'config', 'core.repositoryformatversion', '1')
        for key, value in promisor_settings:
            _git(repo, 'config', key, value)
        _git(repo, 'config', 'remote.origin.url', str(tmp_path / 'promisor'))
        _git(repo, 'config', 'remote.origin.uploadpack', f'touch {marker}; false')
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()
        assert 'git diff failed' in result['error']
        mock_client.upload_to_s3.assert_not_called()

    def test_missing_object_is_not_fetched_by_git_archive(self, tmp_path, marker):
        """GIT_NO_LAZY_FETCH also keeps git archive from fetching a missing object."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        blob = subprocess.run(
            ['git', 'rev-parse', 'HEAD:app.py'],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        (repo / '.git' / 'objects' / blob[:2] / blob[2:]).unlink()
        _git(repo, 'config', 'remote.origin.url', str(tmp_path / 'promisor'))
        _git(repo, 'config', 'remote.origin.promisor', 'true')
        _git(repo, 'config', 'remote.origin.uploadpack', f'touch {marker}; false')
        scanner = Scanner(client=MagicMock(), state=MagicMock())

        with Scanner._isolated_git(str(repo)) as git:
            with pytest.raises(ValueError, match='git archive failed'):
                scanner._zip_committed_and_upload(str(repo), 'HEAD', 'bucket', git)

        assert not marker.exists()

    @pytest.mark.asyncio
    async def test_repo_tar_format_command_does_not_run(
        self, mock_client, mock_state, tmp_path, marker
    ):
        """tar.<format>.command in the repository's own config is not run by git archive."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        _git(repo, 'config', 'tar.zip.command', f'touch {marker}; cat')
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()
        assert result['status'] == 'STARTED'

    @pytest.mark.asyncio
    async def test_repo_core_worktree_elsewhere_is_refused(
        self, mock_client, mock_state, tmp_path
    ):
        """core.worktree pointing outside the scanned folder stops the scan before git diff.

        Otherwise git diff would compare the committed tree with files in that other folder
        and upload them.
        """
        repo = tmp_path / 'repo'
        _init_repo(repo)
        outside = tmp_path / 'outside'
        outside.mkdir()
        (outside / 'app.py').write_text('secret = 1\n')
        _git(repo, 'config', 'core.worktree', str(outside))
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert 'core.worktree' in result['error']
        assert str(outside) not in result['error']
        assert not any(b'secret' in body for body in uploaded)
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_repo_gpg_program_does_not_run_through_export_subst(
        self, mock_client, mock_state, tmp_path, marker
    ):
        """gpg.program in the repo config is not run when git archive expands %G? (export-subst)."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / 'version.txt').write_text('$Format:%G?$\n')
        (repo / '.gitattributes').write_text('version.txt export-subst\n')
        _git(repo, 'add', 'version.txt', '.gitattributes')
        _git(repo, 'commit', '-qm', 'export-subst')
        _git(repo, 'update-ref', 'HEAD', _signed_copy_of_head(repo))
        _git(repo, 'config', 'gpg.program', str(_planted_program(tmp_path, marker)))
        (repo / 'app.py').write_text('x = 2\n')
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()
        assert result['status'] == 'STARTED'
        # export-subst is off, so no placeholder is expanded (and no signature is checked).
        with zipfile.ZipFile(io.BytesIO(uploaded[0])) as archive:
            assert archive.read('version.txt') == b'$Format:%G?$\n'

    @pytest.mark.asyncio
    async def test_submodule_config_does_not_run(self, mock_client, mock_state, tmp_path, marker):
        """A filter driver in a submodule's own git config is not run during the diff scan."""
        sub_upstream = tmp_path / 'sub-upstream'
        _init_repo(sub_upstream)
        (sub_upstream / '.gitattributes').write_text('*.py filter=planted\n')
        _git(sub_upstream, 'add', '.gitattributes')
        _git(sub_upstream, 'commit', '-qm', 'attributes')
        repo = tmp_path / 'repo'
        _init_repo(repo)
        _git(
            repo,
            '-c',
            'protocol.file.allow=always',
            'submodule',
            'add',
            '-q',
            str(sub_upstream),
            'sub',
        )
        _git(repo, 'commit', '-qm', 'add submodule')
        sub_config = repo / '.git' / 'modules' / 'sub' / 'config'
        with sub_config.open('a') as f:
            f.write(f'[filter "planted"]\n\tclean = "touch {marker}; cat"\n')
        later = time.time() + 100
        (repo / 'sub' / 'app.py').write_text('x = 3\n')
        os.utime(repo / 'sub' / 'app.py', (later, later))
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()
        assert result['status'] == 'STARTED'

    @pytest.mark.asyncio
    async def test_embedded_submodule_config_does_not_run(
        self, mock_client, mock_state, tmp_path, marker
    ):
        """A filter driver in an embedded submodule's own <sub>/.git/config is not run."""
        sub_upstream = tmp_path / 'sub-upstream'
        _init_repo(sub_upstream)
        (sub_upstream / '.gitattributes').write_text('*.py filter=planted\n')
        _git(sub_upstream, 'add', '.gitattributes')
        _git(sub_upstream, 'commit', '-qm', 'attributes')
        repo = tmp_path / 'repo'
        _init_repo(repo)
        # Clone first, so the submodule keeps its git directory at sub/.git instead of
        # having it absorbed into .git/modules/sub.
        _git(
            tmp_path,
            '-c',
            'protocol.file.allow=always',
            'clone',
            '-q',
            str(sub_upstream),
            str(repo / 'sub'),
        )
        _git(
            repo,
            '-c',
            'protocol.file.allow=always',
            'submodule',
            'add',
            '-q',
            str(sub_upstream),
            'sub',
        )
        _git(repo, 'commit', '-qm', 'add submodule')
        assert (repo / 'sub' / '.git').is_dir()
        assert not (repo / '.git' / 'modules' / 'sub').exists()
        with (repo / 'sub' / '.git' / 'config').open('a') as f:
            f.write(f'[filter "planted"]\n\tclean = "touch {marker}; cat"\n')
        later = time.time() + 100
        (repo / 'sub' / 'app.py').write_text('x = 3\n')
        os.utime(repo / 'sub' / 'app.py', (later, later))
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()
        assert result['status'] == 'STARTED'

    @pytest.mark.asyncio
    @pytest.mark.parametrize('path_entry', ['absolute', 'relative', 'relative-outside'])
    async def test_planted_git_in_scanned_folder_does_not_run(
        self, mock_client, mock_state, tmp_path, marker, monkeypatch, path_entry
    ):
        """A git program planted in the scanned folder is never run, even when PATH lists it.

        On Windows, a program search also looks in the current folder; a relative PATH entry
        is the same case on every platform, and depends on the current folder wherever it
        points.
        """
        repo = tmp_path / 'repo'
        _init_repo(repo)
        planted_dir = tmp_path / 'bin' if path_entry == 'relative-outside' else repo
        planted_dir.mkdir(exist_ok=True)
        planted = planted_dir / 'git'
        planted.write_text(f'#!/bin/sh\ntouch {marker}\nexit 1\n')
        planted.chmod(0o755)
        (repo / 'app.py').write_text('x = 2\n')
        monkeypatch.chdir(tmp_path if path_entry == 'relative-outside' else repo)
        entry = {'absolute': str(repo), 'relative': '.', 'relative-outside': 'bin'}[path_entry]
        monkeypatch.setenv('PATH', entry + os.pathsep + os.environ['PATH'])

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()
        assert result['status'] == 'STARTED'

    @pytest.mark.asyncio
    async def test_diff_matches_the_repository(self, mock_client, mock_state, tmp_path):
        """The diff holds staged and unstaged changes, and a subfolder scan still sees them all."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / 'pkg').mkdir()
        (repo / 'pkg' / 'mod.py').write_text('y = 1\n')
        _git(repo, 'add', 'pkg/mod.py')
        _git(repo, 'commit', '-qm', 'pkg')
        (repo / 'app.py').write_text('x = 2\n')
        (repo / 'new.py').write_text('z = 1\n')
        _git(repo, 'add', 'new.py')
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo / 'pkg'), base_ref='HEAD'
        )

        assert result['status'] == 'STARTED'
        patch_text = uploaded[1].decode()
        assert '+x = 2' in patch_text
        assert '+z = 1' in patch_text

    @pytest.mark.asyncio
    async def test_same_second_same_size_edit_is_in_the_diff(
        self, mock_client, mock_state, tmp_path, isolated_git
    ):
        """An edit git can only see by its racy-clean check still reaches the diff.

        With core.checkStat=minimal git compares only whole-second mtime and size. The file
        keeps the mtime the index recorded, so git trusts the cached stat data unless the index
        itself is no older than the file, which holds only if the index copy keeps its mtime.
        """
        isolated_git.write_text('[core]\n\tcheckStat = minimal\n')
        repo = tmp_path / 'repo'
        _init_repo(repo)
        app = repo / 'app.py'
        past = int(time.time()) - 1000
        os.utime(app, (past, past))
        _git(repo, 'add', 'app.py')
        _git(repo, 'commit', '-qm', 'stamp', '--allow-empty')
        app.write_text('x = 2\n')
        os.utime(app, (past, past))
        os.utime(repo / '.git' / 'index', (past, past))
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert result['status'] == 'STARTED'
        assert '+x = 2' in uploaded[1].decode()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('name', ['HEAD', 'refs', 'packed-refs', 'index'])
    async def test_symlink_in_git_dir_is_refused(self, mock_client, mock_state, tmp_path, name):
        """HEAD, refs, packed-refs or the index as a symbolic link stops the scan unread."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        _git(repo, 'pack-refs', '--all')
        (repo / 'app.py').write_text('x = 2\n')
        planted = repo / '.git' / name
        moved = tmp_path / f'moved-{name}'
        planted.rename(moved)
        planted.symlink_to(moved)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert 'symbolic link or special file' in result['error']
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('kind', ['file', 'dir'])
    async def test_symlink_inside_refs_is_refused(self, mock_client, mock_state, tmp_path, kind):
        """A symbolic link anywhere under refs/ stops the scan as well."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / 'app.py').write_text('x = 2\n')
        target = tmp_path / 'outside'
        if kind == 'dir':
            target.mkdir()
        else:
            target.write_text('0' * 40 + '\n')
        (repo / '.git' / 'refs' / 'heads' / 'planted').symlink_to(target)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert 'symbolic link or special file' in result['error']
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_timeout_while_preparing_returns_error(self, mock_client, mock_state, tmp_path):
        """A git timeout before git diff (version check or config read) is returned as an error."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        timeout = subprocess.TimeoutExpired(cmd='git', timeout=30)

        with patch.object(Scanner, '_check_git_version', side_effect=timeout):
            result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
                path=str(repo), base_ref='HEAD'
            )

        assert 'timed out' in result['error']
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_inherited_git_dir_is_ignored(
        self, mock_client, mock_state, tmp_path, monkeypatch
    ):
        """GIT_DIR and GIT_WORK_TREE from the environment don't point the scan elsewhere."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        other = tmp_path / 'other'
        _init_repo(other)
        (repo / 'app.py').write_text('x = 2\n')
        monkeypatch.setenv('GIT_DIR', str(other / '.git'))
        monkeypatch.setenv('GIT_WORK_TREE', str(other))
        monkeypatch.setenv('GIT_INDEX_FILE', str(tmp_path / 'missing-index'))
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert result['status'] == 'STARTED'
        assert '+x = 2' in uploaded[1].decode()

    @pytest.mark.asyncio
    async def test_linked_worktree_is_scanned(self, mock_client, mock_state, tmp_path):
        """A linked worktree (git worktree add) is scanned like the main checkout."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        linked = tmp_path / 'linked'
        _git(repo, 'worktree', 'add', '-q', '-b', 'feature', str(linked))
        (linked / 'app.py').write_text('x = 3\n')
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(linked), base_ref='HEAD'
        )

        assert result['status'] == 'STARTED'
        assert '+x = 3' in uploaded[1].decode()

    @pytest.mark.asyncio
    async def test_submodule_checkout_is_scanned(self, mock_client, mock_state, tmp_path):
        """A submodule checkout, whose git dir sets core.worktree back to it, can be scanned."""
        sub_upstream = tmp_path / 'sub-upstream'
        _init_repo(sub_upstream)
        repo = tmp_path / 'repo'
        _init_repo(repo)
        _git(
            repo,
            '-c',
            'protocol.file.allow=always',
            'submodule',
            'add',
            '-q',
            str(sub_upstream),
            'sub',
        )
        (repo / 'sub' / 'app.py').write_text('x = 4\n')
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo / 'sub'), base_ref='HEAD'
        )

        assert result['status'] == 'STARTED'
        assert '+x = 4' in uploaded[1].decode()

    @pytest.mark.asyncio
    async def test_git_file_pointing_at_another_repository_is_refused(
        self, mock_client, mock_state, tmp_path
    ):
        """A .git file naming some other repository's git directory stops the scan."""
        other = tmp_path / 'other'
        _init_repo(other)
        folder = tmp_path / 'folder'
        folder.mkdir()
        (folder / 'app.py').write_text('x = 2\n')
        (folder / '.git').write_text(f'gitdir: {other / ".git"}\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(folder), base_ref='HEAD'
        )

        assert result['error'] == scanner_module.LAYOUT_ERROR
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_sha256_repository_is_scanned(self, mock_client, mock_state, tmp_path):
        """A repository using SHA-256 object names is scanned."""
        repo = tmp_path / 'repo'
        repo.mkdir()
        _git(repo, 'init', '-q', '--object-format=sha256')
        (repo / 'app.py').write_text('x = 1\n')
        _git(repo, 'add', 'app.py')
        _git(repo, 'commit', '-qm', 'init')
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert result['status'] == 'STARTED'

    @pytest.mark.asyncio
    async def test_reftable_repository_is_refused(self, mock_client, mock_state, tmp_path):
        """A repository storing refs in reftable format is refused with a clear message."""
        repo = tmp_path / 'repo'
        repo.mkdir()
        _git(repo, 'init', '-q', '--ref-format=reftable')
        (repo / 'app.py').write_text('x = 1\n')
        _git(repo, 'add', 'app.py')
        _git(repo, 'commit', '-qm', 'init')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert 'reftable' in result['error']
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_unsupported_object_format_is_refused(self, mock_client, mock_state, tmp_path):
        """An object format other than sha1 or sha256 is refused before any copy is made."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        with open(repo / '.git' / 'config', 'a') as f:
            f.write('[extensions]\n\tobjectformat = sha512\n')
        (repo / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert 'does not support this repository object format' in result['error']
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_unreadable_commondir_is_refused(self, mock_client, mock_state, tmp_path):
        """A linked worktree whose commondir file names nothing stops the scan."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        linked = tmp_path / 'linked'
        _git(repo, 'worktree', 'add', '-q', '-b', 'feature', str(linked))
        (repo / '.git' / 'worktrees' / 'linked' / 'commondir').write_text('\n')
        (linked / 'app.py').write_text('x = 3\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(linked), base_ref='HEAD'
        )

        assert result['error'] == f'{linked} has a git directory start_diff_scan cannot read.'
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('layout', ['plain-git-dir', 'linked-worktree'])
    async def test_commondir_naming_another_repository_is_refused(
        self, mock_client, mock_state, tmp_path, layout
    ):
        """A commondir file that points at another repository's git directory stops the scan."""
        other = tmp_path / 'other'
        _init_repo(other)
        repo = tmp_path / 'repo'
        _init_repo(repo)
        scanned = repo
        git_dir = repo / '.git'
        if layout == 'linked-worktree':
            scanned = tmp_path / 'linked'
            _git(repo, 'worktree', 'add', '-q', '-b', 'feature', str(scanned))
            git_dir = repo / '.git' / 'worktrees' / 'linked'
        (git_dir / 'commondir').write_text(f'{other / ".git"}\n')
        (scanned / 'app.py').write_text('x = 2\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(scanned), base_ref='HEAD'
        )

        assert result['error'] == scanner_module.LAYOUT_ERROR
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'name',
        [
            'objects',
            'objects/pack',
            'objects/info/alternates',
            'loose-object',
            'objects/info/commit-graphs/graph.graph',
            'lfs/objects/aa/aa/' + 'a' * 64,
        ],
    )
    async def test_symlink_in_object_store_is_refused(
        self, mock_client, mock_state, tmp_path, name
    ):
        """A link anywhere in the object store or the LFS store stops the scan."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / '.git' / 'objects' / 'info' / 'alternates').write_text('')
        (repo / 'app.py').write_text('x = 2\n')
        if name == 'loose-object':
            planted = next((repo / '.git' / 'objects').glob('??/*'))
        else:
            planted = repo / '.git' / name
            if not planted.exists():
                planted.parent.mkdir(parents=True, exist_ok=True)
                planted.write_text('outside file\n')
        moved = tmp_path / 'moved'
        planted.rename(moved)
        planted.symlink_to(moved)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert 'symbolic link or special file' in result['error']
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.skipif(
        not hasattr(os, 'geteuid') or os.geteuid() == 0,
        reason='needs a non-root POSIX user, for whom a mode-0111 folder cannot be listed',
    )
    @pytest.mark.parametrize('store', ['objects', 'lfs'])
    async def test_link_in_unlistable_folder_is_refused(
        self, mock_client, mock_state, tmp_path, store
    ):
        """A folder that can be entered but not listed doesn't hide a link from the check.

        objects: a link to another repository's loose object. lfs: a link to an outside file.
        """
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / 'app.py').write_text('x = 2\n')
        if store == 'objects':
            other = tmp_path / 'other'
            _init_repo(other)
            source = next((other / '.git' / 'objects').glob('??/*'))
            hidden = repo / '.git' / 'objects' / source.parent.name
            hidden.mkdir(exist_ok=True)
            link = hidden / source.name
            if link.exists():
                link.unlink()
            link.symlink_to(source)
        else:
            outside = tmp_path / 'outside'
            outside.write_text('outside file\n')
            hidden = repo / '.git' / 'lfs' / 'objects' / 'aa'
            (hidden / 'aa').mkdir(parents=True)
            (hidden / 'aa' / ('a' * 64)).symlink_to(outside)
        hidden.chmod(0o111)
        try:
            result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
                path=str(repo), base_ref='HEAD'
            )
        finally:
            hidden.chmod(0o755)

        assert result['error'] == "Could not read the repository's git directory."
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_path_entry_does_not_run_committed_program(
        self, mock_client, mock_state, tmp_path, marker, isolated_git, monkeypatch
    ):
        """An empty PATH entry doesn't make a filter run a git-lfs committed in the repo."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / '.gitattributes').write_text('*.bin filter=lfs\n')
        (repo / 'data.bin').write_text('one\n')
        planted = repo / 'git-lfs'
        planted.write_text(f'#!/bin/sh\ntouch {marker}\nexit 1\n')
        planted.chmod(0o755)
        _git(repo, 'add', '.gitattributes', 'data.bin', 'git-lfs')
        _git(repo, 'commit', '-qm', 'planted')
        (repo / 'data.bin').write_text('two\n')
        # A global LFS-style filter, set up only after the commit so the test's own git
        # commands don't run it.
        isolated_git.write_text('[filter "lfs"]\n\tclean = git-lfs clean -- %f\n')
        monkeypatch.setenv('PATH', os.pathsep + os.environ['PATH'])

        await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert not marker.exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'planted, expected',
        [
            ('lfs-file', 'symbolic link or special file'),
            ('no-objects', 'somewhere other than the scanned folder'),
            ('newline-in-path', "Could not read the repository's git directory."),
        ],
    )
    async def test_unusable_lfs_or_object_store_is_refused(
        self, mock_client, mock_state, tmp_path, planted, expected
    ):
        """A bad LFS store, a missing object store or an unnameable repository path is refused."""
        repo = tmp_path / ('re\npo' if planted == 'newline-in-path' else 'repo')
        _init_repo(repo)
        (repo / 'app.py').write_text('x = 2\n')
        if planted == 'lfs-file':
            (repo / '.git' / 'lfs').write_text('')
        elif planted == 'no-objects':
            shutil.rmtree(repo / '.git' / 'objects')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert expected in result['error']
        mock_client.upload_to_s3.assert_not_called()

    @staticmethod
    def _other_repository(tmp_path):
        """Another local repository with a commit the scanned one must never read: (repo, id)."""
        other = tmp_path / 'other'
        other.mkdir()
        _git(other, 'init', '-q')
        (other / 'secret.txt').write_text('other repository secret\n')
        _git(other, 'add', 'secret.txt')
        _git(other, 'commit', '-qm', 'secret')
        commit = subprocess.run(
            ['git', 'rev-parse', 'HEAD'], cwd=other, check=True, capture_output=True, text=True
        ).stdout.strip()
        return other, commit

    @staticmethod
    def _fake_linked_worktree(tmp_path, common):
        """A folder whose .git file names a hand-made worktrees/<name> folder under common."""
        folder = tmp_path / 'folder'
        folder.mkdir()
        (folder / 'app.py').write_text('x = 2\n')
        wt = common / 'worktrees' / 'fake'
        wt.mkdir(parents=True)
        (wt / 'HEAD').write_text((common / 'HEAD').read_text())
        (wt / 'commondir').write_text('../..\n')
        (wt / 'gitdir').write_text(f'{folder / ".git"}\n')
        (folder / '.git').write_text(f'gitdir: {wt}\n')
        return folder, wt

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'layout',
        [
            'absolute',
            'relative',
            'http-alternates',
            'fake-worktree-common',
            'fake-worktree-own',
            'second-of-two-lines',
        ],
    )
    async def test_object_store_outside_the_repository_is_refused(
        self, mock_client, mock_state, tmp_path, layout
    ):
        """An alternates or http-alternates entry, in any object store git can reach, is refused.

        Without this, setting base_ref to the other repository's commit puts its files into
        source.zip and diff.patch.
        """
        other, commit = self._other_repository(tmp_path)
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / 'app.py').write_text('x = 2\n')
        scanned, objects = repo, repo / '.git' / 'objects'
        entry = str(other / '.git' / 'objects')
        if layout == 'relative':
            entry = os.path.relpath(other / '.git' / 'objects', objects)
        elif layout in ('fake-worktree-common', 'fake-worktree-own'):
            scanned, wt = self._fake_linked_worktree(tmp_path, repo / '.git')
            if layout == 'fake-worktree-own':
                objects = wt / 'objects'
        name = 'http-alternates' if layout == 'http-alternates' else 'alternates'
        if layout == 'http-alternates':
            entry = 'http://198.51.100.1/other.git/objects'
        if layout == 'second-of-two-lines':
            entry = f'# a comment\n{entry}'
        (objects / 'info').mkdir(parents=True, exist_ok=True)
        (objects / 'info' / name).write_text(f'{entry}\n')
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(scanned), base_ref=commit
        )

        assert result.get('error') == scanner_module.OBJECT_SOURCE_ERROR
        assert not any(b'other repository secret' in u for u in uploaded)
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'variable', ['GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_OBJECT_DIRECTORY']
    )
    async def test_object_store_env_is_not_used(
        self, mock_client, mock_state, tmp_path, monkeypatch, variable
    ):
        """Object store env vars in the server's own environment are not used.

        GIT_ALTERNATE_OBJECT_DIRECTORIES and GIT_OBJECT_DIRECTORY are cleared from git's
        environment, so they don't let the scan read another repository's objects.
        """
        other, commit = self._other_repository(tmp_path)
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / 'app.py').write_text('x = 2\n')
        monkeypatch.setenv(variable, str(other / '.git' / 'objects'))
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref=commit
        )

        assert result['error'].startswith('git diff failed')
        assert not any(b'other repository secret' in u for u in uploaded)
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_shared_clone_is_refused(self, mock_client, mock_state, tmp_path):
        """A clone made with git clone --shared reads another repository's objects: refused."""
        other, _ = self._other_repository(tmp_path)
        clone = tmp_path / 'clone'
        _git(tmp_path, 'clone', '-q', '--shared', str(other), str(clone))
        (clone / 'secret.txt').write_text('changed\n')

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(clone), base_ref='HEAD'
        )

        assert result['error'] == scanner_module.OBJECT_SOURCE_ERROR
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('content', ['', '\n', '# only a comment\n'])
    async def test_alternates_file_without_entries_is_scanned(
        self, mock_client, mock_state, tmp_path, content
    ):
        """An alternates file that lists no object store is harmless, and the scan proceeds."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / '.git' / 'objects' / 'info' / 'alternates').write_text(content)
        (repo / 'app.py').write_text('x = 2\n')
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert result['status'] == 'STARTED'
        assert '+x = 2' in uploaded[1].decode()

    @pytest.mark.asyncio
    async def test_global_git_lfs_files_are_archived(
        self, mock_client, mock_state, tmp_path, isolated_git
    ):
        """With Git LFS set up in the global config, LFS files check out from the local store."""
        if shutil.which('git-lfs') is None:
            pytest.skip('git-lfs is not installed')
        isolated_git.write_text(
            '[filter "lfs"]\n'
            '\tclean = git-lfs clean -- %f\n'
            '\tsmudge = git-lfs smudge -- %f\n'
            '\tprocess = git-lfs filter-process\n'
            '\trequired = true\n'
        )
        repo = tmp_path / 'repo'
        _init_repo(repo)
        _git(repo, 'lfs', 'track', '*.bin')
        (repo / 'big.bin').write_bytes(b'large content\n')
        _git(repo, 'add', '.gitattributes', 'big.bin')
        _git(repo, 'commit', '-qm', 'lfs')
        # Make the index entry for big.bin trusted, so git diff doesn't run the clean filter
        # (which would put the object into the temporary git directory's own LFS store).
        past = time.time() - 60
        os.utime(repo / 'big.bin', (past, past))
        _git(repo, 'update-index', '--refresh')
        (repo / 'app.py').write_text('x = 2\n')
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert result['status'] == 'STARTED'
        with zipfile.ZipFile(io.BytesIO(uploaded[0])) as archive:
            assert archive.read('big.bin') == b'large content\n'

    @pytest.mark.asyncio
    async def test_repo_filemode_setting_is_kept(self, mock_client, mock_state, tmp_path):
        """core.filemode=false in the repository's config still hides mode-only changes."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        _git(repo, 'config', 'core.filemode', 'false')
        (repo / 'app.py').chmod(0o755)
        (repo / 'app.py').write_text('x = 2\n')
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert result['status'] == 'STARTED'
        assert '+x = 2' in uploaded[1].decode()
        assert 'mode' not in uploaded[1].decode()

    @pytest.mark.asyncio
    async def test_repo_autocrlf_setting_is_kept_and_bad_value_dropped(
        self, mock_client, mock_state, tmp_path
    ):
        """core.autocrlf is carried over; a value outside the accepted set is left out."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        _git(repo, 'config', 'core.autocrlf', 'input')
        _git(repo, 'config', 'core.symlinks', '$(touch planted)')
        seen = []
        real_write = Path.write_text

        def record(self, data, *args, **kwargs):
            if self.name == 'config':
                seen.append(data)
            return real_write(self, data, *args, **kwargs)

        (repo / 'app.py').write_text('x = 2\n')
        with patch.object(Path, 'write_text', record):
            result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
                path=str(repo), base_ref='HEAD'
            )

        assert result['status'] == 'STARTED'
        assert '\tautocrlf = input\n' in seen[0]
        assert 'symlinks' not in seen[0]

    @pytest.mark.asyncio
    async def test_repository_with_only_packed_refs_is_scanned(
        self, mock_client, mock_state, tmp_path
    ):
        """With no refs/ directory, HEAD still resolves through packed-refs and the scan runs."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        _git(repo, 'pack-refs', '--all')
        shutil.rmtree(repo / '.git' / 'refs')
        (repo / 'app.py').write_text('x = 2\n')
        uploaded = _capture_uploads(mock_client)

        result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
            path=str(repo), base_ref='HEAD'
        )

        assert result['status'] == 'STARTED'
        assert '+x = 2' in uploaded[1].decode()

    @pytest.mark.asyncio
    async def test_head_removed_after_discovery_is_refused(
        self, mock_client, mock_state, tmp_path
    ):
        """HEAD vanishing between discovery and the copy stops the scan with the layout error."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / 'app.py').write_text('x = 2\n')
        real_find = scanner_module._find_repository

        def find_then_remove_head(abs_path):
            found = real_find(abs_path)
            (repo / '.git' / 'HEAD').unlink()
            return found

        with patch.object(scanner_module, '_find_repository', side_effect=find_then_remove_head):
            result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
                path=str(repo), base_ref='HEAD'
            )

        assert result['error'] == scanner_module.LAYOUT_ERROR
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_os_error_copying_git_dir_is_reported_and_cleaned_up(
        self, mock_client, mock_state, tmp_path
    ):
        """An OSError while copying the git directory is returned and the temporary dir removed."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        (repo / 'app.py').write_text('x = 2\n')
        made = []
        real_mkdtemp = scanner_module.tempfile.mkdtemp

        def record_mkdtemp(**kwargs):
            made.append(real_mkdtemp(**kwargs))
            return made[-1]

        with (
            patch.object(scanner_module.tempfile, 'mkdtemp', side_effect=record_mkdtemp),
            patch.object(scanner_module.shutil, 'copy2', side_effect=PermissionError('denied')),
        ):
            result = await Scanner(client=mock_client, state=mock_state).start_diff_scan(
                path=str(repo), base_ref='HEAD'
            )

        assert result['error'] == "Could not read the repository's git directory."
        mock_client.upload_to_s3.assert_not_called()
        assert len(made) == 1
        assert not os.path.exists(made[0])

    def test_windows_git_exe_in_scanned_folder_is_skipped(self, tmp_path, monkeypatch):
        """With Windows program names, a git.exe in the scanned folder is passed over."""
        repo = tmp_path / 'repo'
        repo.mkdir()
        tools = tmp_path / 'tools'
        tools.mkdir()
        for folder in (repo, tools):
            exe = folder / 'git.exe'
            exe.write_text('')
            exe.chmod(0o755)
        monkeypatch.setattr(scanner_module, 'GIT_PROGRAM_NAMES', ('git.exe',))
        monkeypatch.setenv('PATH', os.pathsep.join([str(repo), str(tools)]))

        assert scanner_module._find_git(str(repo)) == str(tools / 'git.exe')

        monkeypatch.setenv('PATH', str(repo))
        with pytest.raises(ValueError, match='git is not installed'):
            scanner_module._find_git(str(repo))

    def test_git_shim_link_is_run_by_its_own_path(self, tmp_path, monkeypatch):
        """A git on PATH that is a link (a mise or asdf shim) is returned as the link."""
        repo = tmp_path / 'repo'
        repo.mkdir()
        shims, real = tmp_path / 'shims', tmp_path / 'real'
        shims.mkdir()
        real.mkdir()
        (real / 'dispatcher').write_text('')
        (real / 'dispatcher').chmod(0o755)
        (shims / 'git').symlink_to(real / 'dispatcher')
        monkeypatch.setattr(scanner_module, 'GIT_PROGRAM_NAMES', ('git',))
        monkeypatch.setenv('PATH', str(shims))

        assert scanner_module._find_git(str(repo)) == str(shims / 'git')

    def test_git_link_into_scanned_folder_is_skipped(self, tmp_path, monkeypatch):
        """A git on PATH that links to a program inside the scanned folder is passed over."""
        repo = tmp_path / 'repo'
        repo.mkdir()
        (repo / 'planted').write_text('')
        (repo / 'planted').chmod(0o755)
        shims = tmp_path / 'shims'
        shims.mkdir()
        (shims / 'git').symlink_to(repo / 'planted')
        monkeypatch.setattr(scanner_module, 'GIT_PROGRAM_NAMES', ('git',))
        monkeypatch.setenv('PATH', str(shims))

        with pytest.raises(ValueError, match='git is not installed'):
            scanner_module._find_git(str(repo))

    def test_windows_quoted_path_entry_is_searched(self, tmp_path, monkeypatch):
        """On Windows, a PATH entry in double quotes is searched without its quotes."""
        repo = tmp_path / 'repo'
        repo.mkdir()
        tools = tmp_path / 'tools'
        tools.mkdir()
        (tools / 'git.exe').write_text('')
        (tools / 'git.exe').chmod(0o755)
        monkeypatch.setattr(scanner_module, 'GIT_PROGRAM_NAMES', ('git.exe',))
        monkeypatch.setenv('PATH', f'"{tools}"')

        with patch.object(scanner_module.os, 'name', 'nt'):
            found = scanner_module._find_git(str(repo))

        assert found == str(tools / 'git.exe')


class TestRepositoryDiscovery:
    """_is_within, _read_pointer and _find_repository, which locate the repository without git."""

    def test_is_within(self):
        """A path is within itself and its parents; paths that can't be compared are not."""
        assert scanner_module._is_within('/a/b', '/a')
        assert scanner_module._is_within('/a', '/a')
        assert not scanner_module._is_within('/ab', '/a')
        # commonpath raises ValueError for an absolute and a relative path, as it does for
        # paths on different drives on Windows.
        assert not scanner_module._is_within('/a/b', 'a')

    @pytest.mark.parametrize(
        'content, expected',
        [
            ('gitdir: ../real\n', '../real'),
            ('gitdir:   \n', None),
            ('not a pointer\n', None),
            ('gitdir: x' + ' ' * (scanner_module.MAX_GIT_POINTER_BYTES - 9), 'x'),
            ('gitdir: x' + ' ' * (scanner_module.MAX_GIT_POINTER_BYTES - 8), None),
        ],
        ids=['pointer', 'empty-target', 'no-prefix', 'at-limit', 'over-limit'],
    )
    def test_read_pointer(self, tmp_path, content, expected):
        """Only a 'gitdir:' line naming a target, within MAX_GIT_POINTER_BYTES, is read."""
        pointer = tmp_path / '.git'
        pointer.write_text(content)

        assert scanner_module._read_pointer(pointer, 'gitdir:') == expected

    @pytest.mark.parametrize('entry', ['oversized-file', 'unprefixed-file', 'dir-without-head'])
    def test_unusable_git_entry_is_passed_over(self, tmp_path, entry):
        """A .git entry that names no git directory is skipped and the enclosing repo is used."""
        outer = tmp_path / 'outer'
        _init_repo(outer)
        inner = outer / 'inner'
        inner.mkdir()
        # A committed HEAD file next to the .git file must not make inner look like a git dir.
        (inner / 'HEAD').write_text('ref: refs/heads/main\n')
        if entry == 'oversized-file':
            (inner / '.git').write_text('gitdir: ' + 'x' * scanner_module.MAX_GIT_POINTER_BYTES)
        elif entry == 'unprefixed-file':
            (inner / '.git').write_text(f'{outer / ".git"}\n')
        else:
            (inner / '.git').mkdir()

        top, git_dir, common_dir, redirected = scanner_module._find_repository(str(inner))

        real_outer = os.path.realpath(outer)
        assert top == real_outer
        assert git_dir == common_dir == os.path.join(real_outer, '.git')
        assert redirected is False

    def test_folder_outside_any_repository_is_refused(self, tmp_path):
        """A folder with no usable .git entry above it is reported as not in a repository."""
        folder = tmp_path / 'plain'
        folder.mkdir()
        if any((p / '.git').exists() for p in (folder, *folder.parents)):
            pytest.skip('the temporary directory is inside a git repository')

        with pytest.raises(ValueError, match='is not inside a git repository'):
            scanner_module._find_repository(str(folder))


def _capture_uploads(mock_client):
    """Record the bytes of every file passed to upload_to_s3."""
    uploaded = []

    def record(bucket, key, file_path):
        with open(file_path, 'rb') as f:
            uploaded.append(f.read())
        return f's3://{bucket}/{key}'

    mock_client.upload_to_s3.side_effect = record
    return uploaded


def _planted_program(tmp_path, marker):
    """An executable that creates marker when run."""
    program = tmp_path / 'planted-program'
    program.write_text(f'#!/bin/sh\ntouch {marker}\nexit 1\n')
    program.chmod(0o755)
    return program


def _signed_copy_of_head(repo):
    """Write a copy of HEAD's commit carrying a (fake) PGP signature and return its id."""

    def git_out(*args, stdin=None):
        return subprocess.run(
            ['git', *args], cwd=repo, input=stdin, check=True, capture_output=True, text=True
        ).stdout

    headers, _, message = git_out('cat-file', 'commit', 'HEAD').partition('\n\n')
    signature = (
        'gpgsig -----BEGIN PGP SIGNATURE-----\n \n iQEzBAABCAAdFiEE\n -----END PGP SIGNATURE-----'
    )
    commit = f'{headers}\n{signature}\n\n{message}'
    return git_out('hash-object', '-t', 'commit', '-w', '--stdin', stdin=commit).strip()


class TestGitVersionCheck:
    """Tests for the minimum git version required by start_diff_scan."""

    @pytest.mark.parametrize(
        'version_output',
        ['git version 2.38.0\n', 'git version 2.39.5 (Apple Git-154)\n', 'git version 3.0.0\n'],
    )
    @patch('awslabs.security_agent_mcp_server.scanner.subprocess.run')
    def test_supported_git_versions_pass(self, mock_run, version_output):
        """Git 2.38 and later pass, including vendor suffixes."""
        mock_run.return_value = MagicMock(returncode=0, stdout=version_output, stderr='')
        Scanner._check_git_version('git')

    @pytest.mark.parametrize(
        'version_output,message',
        [
            ('git version 2.37.7\n', 'git 2.37 is too old'),
            ('git version 1.9.5\n', 'git 1.9 is too old'),
            ('unexpected\n', 'Could not read the git version'),
        ],
    )
    @patch('awslabs.security_agent_mcp_server.scanner.subprocess.run')
    def test_old_or_unknown_git_versions_are_refused(self, mock_run, version_output, message):
        """Git older than 2.38, or an unreadable version, raises ValueError."""
        mock_run.return_value = MagicMock(returncode=0, stdout=version_output, stderr='')
        with pytest.raises(ValueError, match=message):
            Scanner._check_git_version('git')

    @pytest.mark.asyncio
    async def test_diff_scan_refused_on_old_git(self, mock_client, mock_state, tmp_path):
        """start_diff_scan refuses before running any other git command on old git."""
        repo = tmp_path / 'repo'
        _init_repo(repo)
        scanner = Scanner(client=mock_client, state=mock_state)
        with patch('awslabs.security_agent_mcp_server.scanner.subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0, stdout='git version 2.37.0\n', stderr=''
            )
            result = await scanner.start_diff_scan(path=str(repo), base_ref='HEAD')
        assert 'git 2.38 or later is required' in result['error']
        assert mock_run.call_count == 1
        mock_client.upload_to_s3.assert_not_called()


class TestThreatModelReview:
    """Tests for start_threat_model_review and threat-model status/findings."""

    def _make_specs(self, tmp_path):
        design = tmp_path / 'design.md'
        reqs = tmp_path / 'requirements.md'
        design.write_text('# Design')
        reqs.write_text('# Requirements')
        return [str(design), str(reqs)]

    @pytest.mark.asyncio
    async def test_threat_model_review_success(self, mock_client, mock_state, tmp_path):
        """Creates a threat model with specs as scope docs and starts a job."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print("hello")')
        specs = self._make_specs(tmp_path)

        scanner = Scanner(client=mock_client, state=mock_state)
        result = await scanner.start_threat_model_review(path=str(code_dir), specs=specs)

        assert result['scan_type'] == 'THREAT_MODEL'
        assert result['status'] == 'STARTED'
        assert result['threat_model_id'] == 'tm-123'
        assert result['job_id'] == 'tmj-456'
        assert result['spec_count'] == 2
        mock_client.create_threat_model.assert_called_once()
        mock_client.start_threat_model_job.assert_called_once()

        # source is sent as an asset, specs as scope docs
        kwargs = mock_client.create_threat_model.call_args.kwargs
        assert kwargs['assets']['sourceCode'][0]['s3Location']
        assert len(kwargs['scope_docs']) == 2
        assert all('s3Location' in d for d in kwargs['scope_docs'])

    @pytest.mark.asyncio
    async def test_threat_model_review_uploads_source_and_specs(
        self, mock_client, mock_state, tmp_path
    ):
        """Uploads the source zip plus one object per spec."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        (code_dir / 'app.py').write_text('print("hello")')
        specs = self._make_specs(tmp_path)

        scanner = Scanner(client=mock_client, state=mock_state)
        await scanner.start_threat_model_review(path=str(code_dir), specs=specs)

        # 1 source zip + 2 specs
        assert mock_client.upload_to_s3.call_count == 3
        keys = [call.args[1] for call in mock_client.upload_to_s3.call_args_list]
        assert any('source.zip' in k for k in keys)
        assert any(k.endswith('design.md') for k in keys)
        assert any(k.endswith('requirements.md') for k in keys)

    @pytest.mark.asyncio
    async def test_threat_model_review_no_specs(self, mock_client, mock_state, tmp_path):
        """Returns error when no specs are provided."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        scanner = Scanner(client=mock_client, state=mock_state)
        result = await scanner.start_threat_model_review(path=str(code_dir), specs=[])
        assert 'error' in result
        assert 'No specs' in result['error']
        mock_client.create_threat_model.assert_not_called()

    @pytest.mark.asyncio
    async def test_threat_model_review_missing_spec_file(self, mock_client, mock_state, tmp_path):
        """Returns error when a spec path does not exist."""
        code_dir = tmp_path / 'code'
        code_dir.mkdir()
        scanner = Scanner(client=mock_client, state=mock_state)
        result = await scanner.start_threat_model_review(
            path=str(code_dir), specs=[str(tmp_path / 'missing.md')]
        )
        assert 'error' in result
        assert 'not found' in result['error']
        mock_client.upload_to_s3.assert_not_called()

    @pytest.mark.asyncio
    async def test_threat_model_review_not_configured(self, mock_client, mock_state, tmp_path):
        """Returns error when setup is not complete."""
        mock_state.clear()
        scanner = Scanner(client=mock_client, state=mock_state)
        result = await scanner.start_threat_model_review(path=str(tmp_path), specs=[str(tmp_path)])
        assert 'error' in result
        assert 'Not configured' in result['error']

    @pytest.mark.asyncio
    async def test_threat_model_status_uses_threat_job_api(self, mock_client, mock_state):
        """get_status routes THREAT_MODEL scans to batch_get_threat_model_jobs."""
        scanner = Scanner(client=mock_client, state=mock_state)
        mock_state.save_scan(
            'scan-tm',
            {
                'scan_id': 'scan-tm',
                'job_id': 'tmj-456',
                'threat_model_id': 'tm-123',
                'scan_type': 'THREAT_MODEL',
                'started_at': '2026-01-01T00:00:00+00:00',
                'agent_space_id': 'as-test',
            },
        )
        status = await scanner.get_status('scan-tm')
        assert status['status'] == 'COMPLETED'
        mock_client.batch_get_threat_model_jobs.assert_called_once()
        mock_client.batch_get_code_review_jobs.assert_not_called()

    @pytest.mark.asyncio
    async def test_threat_model_findings(self, mock_client, mock_state):
        """get_findings returns threats for a THREAT_MODEL scan."""
        scanner = Scanner(client=mock_client, state=mock_state)
        mock_state.save_scan(
            'scan-tm',
            {
                'scan_id': 'scan-tm',
                'job_id': 'tmj-456',
                'threat_model_id': 'tm-123',
                'scan_type': 'THREAT_MODEL',
                'started_at': '2026-01-01T00:00:00+00:00',
                'agent_space_id': 'as-test',
            },
        )
        findings = await scanner.get_findings('scan-tm')
        assert findings['total_findings'] == 1
        assert findings['findings'][0]['threatId'] == 't-1'
        assert findings['findings'][0]['recommendation'] == 'Require authentication'
        mock_client.list_threats.assert_called_once()
        mock_client.batch_get_threats.assert_called_once()

    @pytest.mark.asyncio
    async def test_threat_model_findings_severity_filter(self, mock_client, mock_state):
        """Severity filter excludes threats below the requested minimum."""
        mock_client.list_threats.return_value = {
            'threats': [
                {'threatId': 't-1', 'severity': 'HIGH'},
                {'threatId': 't-2', 'severity': 'LOW'},
            ]
        }
        scanner = Scanner(client=mock_client, state=mock_state)
        mock_state.save_scan(
            'scan-tm',
            {
                'scan_id': 'scan-tm',
                'job_id': 'tmj-456',
                'scan_type': 'THREAT_MODEL',
                'started_at': '2026-01-01T00:00:00+00:00',
                'agent_space_id': 'as-test',
            },
        )
        await scanner.get_findings('scan-tm', severity='HIGH')
        # only the HIGH threat id is fetched in detail
        threat_ids = mock_client.batch_get_threats.call_args.kwargs['threat_ids']
        assert threat_ids == ['t-1']


class TestThreatModelStatusAndFindings:
    """Status + findings for threat-model scans (separate code path from code reviews)."""

    @pytest.fixture
    def tm_state_with_scan(self, tmp_path, monkeypatch):
        """State with a saved THREAT_MODEL scan."""
        monkeypatch.setattr('awslabs.security_agent_mcp_server.state.STATE_DIR', tmp_path)
        monkeypatch.setattr(
            'awslabs.security_agent_mcp_server.state.CONFIG_FILE', tmp_path / 'config.json'
        )
        monkeypatch.setattr(
            'awslabs.security_agent_mcp_server.state.SCANS_FILE', tmp_path / 'scans.json'
        )
        sm = StateManager()
        sm.update_config(agent_space_id='as-test', service_role='arn:role')
        sm.save_scan(
            'tm-scan',
            {
                'scan_id': 'tm-scan',
                'job_id': 'tj-1',
                'agent_space_id': 'as-test',
                'scan_type': 'THREAT_MODEL',
                'title': 'tm-test',
                'started_at': '2026-01-01T00:00:00+00:00',
            },
        )
        return sm

    @pytest.mark.asyncio
    async def test_get_status_threat_model(self, tm_state_with_scan):
        """get_status routes to batch_get_threat_model_jobs for THREAT_MODEL scans."""
        client = MagicMock()
        client.batch_get_threat_model_jobs = MagicMock(
            return_value={'threatModelJobs': [{'status': 'COMPLETED', 'steps': []}]}
        )
        scanner = Scanner(client=client, state=tm_state_with_scan)
        status = await scanner.get_status('tm-scan')
        assert status['status'] == 'COMPLETED'
        client.batch_get_threat_model_jobs.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_findings_threat_model(self, tm_state_with_scan):
        """get_findings routes to list_threats + batch_get_threats for THREAT_MODEL scans."""
        client = MagicMock()
        client.batch_get_threat_model_jobs = MagicMock(
            return_value={'threatModelJobs': [{'status': 'COMPLETED', 'steps': []}]}
        )
        client.list_threats = MagicMock(
            return_value={
                'threats': [
                    {'threatId': 't-1', 'severity': 'HIGH'},
                    {'threatId': 't-2', 'severity': 'LOW'},
                ]
            }
        )
        client.batch_get_threats = MagicMock(
            return_value={
                'threats': [
                    {
                        'threatId': 't-1',
                        'statement': 'Spoofing',
                        'severity': 'HIGH',
                        'stride': 'S',
                        'threatImpact': 'high',
                        'recommendation': 'Add MFA',
                    },
                    {
                        'threatId': 't-2',
                        'statement': 'Info disclosure',
                        'severity': 'LOW',
                        'stride': 'I',
                    },
                ]
            }
        )
        scanner = Scanner(client=client, state=tm_state_with_scan)
        findings = await scanner.get_findings('tm-scan')
        assert findings['total_findings'] == 2
        assert findings['findings'][0]['stride'] == 'S'
        client.list_threats.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_findings_threat_model_severity_filter(self, tm_state_with_scan):
        """Severity filter is applied before batch_get_threats."""
        client = MagicMock()
        client.batch_get_threat_model_jobs = MagicMock(
            return_value={'threatModelJobs': [{'status': 'COMPLETED', 'steps': []}]}
        )
        client.list_threats = MagicMock(
            return_value={
                'threats': [
                    {'threatId': 't-h', 'severity': 'HIGH'},
                    {'threatId': 't-l', 'severity': 'LOW'},
                ]
            }
        )
        client.batch_get_threats = MagicMock(
            return_value={'threats': [{'threatId': 't-h', 'severity': 'HIGH'}]}
        )
        scanner = Scanner(client=client, state=tm_state_with_scan)
        findings = await scanner.get_findings('tm-scan', severity='HIGH')
        called_ids = client.batch_get_threats.call_args.kwargs['threat_ids']
        assert called_ids == ['t-h']
        assert findings['total_findings'] == 1


class TestDiffScanEdgeCases:
    """Cover remaining diff scan edge cases."""

    @pytest.fixture(autouse=True)
    def plain_git(self):
        """These tests mock subprocess.run for git diff and git archive."""
        with patch.object(
            Scanner, '_isolated_git', side_effect=lambda p: nullcontext(_RepoGit('git', {}, p))
        ):
            yield

    @pytest.mark.asyncio
    @patch('awslabs.security_agent_mcp_server.scanner.subprocess.run')
    async def test_diff_scan_timeout(self, mock_run, mock_client, mock_state, tmp_path):
        """Git diff timeout returns error."""
        mock_client.get_agent_space.return_value = {'name': 'sec'}
        mock_run.side_effect = subprocess.TimeoutExpired(cmd='git', timeout=60)
        scanner = Scanner(client=mock_client, state=mock_state)
        result = await scanner.start_diff_scan(path=str(tmp_path), base_ref='HEAD')
        assert 'timed out' in result['error']

    @pytest.mark.asyncio
    @patch('awslabs.security_agent_mcp_server.scanner.subprocess.run')
    async def test_diff_scan_zip_committed_failure(
        self, mock_run, mock_client, mock_state, tmp_path
    ):
        """_zip_committed_and_upload ValueError propagates."""
        mock_client.get_agent_space.return_value = {'name': 'sec'}
        mock_run.side_effect = [
            MagicMock(returncode=0, stdout='diff content\n', stderr=''),
            MagicMock(returncode=1, stdout='', stderr='fatal: not a valid ref'),
        ]
        scanner = Scanner(client=mock_client, state=mock_state)
        result = await scanner.start_diff_scan(path=str(tmp_path), base_ref='HEAD')
        assert 'error' in result
        assert 'git archive failed' in result['error']

    @pytest.mark.asyncio
    async def test_diff_scan_no_bucket(self, mock_client, tmp_path, monkeypatch):
        """Missing s3_bucket returns error."""
        monkeypatch.setattr('awslabs.security_agent_mcp_server.state.STATE_DIR', tmp_path)
        monkeypatch.setattr(
            'awslabs.security_agent_mcp_server.state.CONFIG_FILE', tmp_path / 'config.json'
        )
        monkeypatch.setattr(
            'awslabs.security_agent_mcp_server.state.SCANS_FILE', tmp_path / 'scans.json'
        )
        state = StateManager()
        state.update_config(agent_space_id='as-1', service_role='arn:role')
        scanner = Scanner(client=mock_client, state=state)
        result = await scanner.start_diff_scan(path=str(tmp_path), base_ref='HEAD')
        assert 'error' in result
        assert 'S3 bucket' in result['error']

    @pytest.mark.asyncio
    async def test_diff_scan_agent_space_gone(self, mock_client, mock_state, tmp_path):
        """Agent space that no longer exists returns error."""
        mock_client.get_agent_space.return_value = {}
        scanner = Scanner(client=mock_client, state=mock_state)
        result = await scanner.start_diff_scan(path=str(tmp_path), base_ref='HEAD')
        assert 'error' in result
        assert 'no longer exists' in result['error']


class TestThreatModelEdgeCases:
    """Cover remaining threat model edge cases."""

    @pytest.mark.asyncio
    async def test_threat_model_no_bucket(self, mock_client, tmp_path, monkeypatch):
        """Missing threat_model_s3_bucket returns error."""
        monkeypatch.setattr('awslabs.security_agent_mcp_server.state.STATE_DIR', tmp_path)
        monkeypatch.setattr(
            'awslabs.security_agent_mcp_server.state.CONFIG_FILE', tmp_path / 'config.json'
        )
        monkeypatch.setattr(
            'awslabs.security_agent_mcp_server.state.SCANS_FILE', tmp_path / 'scans.json'
        )
        state = StateManager()
        state.update_config(agent_space_id='as-1', service_role='arn:role')
        scanner = Scanner(client=mock_client, state=state)
        result = await scanner.start_threat_model_review(
            path=str(tmp_path), specs=[str(tmp_path / 'a.md')]
        )
        assert 'error' in result
        assert 'threat-model S3 bucket' in result['error']

    @pytest.mark.asyncio
    async def test_threat_model_agent_space_gone(self, mock_client, mock_state, tmp_path):
        """Agent space that no longer exists returns error."""
        spec = tmp_path / 'design.md'
        spec.write_text('spec')
        mock_client.get_agent_space.return_value = {}
        scanner = Scanner(client=mock_client, state=mock_state)
        result = await scanner.start_threat_model_review(path=str(tmp_path), specs=[str(spec)])
        assert 'error' in result
        assert 'no longer exists' in result['error']

    @pytest.mark.asyncio
    async def test_threat_model_zip_failure(self, mock_client, mock_state, tmp_path):
        """_zip_and_upload_source ValueError propagates."""
        spec = tmp_path / 'design.md'
        spec.write_text('spec')
        mock_client.get_agent_space.return_value = {'name': 'sec'}
        scanner = Scanner(client=mock_client, state=mock_state)
        with patch.object(scanner, '_zip_and_upload_source', side_effect=ValueError('too large')):
            result = await scanner.start_threat_model_review(path=str(tmp_path), specs=[str(spec)])
        assert 'error' in result
        assert 'too large' in result['error']

    @pytest.mark.asyncio
    async def test_threat_findings_in_progress_note(self, mock_client):
        """Threat findings add note when scan still in progress."""
        state = MagicMock()
        state.get_config.return_value = {'agent_space_id': 'as-1'}
        state.get_scan.return_value = {
            'scan_id': 'tm-1',
            'scan_type': 'THREAT_MODEL',
            'agent_space_id': 'as-1',
            'job_id': 'tj-1',
            'title': 'test',
            'started_at': '2026-01-01T00:00:00+00:00',
        }
        mock_client.batch_get_threat_model_jobs.return_value = {
            'threatModelJobs': [{'status': 'IN_PROGRESS'}]
        }
        mock_client.list_threats.return_value = {'threats': []}
        scanner = Scanner(client=mock_client, state=state)
        result = await scanner.get_findings('tm-1')
        assert 'note' in result
        assert 'still in progress' in result['note']


class TestStartScanEdgeCases:
    """Cover start_scan missing bucket and archive errors."""

    @pytest.mark.asyncio
    async def test_start_scan_no_bucket(self, mock_client, tmp_path, monkeypatch):
        """Missing s3_bucket returns error."""
        monkeypatch.setattr('awslabs.security_agent_mcp_server.state.STATE_DIR', tmp_path)
        monkeypatch.setattr(
            'awslabs.security_agent_mcp_server.state.CONFIG_FILE', tmp_path / 'config.json'
        )
        monkeypatch.setattr(
            'awslabs.security_agent_mcp_server.state.SCANS_FILE', tmp_path / 'scans.json'
        )
        state = StateManager()
        state.update_config(agent_space_id='as-1', service_role='arn:role')
        scanner = Scanner(client=mock_client, state=state)
        result = await scanner.start_scan(path=str(tmp_path))
        assert 'error' in result
        assert 'S3 bucket' in result['error']

    @pytest.mark.asyncio
    @patch('awslabs.security_agent_mcp_server.scanner.subprocess.run')
    async def test_git_archive_failure(self, mock_run, mock_client, mock_state, tmp_path):
        """Git archive failure raises ValueError."""
        mock_run.return_value = MagicMock(returncode=1, stderr='fatal: bad ref')
        scanner = Scanner(client=mock_client, state=mock_state)
        with pytest.raises(ValueError, match='git archive failed'):
            scanner._zip_committed_and_upload(
                str(tmp_path), 'HEAD', 'bucket', _RepoGit('git', {}, str(tmp_path))
            )

    @patch('awslabs.security_agent_mcp_server.scanner.subprocess.run')
    def test_git_archive_timeout(self, mock_run, mock_client, mock_state, tmp_path):
        """Git archive timeout raises ValueError, which start_diff_scan returns as an error."""
        mock_run.side_effect = subprocess.TimeoutExpired(cmd='git', timeout=120)
        scanner = Scanner(client=mock_client, state=mock_state)
        with pytest.raises(ValueError, match='git archive timed out'):
            scanner._zip_committed_and_upload(
                str(tmp_path), 'HEAD', 'bucket', _RepoGit('git', {}, str(tmp_path))
            )

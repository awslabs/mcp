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

"""Tests for the permissions of the log files."""

import os
import pytest
import stat
import subprocess
import sys
from awslabs.cloudwatch_applicationsignals_mcp_server import server
from awslabs.cloudwatch_applicationsignals_mcp_server.utils import open_owner_only
from unittest.mock import patch


pytestmark = pytest.mark.skipif(sys.platform == 'win32', reason='POSIX file permissions')


def test_server_log_is_owner_only(tmp_path):
    """Test that only the owner can read the log file that the server opens at startup."""
    subprocess.run(
        [sys.executable, '-c', 'import awslabs.cloudwatch_applicationsignals_mcp_server.server'],
        env={**os.environ, 'AUDITOR_LOG_PATH': str(tmp_path)},
        check=True,
    )

    assert stat.S_IMODE((tmp_path / 'aws_cli.log').stat().st_mode) == 0o600


def test_server_goes_on_without_a_log_file_it_cannot_open(tmp_path):
    """Test that a symlink at the log path is not followed and does not stop the server."""
    target = tmp_path / 'target'
    target.write_text('untouched')
    target.chmod(0o644)
    log_file = tmp_path / 'aws_cli.log'
    log_file.symlink_to(target)

    with patch.object(server.logger, 'warning') as mock_warning:
        server._add_log_file(str(log_file))

    mock_warning.assert_called_once()
    assert str(log_file) in mock_warning.call_args.args[0]
    assert target.read_text() == 'untouched'
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


@pytest.mark.parametrize('directory_mode', [0o1777, 0o755], ids=['shared', 'not-shared'])
def test_file_of_another_user(tmp_path, monkeypatch, directory_mode):
    """Test that a file of another user is refused only where everybody can create files."""
    log_file = tmp_path / 'aws_api.log'
    log_file.write_text('')
    log_file.chmod(0o666)
    tmp_path.chmod(directory_mode)
    other_uid = os.geteuid() + 1
    monkeypatch.setattr(os, 'geteuid', lambda: other_uid)

    if directory_mode == 0o1777:
        with patch('os.close', wraps=os.close) as mock_close:
            with pytest.raises(PermissionError, match='belongs to another user'):
                open_owner_only(str(log_file), os.O_WRONLY)
        mock_close.assert_called_once()
    else:
        # Only its owner could change the mode, so a chmod would stop the logging
        os.close(open_owner_only(str(log_file), os.O_WRONLY))
    assert stat.S_IMODE(log_file.stat().st_mode) == 0o666


def test_device_keeps_its_mode():
    """Test that logging to /dev/null does not change the mode of the device."""
    with patch('os.fchmod') as mock_fchmod:
        with open(os.devnull, 'a', opener=open_owner_only) as f:
            f.write('discarded')

    mock_fchmod.assert_not_called()


def test_log_is_written_without_posix_functions(tmp_path, monkeypatch):
    """Test that a platform without file ownership, such as Windows, still writes the log."""
    monkeypatch.delattr(os, 'O_NOFOLLOW')
    monkeypatch.delattr(os, 'geteuid')
    monkeypatch.delattr(os, 'fchmod')
    log_file = tmp_path / 'aws_api.log'

    with open(log_file, 'a', opener=open_owner_only) as f:
        f.write('entry')

    assert log_file.read_text() == 'entry'

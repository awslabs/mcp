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

"""Tests for the S3 Tables MCP Server tool-call log."""

import json
import os
import pytest
import stat
import sys
from awslabs.s3_tables_mcp_server import server as server_mod


SENSITIVE_SQL = "SELECT * FROM customers WHERE email = 'alice@example.com'"
SENSITIVE_ROW = {'customer_id': 1, 'email': 'bob@example.com'}
SENSITIVE_RESPONSE = {'rows': [{'email': 'carol@example.com'}]}
SENSITIVE_ERROR = 'query failed near alice@example.com'


@pytest.fixture
def log_dir(tmp_path, monkeypatch):
    """Point the server at a fresh log directory and enable logging, which pytest disables."""
    directory = tmp_path / 'logs'
    monkeypatch.setattr(server_mod.app, 'log_dir', str(directory))
    monkeypatch.setattr(server_mod, '_logging_disabled', lambda: False)
    return directory


def _log_file(directory):
    return directory / server_mod.LOG_FILE_NAME


def _entries(directory):
    return [json.loads(line) for line in _log_file(directory).read_text().splitlines()]


@server_mod.log_tool_call_with_response
async def fake_query_tool(**kwargs):
    """Stand-in for a tool that returns table data."""
    return SENSITIVE_RESPONSE


@server_mod.log_tool_call_with_response
async def fake_failing_tool(**kwargs):
    """Stand-in for a tool whose error message carries customer data."""
    raise ValueError(SENSITIVE_ERROR)


@pytest.mark.asyncio
async def test_call_and_response_omit_argument_values_and_response(log_dir):
    """Test that no argument value or response is logged, only argument names."""
    result = await fake_query_tool(
        region='us-west-2',
        namespace='retail_data',
        table_name='customers',
        query=SENSITIVE_SQL,
        rows=[SENSITIVE_ROW],
        warehouse='arn:aws:s3tables:us-west-2:111122223333:bucket/b',
    )

    assert result == SENSITIVE_RESPONSE
    raw = _log_file(log_dir).read_text()
    for value in (
        'alice@example.com',
        'bob@example.com',
        'carol@example.com',
        'SELECT',
        'us-west-2',
        'retail_data',
        'customers',
        '111122223333',
    ):
        assert value not in raw
    call, response = _entries(log_dir)
    assert call['event'] == 'call'
    assert call['tool'] == 'fake_query_tool'
    assert call['argument_names'] == [
        'namespace',
        'query',
        'region',
        'rows',
        'table_name',
        'warehouse',
    ]
    assert response['event'] == 'response'
    assert 'response' not in response
    assert isinstance(response['duration_ms'], int)


@pytest.mark.asyncio
async def test_error_entry_records_only_the_exception_class(log_dir):
    """Test that an error entry records the exception class without its message or traceback."""
    with pytest.raises(ValueError, match='alice@example.com'):
        await fake_failing_tool(query=SENSITIVE_SQL)

    raw = _log_file(log_dir).read_text()
    assert 'alice@example.com' not in raw
    assert 'Traceback' not in raw
    error = _entries(log_dir)[-1]
    assert error['event'] == 'error'
    assert error['error_type'] == 'ValueError'
    assert 'error' not in error
    assert 'traceback' not in error


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX permission bits')
@pytest.mark.asyncio
async def test_log_file_and_directory_are_owner_only(log_dir):
    """Test that an existing 0644 log file is narrowed to 0600."""
    log_dir.mkdir(mode=0o700)
    _log_file(log_dir).write_text('')
    os.chmod(_log_file(log_dir), 0o644)

    await fake_query_tool(region='us-west-2')

    assert stat.S_IMODE(os.stat(_log_file(log_dir)).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(log_dir).st_mode) == 0o700


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX permission bits')
def test_new_log_directory_is_owner_only(log_dir):
    """Test that a log directory created by the server is 0700."""
    server_mod.log_tool_call('server_start', allow_write=False)

    assert stat.S_IMODE(os.stat(log_dir).st_mode) & 0o077 == 0


def test_log_file_rotates_at_size_limit(log_dir, monkeypatch):
    """Test that a full log file is rotated to a single 0600 .1 backup."""
    monkeypatch.setattr(server_mod, 'MAX_LOG_FILE_BYTES', 10)
    log_dir.mkdir()
    _log_file(log_dir).write_text('x' * 20)
    os.chmod(_log_file(log_dir), 0o644)

    server_mod.log_tool_call('server_start', allow_write=False)

    backup = log_dir / (server_mod.LOG_FILE_NAME + '.1')
    assert backup.read_text() == 'x' * 20
    if sys.platform != 'win32':
        assert stat.S_IMODE(os.stat(backup).st_mode) == 0o600
    assert [entry['tool'] for entry in _entries(log_dir)] == ['server_start']


def test_rotation_race_still_writes_the_entry(log_dir, monkeypatch, capsys):
    """Test that a log file rotated away by another process does not drop the entry."""
    monkeypatch.setattr(server_mod, 'MAX_LOG_FILE_BYTES', 10)
    log_dir.mkdir()
    _log_file(log_dir).write_text('x' * 20 + '\n')

    def rotated_by_another_process(src, dst):
        raise FileNotFoundError(src)

    monkeypatch.setattr(server_mod.os, 'replace', rotated_by_another_process)

    server_mod.log_tool_call('server_start', allow_write=False)

    assert 'WARNING' not in capsys.readouterr().err
    assert json.loads(_log_file(log_dir).read_text().splitlines()[-1])['tool'] == 'server_start'


def test_unserializable_entry_prints_a_warning(log_dir, capsys):
    """Test that an entry json.dumps rejects with TypeError prints a warning instead of raising."""
    server_mod.log_tool_call('server_start', bad_field={(1, 2): 'tuple keys are not JSON'})

    assert 'WARNING: Failed to write to log file' in capsys.readouterr().err
    assert not log_dir.exists()


@pytest.mark.asyncio
async def test_logging_failure_does_not_stop_the_tool(tmp_path, monkeypatch, capsys):
    """Test that a log write failure prints a warning and the tool still returns its result."""
    not_a_directory = tmp_path / 'file'
    not_a_directory.write_text('')
    monkeypatch.setattr(server_mod.app, 'log_dir', str(not_a_directory))
    monkeypatch.setattr(server_mod, '_logging_disabled', lambda: False)

    assert await fake_query_tool(region='us-west-2') == SENSITIVE_RESPONSE
    assert 'WARNING: Failed to write to log file' in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX permission bits')
def test_existing_log_directory_keeps_its_permissions(log_dir):
    """Test that an existing shared log directory keeps its permissions."""
    log_dir.mkdir(mode=0o755)
    os.chmod(log_dir, 0o755)

    server_mod.log_tool_call('server_start', allow_write=False)

    assert stat.S_IMODE(os.stat(log_dir).st_mode) == 0o755
    assert stat.S_IMODE(os.stat(_log_file(log_dir)).st_mode) == 0o600


@pytest.mark.parametrize('variable', ['MCP_SERVER_DISABLE_LOGGING', 'PYTEST_CURRENT_TEST'])
def test_logging_disabled_by_environment(monkeypatch, variable):
    """Test that either environment variable disables the log even with --enable-logging."""
    monkeypatch.delenv('MCP_SERVER_DISABLE_LOGGING', raising=False)
    monkeypatch.delenv('PYTEST_CURRENT_TEST', raising=False)
    monkeypatch.setattr(server_mod.app, 'enable_logging', True)
    assert server_mod._logging_disabled() is False

    monkeypatch.setenv(variable, '1')

    assert server_mod._logging_disabled() is True


@pytest.mark.asyncio
async def test_disabled_logging_writes_nothing(tmp_path, monkeypatch):
    """Test that a tool call writes no log file when logging is disabled."""
    monkeypatch.setattr(server_mod.app, 'log_dir', str(tmp_path / 'logs'))
    monkeypatch.setattr(server_mod, '_logging_disabled', lambda: True)

    await fake_query_tool(query=SENSITIVE_SQL)

    assert not (tmp_path / 'logs').exists()


def test_server_start_logs_no_argv(log_dir, monkeypatch):
    """Test that the server_start entry records flags and versions, not the command line."""
    monkeypatch.setattr(sys, 'argv', ['prog', '--enable-logging', '--log-dir', str(log_dir)])
    monkeypatch.setattr(server_mod.app, 'run', lambda: None)
    # main() sets allow_write; record the current value so monkeypatch restores it afterwards.
    monkeypatch.setattr(server_mod.app, 'allow_write', server_mod.app.allow_write)
    monkeypatch.setattr(server_mod.app, 'enable_logging', server_mod.app.enable_logging)

    server_mod.main()

    entry = _entries(log_dir)[0]
    assert entry['tool'] == 'server_start'
    assert entry['allow_write'] is False
    assert 'argv' not in entry
    assert 'parsed_args' not in entry


def test_logging_is_off_by_default(monkeypatch):
    """Test that the tool-call log is disabled when --enable-logging is not set."""
    monkeypatch.delenv('MCP_SERVER_DISABLE_LOGGING', raising=False)
    monkeypatch.delenv('PYTEST_CURRENT_TEST', raising=False)
    monkeypatch.setattr(server_mod.app, 'enable_logging', False)

    assert server_mod._logging_disabled() is True


@pytest.mark.parametrize(
    'argv, environment',
    [
        (['prog'], {}),
        (['prog', '--enable-logging'], {'MCP_SERVER_DISABLE_LOGGING': '1'}),
    ],
    ids=['without-enable-logging', 'disabled-by-environment'],
)
def test_main_creates_no_log_when_logging_is_disabled(tmp_path, monkeypatch, argv, environment):
    """Test that main() writes no server_start entry and creates no log directory."""
    directory = tmp_path / 'logs'
    monkeypatch.delenv('MCP_SERVER_DISABLE_LOGGING', raising=False)
    monkeypatch.delenv('PYTEST_CURRENT_TEST', raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, 'argv', argv + ['--log-dir', str(directory)])
    monkeypatch.setattr(server_mod.app, 'run', lambda: None)
    # main() sets these; record the current values so monkeypatch restores them afterwards.
    monkeypatch.setattr(server_mod.app, 'allow_write', server_mod.app.allow_write)
    monkeypatch.setattr(server_mod.app, 'enable_logging', server_mod.app.enable_logging)
    monkeypatch.setattr(server_mod.app, 'log_dir', server_mod.app.log_dir)

    server_mod.main()

    assert not directory.exists()

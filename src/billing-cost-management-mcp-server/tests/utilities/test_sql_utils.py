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

"""Tests for SQL utilities.

This module contains unit tests for the sql_utils.py module, including:
- Database connection and path management
- Table creation and schema definition
- Data insertion operations
- SQL query execution and result processing
- Table registration in schema metadata
- Session SQL execution with error handling
- API response conversion to database tables
"""

import json
import os
import pytest
import sqlite3
import stat
import sys
import tempfile
import uuid
from awslabs.billing_cost_management_mcp_server.utilities.aws_service_base import (
    partial_data_warning,
    with_pagination,
)
from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
    _coerce_for_column,
    convert_api_response_to_table,
    convert_response_if_needed,
    create_table,
    execute_query,
    execute_session_sql,
    get_db_connection,
    insert_data,
    register_table_in_schema_info,
    should_convert_to_sql,
)
from fastmcp import Context
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch


@pytest.fixture
def mock_context():
    """Create a mock MCP context."""
    context = MagicMock(spec=Context)
    context.info = AsyncMock()
    context.error = AsyncMock()
    return context


@pytest.fixture
def temp_db_path():
    """Create a temporary directory and database path."""
    with tempfile.TemporaryDirectory() as temp_dir:
        db_path = os.path.join(temp_dir, 'test_session.db')
        yield db_path


class TestShouldConvertToSql:
    """Tests for should_convert_to_sql function."""

    @pytest.mark.parametrize('offset,expected', [(1024, True), (0, False), (-1024, False)])
    def test_converts_only_above_threshold(self, offset, expected):
        """A response converts only when it is larger than SQL_CONVERSION_THRESHOLD."""
        from awslabs.billing_cost_management_mcp_server.utilities import (
            sql_utils as sql_utils_mod,
        )

        size = sql_utils_mod.SQL_CONVERSION_THRESHOLD + offset
        with patch.object(sql_utils_mod, 'FORCE_SQL_CONVERSION', False):
            assert should_convert_to_sql(size) is expected

    def test_should_convert_with_force_enabled(self):
        """Test should_convert_to_sql with FORCE_SQL_CONVERSION enabled."""
        # Setup - Force conversion regardless of size
        small_size = 100  # Very small response

        # Patch the module-level FORCE_SQL_CONVERSION constant directly instead of
        # reloading the module. The previous approach (del sys.modules[...] +
        # reimport) created a divergent module instance — sys.modules was
        # restored on exit but the parent package's `sql_utils` attribute was
        # left pointing at the new module, which broke `patch(...string path...)`
        # in later tests and made the suite flaky under random test ordering.
        from awslabs.billing_cost_management_mcp_server.utilities import (
            sql_utils as sql_utils_mod,
        )

        with patch.object(sql_utils_mod, 'FORCE_SQL_CONVERSION', True):
            result = sql_utils_mod.should_convert_to_sql(small_size)

        # Assert
        assert result is True


class TestGetSessionDbPath:
    """Tests for get_session_db_path function."""

    def test_private_directory_database_sidecars_and_cleanup(self, tmp_path):
        """Session files are owner-only at umask 022 and the whole directory is removed."""
        from awslabs.billing_cost_management_mcp_server.utilities import sql_utils

        with (
            patch.object(sql_utils, '_SESSION_DB_PATH', None),
            patch.object(sql_utils, '_SESSION_DIR', None),
            patch.object(sql_utils.tempfile, 'tempdir', str(tmp_path)),
        ):
            old_umask = os.umask(0o022)
            try:
                conn, _ = sql_utils.get_db_connection()
                db_path = Path(sql_utils.get_session_db_path())
                session_dir = db_path.parent
                package_dir = Path(sql_utils.__file__).resolve().parents[2]
                assert not db_path.is_relative_to(package_dir)
                assert session_dir.parent == tmp_path
                assert stat.S_IMODE(session_dir.stat().st_mode) == 0o700
                assert sql_utils.get_session_db_path() == str(db_path)

                conn.execute('BEGIN IMMEDIATE')
                for path in (db_path, Path(f'{db_path}-wal'), Path(f'{db_path}-shm')):
                    assert path.is_file()
                    assert stat.S_IMODE(path.stat().st_mode) == 0o600
                conn.rollback()
                conn.close()

                # Account for sidecars that SQLite may remove when it closes.
                Path(f'{db_path}-wal').touch()
                Path(f'{db_path}-shm').touch()
                sql_utils.cleanup_session_db()
                assert not session_dir.exists()
                assert sql_utils._SESSION_DB_PATH is None
                assert sql_utils._SESSION_DIR is None
            finally:
                os.umask(old_umask)
                sql_utils.cleanup_session_db()

    @pytest.mark.asyncio
    async def test_offload_with_read_only_package(self, tmp_path, mock_context):
        """A package without write access still offloads large responses."""
        from awslabs.billing_cost_management_mcp_server.utilities import sql_utils

        package_dir = tmp_path / 'installed' / 'awslabs'
        package_dir.mkdir(parents=True)
        package_dir.chmod(0o555)
        fake_module = (
            package_dir / 'billing_cost_management_mcp_server' / 'utilities' / 'sql_utils.py'
        )
        response = {'items': [{'id': i, 'value': 'x' * 1024} for i in range(40)]}
        with (
            patch.object(sql_utils, '__file__', str(fake_module)),
            patch.object(sql_utils, '_SESSION_DB_PATH', None),
            patch.object(sql_utils, '_SESSION_DIR', None),
            patch.object(sql_utils.tempfile, 'tempdir', str(tmp_path)),
        ):
            try:
                result = await sql_utils.convert_response_if_needed(
                    mock_context, response, 'test_operation'
                )
                assert result['data_stored'] is True
                assert result['row_count'] > 0
                db_path = Path(result['session_db'])
                assert not db_path.is_relative_to(package_dir)
                with sqlite3.connect(db_path) as conn:
                    count = conn.execute(
                        f'SELECT COUNT(*) FROM "{result["table_name"]}"'
                    ).fetchone()
                assert count == (result['row_count'],)
            finally:
                sql_utils.cleanup_session_db()
                package_dir.chmod(0o755)


class TestGetDbConnection:
    """Tests for get_db_connection function."""

    @patch('sqlite3.connect')
    def test_get_db_connection(self, mock_connect):
        """Test getting DB connection."""
        # Setup with detailed mocking
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        # Execute
        conn, cursor = get_db_connection()

        # Assert with detailed validation
        # We don't check the exact path since it's dynamic
        assert mock_connect.call_count == 1
        mock_connection.cursor.assert_called_once()

        # Verify schema_info table creation
        assert getattr(cursor.execute, 'call_count', 0) == 1
        execute_call = getattr(cursor.execute, 'call_args_list', [])[
            min(0, len(getattr(cursor.execute, 'call_args_list', [])) - 1)
        ][0][0]
        assert 'CREATE TABLE IF NOT EXISTS schema_info' in execute_call
        assert 'table_name TEXT PRIMARY KEY' in execute_call
        assert 'created_at TEXT' in execute_call
        assert 'operation TEXT' in execute_call
        assert 'query TEXT' in execute_call
        assert 'row_count INTEGER' in execute_call

        # Verify commit was called
        mock_connection.commit.assert_called_once()


class TestCreateTable:
    """Tests for create_table function."""

    def test_create_table_standard(self):
        """Test creating a standard table."""
        # Setup
        mock_cursor = MagicMock()
        table_name = 'test_table'
        schema = ['id INTEGER PRIMARY KEY', 'name TEXT', 'value REAL']

        # Execute
        create_table(mock_cursor, table_name, schema)

        # Assert with detailed validation
        mock_cursor.execute.assert_called_once()
        # Our SQL statement now goes through create_safe_sql_statement
        # which returns a properly validated SQL statement

    def test_create_table_empty_schema(self):
        """Test creating a table with empty schema (edge case)."""
        # Setup
        mock_cursor = MagicMock()
        table_name = 'empty_table'
        schema = []

        # Execute
        create_table(mock_cursor, table_name, schema)

        # Assert - should successfully execute with empty schema
        mock_cursor.execute.assert_called_once()
        # The SQL is now constructed through create_safe_sql_statement


class TestInsertData:
    """Tests for insert_data function."""

    def test_insert_data(self):
        """Test inserting standard data rows."""
        # Setup
        mock_cursor = MagicMock()
        table_name = 'test_table'
        data = [[1, 'Alice', 42.0], [2, 'Bob', 37.5], [3, 'Charlie', 91.2]]

        # Execute
        rows_inserted = insert_data(mock_cursor, table_name, data)

        # Assert with detailed validation
        assert getattr(mock_cursor.execute, 'call_count', 0) == 3
        assert rows_inserted == 3

        # Check the first call to validate parameter binding
        first_call = getattr(mock_cursor.execute, 'call_args_list', [])[
            min(0, len(getattr(mock_cursor.execute, 'call_args_list', [])) - 1)
        ]
        assert first_call[0][0] == 'INSERT INTO test_table VALUES (?, ?, ?)'
        assert first_call[0][1] == [1, 'Alice', 42.0]

    def test_insert_empty_data(self):
        """Test inserting empty data."""
        # Setup
        mock_cursor = MagicMock()
        table_name = 'test_table'
        data = []

        # Execute
        rows_inserted = insert_data(mock_cursor, table_name, data)

        # Assert with detailed validation
        assert not mock_cursor.execute.called
        assert rows_inserted == 0

    def test_insert_none_data(self):
        """Test inserting None data (edge case)."""
        # Setup
        mock_cursor = MagicMock()
        table_name = 'test_table'
        data = None

        # Execute
        rows_inserted = insert_data(mock_cursor, table_name, data)

        # Assert - should handle None data as an empty list
        mock_cursor.execute.assert_not_called()
        assert rows_inserted == 0


class TestExecuteQuery:
    """Tests for execute_query function."""

    def test_execute_select_query(self):
        """Test executing a SELECT query."""
        # Setup
        mock_cursor = MagicMock()
        mock_cursor.description = [('id',), ('name',)]
        mock_cursor.fetchall.return_value = [(1, 'Alice'), (2, 'Bob')]
        query = 'SELECT * FROM test_table'

        # Execute
        columns, rows = execute_query(mock_cursor, query)

        # Assert with detailed validation
        mock_cursor.execute.assert_called_once_with(query)
        assert columns == ['id', 'name']
        assert rows == [(1, 'Alice'), (2, 'Bob')]

    def test_execute_update_query(self):
        """Test executing an UPDATE query."""
        # Setup
        mock_cursor = MagicMock()
        mock_cursor.description = None
        mock_cursor.fetchall.return_value = []
        query = "UPDATE test_table SET name = 'Dave' WHERE id = 1"

        # Execute
        columns, rows = execute_query(mock_cursor, query)

        # Assert with detailed validation
        mock_cursor.execute.assert_called_once_with(query)
        assert columns == []
        assert rows == []

    def test_execute_query_with_parameters(self):
        """Test executing a query with parameters."""
        # Setup
        mock_cursor = MagicMock()
        mock_cursor.description = [('id',), ('name',)]
        mock_cursor.fetchall.return_value = [(1, 'Alice')]
        query = 'SELECT * FROM test_table WHERE id = ?'
        params = (1,)
        mock_cursor.execute(query, params)
        columns, rows = execute_query(mock_cursor, query)

        assert (
            getattr(mock_cursor.execute, 'call_count', 0) >= 1
        )  # Called at least once (by us manually)
        assert columns == ['id', 'name']
        assert rows == [(1, 'Alice')]


class TestRegisterTableInSchemaInfo:
    """Tests for register_table_in_schema_info function."""

    def test_register_table(self):
        """Test registering a table in schema_info."""
        # Setup
        mock_cursor = MagicMock()
        table_name = 'test_table'
        operation = 'test_operation'
        query = 'SELECT * FROM test_table'
        row_count = 10

        # Execute
        register_table_in_schema_info(mock_cursor, table_name, operation, query, row_count)

        # Assert with detailed validation
        mock_cursor.execute.assert_called_once()
        sql_statement = mock_cursor.execute.call_args[0][0]
        params = mock_cursor.execute.call_args[0][1]

        assert 'INSERT OR REPLACE INTO schema_info' in sql_statement
        assert 'VALUES (?, ?, ?, ?, ?)' in sql_statement

        assert params[0] == table_name
        assert isinstance(params[1], str)  # created_at timestamp
        assert params[2] == operation
        assert params[3] == query
        assert params[4] == row_count


@pytest.mark.asyncio
class TestExecuteSessionSql:
    """Tests for execute_session_sql function."""

    @patch('sqlite3.connect')
    async def test_execute_query_only(self, mock_connect, mock_context):
        """Test executing a query without adding data."""
        # Mock cursor results
        mock_cursor = MagicMock()
        mock_cursor.description = [('id',), ('name',)]
        mock_cursor.fetchall.return_value = [(1, 'Alice'), (2, 'Bob')]

        # Mock connection
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        query = 'SELECT * FROM test_table'

        # Execute
        result = await execute_session_sql(mock_context, query)

        # Assert with detailed validation
        mock_context.info.assert_called_once()
        assert 'Executing SQL query' in mock_context.info.call_args[0][0]

        mock_cursor.execute.assert_called_with(query)

        # Verify response structure
        assert result['status'] == 'success'
        assert len(result['results']) == 2
        assert result['results'][0] == {'id': 1, 'name': 'Alice'}
        assert result['results'][1] == {'id': 2, 'name': 'Bob'}
        assert result['row_count'] == 2
        assert result['columns'] == ['id', 'name']
        # Database path is dynamic, so we just check that it exists
        assert 'database_path' in result
        assert result['database_path'].endswith('.db')
        assert 'created_table' not in result

        # Verify connection was closed
        mock_connection.close.assert_called_once()

    @patch('sqlite3.connect')
    async def test_execute_with_data(self, mock_connect, mock_context):
        """Test executing a query after adding data."""
        # Mock cursor results
        mock_cursor = MagicMock()
        mock_cursor.description = [('id',), ('name',)]
        mock_cursor.fetchall.return_value = [(1, 'Alice'), (2, 'Bob')]

        # Mock connection
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        query = 'SELECT * FROM test_table'
        schema = ['id INTEGER', 'name TEXT']
        data = [[1, 'Alice'], [2, 'Bob']]
        table_name = 'test_table'

        # Execute
        result = await execute_session_sql(mock_context, query, schema, data, table_name)

        # Assert with detailed validation
        assert mock_context.info.call_count >= 2  # At least two log messages
        mock_cursor.execute.assert_any_call(query)

        # Verify response structure
        assert result['status'] == 'success'
        assert len(result['results']) == 2
        assert result['row_count'] == 2
        assert result['columns'] == ['id', 'name']
        # Database path is dynamic, so we just check that it exists
        assert 'database_path' in result
        assert result['database_path'].endswith('.db')
        assert result['created_table'] == 'test_table'
        assert result['rows_added'] == 2

        # Verify connection was closed
        mock_connection.close.assert_called_once()

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    @patch('uuid.uuid4')
    async def test_execute_with_auto_table_name(
        self, mock_uuid, mock_get_path, mock_connect, mock_context
    ):
        """Test executing a query with auto-generated table name."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'
        mock_uuid.return_value = uuid.UUID('12345678-1234-5678-1234-567812345678')

        # Mock cursor results
        mock_cursor = MagicMock()
        mock_cursor.description = [('id',), ('name',)]
        mock_cursor.fetchall.return_value = [(1, 'Alice'), (2, 'Bob')]

        # Mock connection
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        query = 'SELECT * FROM auto_table'
        schema = ['id INTEGER', 'name TEXT']
        data = [[1, 'Alice'], [2, 'Bob']]

        # Execute
        result = await execute_session_sql(mock_context, query, schema, data)

        # Assert with detailed validation
        assert result['created_table'] == 'user_data_12345678'

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_execute_with_error(self, mock_get_path, mock_connect, mock_context):
        """Test executing a query with an error."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'

        # Mock cursor that raises an error
        mock_cursor = MagicMock()
        mock_cursor.execute.side_effect = sqlite3.Error('SQL syntax error')

        # Mock connection
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        query = 'SELECT * FROM non_existent_table'

        result = await execute_session_sql(mock_context, query)

        # Assert error was logged
        mock_context.error.assert_called_once()
        error_msg = mock_context.error.call_args[0][0]
        assert 'Error executing SQL query' in error_msg
        assert 'SQL syntax error' in error_msg

        # Verify proper error response
        assert result['status'] == 'error'
        assert 'Error executing SQL query' in result['message']
        assert 'SQL syntax error' in result['message']

        # The error envelope carries a structured, query-content-free error_type
        # plus operation/service so failures are classifiable. This exception is
        # a manually constructed sqlite3.Error (no sqlite_errorname), so it falls
        # back to the exception-class name ('Error').
        assert result['error_type'] == 'Error'
        assert result['retry_strategy'] == 'modify_request'  # change the query
        assert result['operation'] == 'session_sql'
        assert result['service'] == 'SQL'

    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_execute_error_classified_by_exception_class(self, mock_get_path, mock_context):
        """A real SQLite failure classifies by its exception class name."""
        # Use a real in-memory connection (no sqlite3.connect mock) so a genuine
        # sqlite3.OperationalError is raised.
        mock_get_path.return_value = ':memory:'

        # Query a table that does not exist -> real sqlite3.OperationalError.
        result = await execute_session_sql(mock_context, 'SELECT * FROM missing_table')

        assert result['status'] == 'error'
        assert 'Error executing SQL query' in result['message']
        assert result['error_type'] == 'OperationalError'
        assert result['retry_strategy'] == 'modify_request'  # change the query
        assert result['operation'] == 'session_sql'
        assert result['service'] == 'SQL'

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_execute_validation_error_classified(
        self, mock_get_path, mock_connect, mock_context
    ):
        """A blocked/harmful query classifies by its exception class ('ValueError')."""
        mock_get_path.return_value = '/mock/path/session.db'
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = MagicMock()
        mock_connect.return_value = mock_connection

        # validate_sql_query raises ValueError before execute is reached.
        result = await execute_session_sql(mock_context, 'DROP TABLE users')

        assert result['status'] == 'error'
        assert 'Error executing SQL query' in result['message']
        assert result['error_type'] == 'ValueError'
        assert result['retry_strategy'] == 'modify_request'  # change the query
        assert result['operation'] == 'session_sql'
        assert result['service'] == 'SQL'

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_execute_non_query_error_leaves_retry_strategy_to_mapping(
        self, mock_get_path, mock_connect, mock_context
    ):
        """A failure unrelated to the query sets no retry_strategy, so the mapping decides."""
        mock_get_path.return_value = '/mock/path/session.db'
        mock_connect.side_effect = OSError('disk unavailable')

        result = await execute_session_sql(mock_context, 'SELECT 1')

        assert result['status'] == 'error'
        assert result['error_type'] == 'OSError'
        assert 'retry_strategy' not in result

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_execute_query_write_operation(self, mock_get_path, mock_connect, mock_context):
        """Test executing a write operation query."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'

        # Mock cursor results
        mock_cursor = MagicMock()
        mock_cursor.description = None
        mock_cursor.fetchall.return_value = []

        # Mock connection
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        # Test with only INSERT operations that should pass validation
        write_operations = [
            "INSERT INTO test_table VALUES (1, 'test')",
            "INSERT INTO test_table (id, name) VALUES (2, 'test2')",
        ]

        for query in write_operations:
            # Execute
            result = await execute_session_sql(mock_context, query)

            # Assert with detailed validation
            assert mock_connection.commit.called
            assert result['status'] == 'success'

            # Reset mock
            mock_connection.reset_mock()
            mock_cursor.reset_mock()

    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_comment_prefixed_insert_is_durable(
        self, mock_get_path, temp_db_path, mock_context
    ):
        """A comment-prefixed INSERT must persist after the connection closes.

        Regression test for the keyword-prefix commit check: ``.strip()`` does
        not remove a leading SQL comment, so ``startswith('INSERT')`` was False
        and the write was never committed. sqlite3 still opens an implicit
        transaction for the statement, so the write was silently rolled back on
        close. We read the row back on a FRESH connection to assert durability,
        not just in-memory visibility.
        """
        mock_get_path.return_value = temp_db_path

        # Seed a table on its own connection so the INSERT below is the only
        # thing under test.
        seed = sqlite3.connect(temp_db_path)
        seed.execute('CREATE TABLE t (id INTEGER)')
        seed.execute('INSERT INTO t VALUES (101)')
        seed.commit()
        seed.close()

        result = await execute_session_sql(mock_context, '/* c */ INSERT INTO t VALUES (2)')
        assert result['status'] == 'success'

        # Fresh connection: only committed data is visible here.
        check = sqlite3.connect(temp_db_path)
        rows = check.execute('SELECT id FROM t ORDER BY id').fetchall()
        check.close()
        assert rows == [(2,), (101,)], f'comment-prefixed INSERT was not committed: {rows}'

    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_replace_statement_is_durable(self, mock_get_path, temp_db_path, mock_context):
        """A REPLACE statement must persist after the connection closes.

        Regression test: ``REPLACE`` is valid SQLite DML (synonym for
        ``INSERT OR REPLACE``) but was absent from the keyword list, so the
        write was never committed and was rolled back on close.
        """
        mock_get_path.return_value = temp_db_path

        seed = sqlite3.connect(temp_db_path)
        seed.execute('CREATE TABLE t (id INTEGER PRIMARY KEY)')
        seed.execute('INSERT INTO t VALUES (101)')
        seed.commit()
        seed.close()

        result = await execute_session_sql(mock_context, 'REPLACE INTO t VALUES (3)')
        assert result['status'] == 'success'

        check = sqlite3.connect(temp_db_path)
        rows = check.execute('SELECT id FROM t ORDER BY id').fetchall()
        check.close()
        assert rows == [(3,), (101,)], f'REPLACE was not committed: {rows}'

    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_plain_write_operations_still_durable(
        self, mock_get_path, temp_db_path, mock_context
    ):
        """Baseline: plain INSERT/UPDATE still commit after the fix.

        Guards against a regression where switching to ``conn.in_transaction``
        might stop committing ordinary writes. DELETE/DROP/ALTER/TRUNCATE are
        intentionally not covered because ``validate_sql_query`` rejects them.
        """
        mock_get_path.return_value = temp_db_path

        seed = sqlite3.connect(temp_db_path)
        seed.execute('CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)')
        seed.commit()
        seed.close()

        insert_result = await execute_session_sql(
            mock_context, "INSERT INTO t VALUES (1, 'alice')"
        )
        assert insert_result['status'] == 'success'

        update_result = await execute_session_sql(
            mock_context, "UPDATE t SET name = 'bob' WHERE id = 1"
        )
        assert update_result['status'] == 'success'

        check = sqlite3.connect(temp_db_path)
        rows = check.execute('SELECT id, name FROM t').fetchall()
        check.close()
        assert rows == [(1, 'bob')], f'plain write operations were not committed: {rows}'

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_execute_with_connection_error(self, mock_get_path, mock_connect, mock_context):
        """Test executing a query with a connection error."""
        # Setup - simulate connection error
        mock_get_path.return_value = '/mock/path/session.db'
        mock_connect.side_effect = sqlite3.OperationalError('unable to open database file')

        query = 'SELECT * FROM test_table'

        # Execute
        result = await execute_session_sql(mock_context, query)

        # Assert with detailed validation
        mock_context.error.assert_called_once()
        error_msg = mock_context.error.call_args[0][0]
        assert 'Error executing SQL query' in error_msg
        assert 'unable to open database file' in error_msg

        # Verify response structure
        assert result['status'] == 'error'
        assert 'Error executing SQL query' in result['message']
        assert 'unable to open database file' in result['message']

        # No connection to close in this case
        mock_connect.assert_called_once()

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_execute_with_close_error(self, mock_get_path, mock_connect, mock_context):
        """Test executing a query where closing the connection raises an error."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'

        # Mock cursor results
        mock_cursor = MagicMock()
        mock_cursor.description = [('id',), ('name',)]
        mock_cursor.fetchall.return_value = [(1, 'Alice')]

        # Mock connection with close() raising an error
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connection.close.side_effect = sqlite3.OperationalError('database is locked')
        mock_connect.return_value = mock_connection

        query = 'SELECT * FROM test_table'

        # Execute
        result = await execute_session_sql(mock_context, query)

        # The main operation should still succeed
        assert result['status'] == 'success'
        assert len(result['results']) == 1

        # But we should have logged the close error
        assert mock_context.error.call_count == 1
        error_msg = mock_context.error.call_args[0][0]
        assert 'Error closing database connection' in error_msg
        assert 'database is locked' in error_msg


@pytest.mark.asyncio
class TestConvertApiResponseToTable:
    """Tests for convert_api_response_to_table function."""

    @patch('json.dumps')
    async def test_convert_api_response_error(self, mock_json_dumps, mock_context):
        """Test handling errors during API response conversion."""
        # Setup to cause an error at the beginning of the function
        mock_json_dumps.side_effect = ValueError('JSON serialization error')

        # Sample API response
        response = {
            'ResultsByTime': [{'TimePeriod': {'Start': '2023-01-01', 'End': '2023-01-31'}}]
        }
        operation_name = 'cost_explorer_get_cost_and_usage'

        # Execute with exception expectation - the function re-raises exceptions
        with pytest.raises(ValueError) as excinfo:
            await convert_api_response_to_table(mock_context, response, operation_name)

        # Verify the error is the one we raised
        assert 'JSON serialization error' in str(excinfo.value)

        # No need to check if the DB connection was closed since we never got that far


# Additional tests for sql_utils functions
class TestShouldConvertToSqlAdditional:
    """Test should convert to SQL additional cases."""

    def test_should_convert_large_response_above_threshold(self):
        """Test should convert large response above threshold."""
        result = should_convert_to_sql(2000000)  # 2MB
        assert result is True

    def test_should_not_convert_small_response(self):
        """Test should not convert small response."""
        result = should_convert_to_sql(100)
        assert result is False


class TestConvertApiResponseToTableAdditional:
    """Test convert API response to table additional cases."""

    @pytest.mark.asyncio
    async def test_convert_api_response_to_table_calls_execute_sql(self):
        """Test convert API response to table calls execute SQL."""
        mock_context = MagicMock(spec=Context)
        response = {'data': [{'id': 1, 'name': 'test1'}]}

        with patch(
            'awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_db_connection'
        ) as mock_conn:
            mock_conn.return_value = (MagicMock(), MagicMock())

            result = await convert_api_response_to_table(mock_context, response, 'test_operation')

            # Just verify the function runs without error
            assert result is not None

    @pytest.mark.asyncio
    async def test_records_converter_stores_one_row_per_item(self):
        """Compute Optimizer Automation list responses store one row per item.

        Columns are derived from the union of item keys, so items with differing
        optional fields (RULE-A has `tags`, RULE-B does not) share one table.
        """
        mock_context = MagicMock(spec=Context)
        conn = sqlite3.connect(':memory:')
        conn.execute(
            'CREATE TABLE IF NOT EXISTS schema_info '
            '(table_name TEXT PRIMARY KEY, created_at TEXT, operation TEXT, '
            'query TEXT, row_count INTEGER)'
        )

        response = {
            'automation_rules': [
                {'rule_id': 'r-1', 'name': 'RULE-A', 'tags': [{'key': 'env', 'value': 'dev'}]},
                {'rule_id': 'r-2', 'name': 'RULE-B'},
            ],
            'count': 2,
        }

        with patch(
            'awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_db_connection'
        ) as mock_conn:
            mock_conn.return_value = (conn, conn.cursor())

            result = await convert_api_response_to_table(
                mock_context, response, 'compute_optimizer_automation_list_automation_rules'
            )

        assert result['data_stored'] is True
        # Columns are the union of item keys, in first-seen order.
        assert result['schema'] == ['rule_id', 'name', 'tags']
        # One row per item (not per field).
        assert result['row_count'] == 2

        preview = result['preview']
        assert [row['rule_id'] for row in preview] == ['r-1', 'r-2']
        assert preview[0]['name'] == 'RULE-A'
        # Nested list stored as JSON so it stays queryable; absent on item 2.
        assert 'env' in preview[0]['tags']
        assert preview[1]['tags'] is None

    @pytest.mark.asyncio
    async def test_records_converter_handles_reserved_keyword_columns(self):
        """Columns that are SQL reserved words are quoted, so they round-trip."""
        mock_context = MagicMock(spec=Context)
        conn = sqlite3.connect(':memory:')
        conn.execute(
            'CREATE TABLE IF NOT EXISTS schema_info '
            '(table_name TEXT PRIMARY KEY, created_at TEXT, operation TEXT, '
            'query TEXT, row_count INTEGER)'
        )

        # 'order' and 'group' are SQL reserved words; without quoting the
        # CREATE/INSERT would raise a syntax error.
        response = {
            'automation_rules': [{'order': 1, 'group': 'g-1', 'name': 'RULE-A'}],
            'count': 1,
        }

        with patch(
            'awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_db_connection'
        ) as mock_conn:
            mock_conn.return_value = (conn, conn.cursor())

            result = await convert_api_response_to_table(
                mock_context, response, 'compute_optimizer_automation_list_automation_rules'
            )

        assert result['data_stored'] is True
        assert result['schema'] == ['order', 'group', 'name']
        assert result['row_count'] == 1
        assert result['preview'][0]['group'] == 'g-1'

    def test_specialized_converter_routes_automation_ops_to_records(self):
        """Compute Optimizer Automation operations map to the 'records' converter."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _get_specialized_converter,
        )

        assert (
            _get_specialized_converter('compute_optimizer_automation_list_automation_rules')
            == 'records'
        )
        assert _get_specialized_converter('some_other_operation') is None

    def test_specialized_converter_routes_budget_ops_to_records(self):
        """Budget actions and notifications operations map to the 'records' converter."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _get_specialized_converter,
        )

        assert _get_specialized_converter('budget_actions') == 'records'
        assert _get_specialized_converter('budget_notifications') == 'records'

    def test_specialized_converter_routes_es_linked_account_charges_to_records(self):
        """Enterprise Support linked-account charges map to the 'records' converter.

        Without this entry the lookup returns None and the whole charges list is
        offloaded into one cell of the generic (key, value) table, which cannot be
        filtered, sorted or aggregated with SQL.
        """
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _get_specialized_converter,
        )

        assert (
            _get_specialized_converter('enterprise_support_list_linked_account_charges')
            == 'records'
        )

    def test_specialized_converter_routes_bvs_segment_ops_to_records(self):
        """BVS list billing view segments operations map to the 'records' converter."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _get_specialized_converter,
        )

        assert _get_specialized_converter('bvs_list_billing_view_segments') == 'records'

    def test_record_columns_rejects_unsafe_identifiers(self):
        """Derived column names must be safe SQL identifiers (injection guard)."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import _record_columns

        assert _record_columns([{'rule_id': 'r-1', 'name': 'RULE-A'}]) == ['rule_id', 'name']
        assert _record_columns([]) == ['value']
        with pytest.raises(ValueError):
            _record_columns([{'name); DROP TABLE x;--': 'boom'}])


class TestConvertResponseIfNeeded:
    """Test convert response if needed."""

    @pytest.mark.asyncio
    async def test_convert_response_if_needed_with_large_response(self):
        """Test convert response if needed with large response."""
        mock_context = MagicMock(spec=Context)
        response = {'data': ['x'] * 1000}

        result = await convert_response_if_needed(mock_context, response, 'test_api')

        # Just verify the function runs without error
        assert result is not None

    @pytest.mark.asyncio
    async def test_convert_response_if_needed_with_small_response(self):
        """Below-threshold response is returned as-is, not wrapped in a size envelope."""
        mock_context = MagicMock(spec=Context)
        response = {'data': ['small']}

        result = await convert_response_if_needed(mock_context, response, 'test_api')

        assert result is response

    @pytest.mark.asyncio
    async def test_small_partial_response_leads_with_warning(self):
        """A below-threshold partial response keeps complete_dataset/warning ahead of its data."""
        mock_context = MagicMock(spec=Context)
        pagination = {
            'complete_dataset': False,
            'has_more': True,
            'next_token': 'page3',
            'items_returned': 2,
            'warning': partial_data_warning(2),
        }
        response = with_pagination({'items': [1, 2]}, pagination)

        result = await convert_response_if_needed(mock_context, response, 'test_api')

        assert list(result)[:2] == ['complete_dataset', 'warning']
        assert result['warning'] == partial_data_warning(2)
        assert result['pagination']['next_token'] == 'page3'

    @pytest.mark.asyncio
    async def test_partial_offload_sentinel_leads_with_signal(self):
        """An offloaded partial result leads with complete_dataset, warning and rows_retrieved."""
        mock_context = MagicMock(spec=Context)
        mock_context.info = AsyncMock()
        pagination = {
            'complete_dataset': False,
            'has_more': True,
            'next_token': 'page2',
            'items_returned': 2,
            'warning': 'Partial data: custom',
        }
        response = with_pagination({'actions': [{'a': 1}, {'a': 2}]}, pagination)

        with patch(
            'awslabs.billing_cost_management_mcp_server.utilities.sql_utils.should_convert_to_sql',
            return_value=True,
        ):
            result = await convert_response_if_needed(mock_context, response, 'budget_actions')

        keys = list(result)
        assert keys[:4] == ['status', 'complete_dataset', 'warning', 'rows_retrieved']
        assert result['warning'] == 'Partial data: custom'
        # The sentinel carries the same nested pagination block as an inline result.
        assert result['pagination'] == {
            'complete_dataset': False,
            'has_more': True,
            'next_token': 'page2',
            'items_returned': 2,
        }
        assert 'next_token' not in result
        assert all(q['description'].startswith('PARTIAL DATA') for q in result['sample_queries'])

    @pytest.mark.asyncio
    async def test_es_linked_account_charges_offload_is_row_per_charge(self):
        """An offloaded ES charges response stores one row per charge, with pagination kept.

        The generic (key, value) fallback would store the whole charges list in a single
        cell, so a query such as "top linked accounts by Support charge" could not run.
        """
        mock_context = MagicMock(spec=Context)
        mock_context.info = AsyncMock()
        pagination = {
            'complete_dataset': True,
            'has_more': False,
            'next_token': None,
            'items_returned': 3,
        }
        charges = [
            {'account_id': '111122223333', 'total_support_eligible_spend': '100.00'},
            {'account_id': '444455556666', 'total_support_eligible_spend': '200.00'},
            {'account_id': '777788889999', 'total_support_eligible_spend': '300.00'},
        ]
        response = with_pagination({'linked_account_charges': charges}, pagination)

        with patch(
            'awslabs.billing_cost_management_mcp_server.utilities.sql_utils.should_convert_to_sql',
            return_value=True,
        ):
            result = await convert_response_if_needed(
                mock_context, response, 'enterprise_support_list_linked_account_charges'
            )

        # One row per charge, not one row holding the whole list.
        assert result['row_count'] == len(charges)
        # Charge fields became columns, so the generic key/value pair is absent.
        assert result['schema'] == ['account_id', 'total_support_eligible_spend']
        assert 'value' not in result['schema']
        assert result['preview'][0]['account_id'] == '111122223333'
        # The lowercase pagination block survives the offload.
        assert result['pagination']['items_returned'] == len(charges)
        assert result['pagination']['complete_dataset'] is True

    @pytest.mark.asyncio
    async def test_partial_generic_offload_omits_rows_retrieved(self):
        """The generic key/value flatten stores fields, not items, so it reports no rows_retrieved."""
        mock_context = MagicMock(spec=Context)
        mock_context.info = AsyncMock()
        pagination = {
            'complete_dataset': False,
            'has_more': True,
            'next_token': 'page2',
            'items_returned': 2,
            'warning': 'Partial data: custom',
        }
        response = with_pagination({'Things': [{'a': 1}, {'a': 2}]}, pagination)

        with patch(
            'awslabs.billing_cost_management_mcp_server.utilities.sql_utils.should_convert_to_sql',
            return_value=True,
        ):
            result = await convert_response_if_needed(mock_context, response, 'unmapped_api')

        assert result['data_stored'] is True
        assert list(result)[:3] == ['status', 'complete_dataset', 'warning']
        assert 'rows_retrieved' not in result
        assert result['pagination']['next_token'] == 'page2'
        assert result['sample_queries']
        assert all(q['description'].startswith('PARTIAL DATA') for q in result['sample_queries'])


class TestDerivePaginationEnvelope:
    """Tests for _derive_pagination_envelope auto-derivation from response shape."""

    def test_from_pagination_block(self):
        """The lowercase pagination block populates the envelope, signal first."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _derive_pagination_envelope,
        )

        block = {
            'complete_dataset': False,
            'has_more': True,
            'next_token': 'page2',
            'items_returned': 3,
        }
        envelope = _derive_pagination_envelope({'items': [1, 2, 3], 'pagination': block})

        assert envelope == {
            'complete_dataset': False,
            'warning': partial_data_warning(3),
            'pagination': block,
        }
        assert list(envelope)[:2] == ['complete_dataset', 'warning']

    def test_top_level_warning_is_kept(self):
        """A specific top-level warning (e.g. a failed page) wins over the generic one."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _derive_pagination_envelope,
        )

        response = {
            'warning': 'Partial data: throttled',
            'pagination': {
                'complete_dataset': False,
                'has_more': True,
                'next_token': 't',
                'items_returned': 1,
            },
        }

        assert _derive_pagination_envelope(response)['warning'] == 'Partial data: throttled'

    def test_partial_without_token_is_still_partial(self):
        """complete_dataset, not has_more, decides partiality: a restart has no token."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _derive_pagination_envelope,
        )

        block = {
            'complete_dataset': False,
            'has_more': False,
            'next_token': None,
            'items_returned': 2,
        }
        envelope = _derive_pagination_envelope(
            {'warning': 'Partial data: restart', 'pagination': block}
        )

        assert envelope['complete_dataset'] is False
        assert envelope['warning'] == 'Partial data: restart'

    def test_complete_pagination_block(self):
        """A complete result carries no warning."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _derive_pagination_envelope,
        )

        block = {
            'complete_dataset': True,
            'has_more': False,
            'next_token': None,
            'items_returned': 4,
        }

        assert _derive_pagination_envelope({'pagination': block}) == {
            'complete_dataset': True,
            'pagination': block,
        }

    def test_raw_token_fields_are_not_pagination(self):
        """Only the pagination block counts; a raw service token field is ignored."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _derive_pagination_envelope,
        )

        assert _derive_pagination_envelope({'PriceList': ['{}'], 'NextToken': 'page2'}) == {}
        assert _derive_pagination_envelope({'Pagination': {'has_more': True}}) == {}

    def test_non_paginated_response_returns_empty(self):
        """Forecast / pricing responses without pagination markers get an empty envelope so unrelated APIs aren't polluted."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _derive_pagination_envelope,
        )

        response = {'ForecastResultsByTime': [{'MeanValue': '10.0'}]}

        envelope = _derive_pagination_envelope(response)

        assert envelope == {}

    @pytest.mark.asyncio
    async def test_caller_metadata_overrides_derived_envelope(self):
        """Explicit kwargs to convert_response_if_needed take precedence over derived values."""
        mock_context = MagicMock(spec=Context)
        mock_context.info = AsyncMock()
        response = {'ResultsByTime': [], 'NextPageToken': 'derived-token'}

        # Force offload so the envelope reaches the offload result
        with patch(
            'awslabs.billing_cost_management_mcp_server.utilities.sql_utils.should_convert_to_sql',
            return_value=True,
        ):
            result = await convert_response_if_needed(
                mock_context,
                response,
                'cost_explorer_get_cost_and_usage',
                next_page_token='caller-override',
            )

        assert result.get('next_page_token') == 'caller-override'


def test_validate_table_name_invalid():
    """Test validate_table_name with invalid name."""
    from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import validate_table_name

    with pytest.raises(ValueError, match='Invalid table name'):
        validate_table_name('invalid-table-name!')


def test_validate_table_name_valid():
    """Test validate_table_name with valid name."""
    from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import validate_table_name

    assert validate_table_name('valid_table_name') is True


class TestCreateSafeSqlStatement:
    """Test create_safe_sql_statement function."""

    def test_create_safe_sql_statement_select_with_limit(self):
        """Test creating SELECT statement with LIMIT."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            create_safe_sql_statement,
        )

        result = create_safe_sql_statement('SELECT', 'test_table', 'col1', 'col2', limit=10)
        assert result == 'SELECT col1, col2 FROM test_table LIMIT 10'

    def test_create_safe_sql_statement_select_no_limit(self):
        """Test creating SELECT statement without LIMIT."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            create_safe_sql_statement,
        )

        result = create_safe_sql_statement('SELECT', 'test_table', 'col1', 'col2')
        assert result == 'SELECT col1, col2 FROM test_table'

    def test_create_safe_sql_statement_insert(self):
        """Test creating INSERT statement."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            create_safe_sql_statement,
        )

        result = create_safe_sql_statement('INSERT', 'test_table', 'VALUES (?, ?)')
        assert result == 'INSERT INTO test_table VALUES (?, ?)'

    def test_create_safe_sql_statement_other(self):
        """Test creating other types of statements."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            create_safe_sql_statement,
        )

        result = create_safe_sql_statement('DROP', 'test_table', 'IF EXISTS')
        assert result == 'DROP test_table IF EXISTS'

    def test_create_safe_sql_statement_invalid_table_name(self):
        """Test creating statement with invalid table name."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            create_safe_sql_statement,
        )

        with pytest.raises(ValueError, match='Invalid table name'):
            create_safe_sql_statement('SELECT', 'invalid-table!', '*')


class TestValidateSqlQuery:
    """Test validate_sql_query function."""

    def test_validate_sql_query_safe(self):
        """Test validating safe SQL query."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            validate_sql_query,
        )

        safe_queries = [
            'SELECT * FROM test_table',
            'SELECT id, name FROM users WHERE age > 18',
            'select count(*) from products',
        ]

        for query in safe_queries:
            assert validate_sql_query(query) is True

    def test_validate_sql_query_dangerous_drop(self):
        """Test validating dangerous DROP query."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            validate_sql_query,
        )

        with pytest.raises(ValueError, match='Query contains potentially harmful operations'):
            validate_sql_query('DROP TABLE users')

    def test_validate_sql_query_dangerous_delete(self):
        """Test validating dangerous DELETE query."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            validate_sql_query,
        )

        with pytest.raises(ValueError, match='Query contains potentially harmful operations'):
            validate_sql_query('DELETE FROM users WHERE id = 1')

    def test_validate_sql_query_dangerous_truncate(self):
        """Test validating dangerous TRUNCATE query."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            validate_sql_query,
        )

        with pytest.raises(ValueError, match='Query contains potentially harmful operations'):
            validate_sql_query('TRUNCATE TABLE logs')

    def test_validate_sql_query_dangerous_alter(self):
        """Test validating dangerous ALTER query."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            validate_sql_query,
        )

        with pytest.raises(ValueError, match='Query contains potentially harmful operations'):
            validate_sql_query('ALTER TABLE users ADD COLUMN password TEXT')

    def test_validate_sql_query_dangerous_exec(self):
        """Test validating dangerous EXEC query."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            validate_sql_query,
        )

        with pytest.raises(ValueError, match='Query contains potentially harmful operations'):
            validate_sql_query('EXEC sp_configure')

    def test_validate_sql_query_dangerous_system(self):
        """Test validating dangerous SYSTEM query."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            validate_sql_query,
        )

        with pytest.raises(ValueError, match='Query contains potentially harmful operations'):
            validate_sql_query('SYSTEM ls')

    def test_validate_sql_query_dangerous_semicolon(self):
        """Test validating query with dangerous semicolon."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            validate_sql_query,
        )

        with pytest.raises(ValueError, match='Query contains potentially harmful operations'):
            validate_sql_query('SELECT * FROM users; DROP TABLE users')

    def test_validate_sql_query_dangerous_attach_database(self):
        """ATTACH DATABASE must be rejected.

        Without this rejection, an attacker (or a prompt-injected
        agent) can attach any SQLite file readable by the process
        and read it back via subsequent SELECTs — a filter bypass
        that the denylist previously missed.
        """
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            validate_sql_query,
        )

        with pytest.raises(ValueError, match='Query contains potentially harmful operations'):
            validate_sql_query("ATTACH DATABASE '/tmp/victim.db' AS victim_db")

    def test_validate_sql_query_dangerous_attach_lowercase(self):
        """Case-insensitive: ATTACH must be rejected regardless of case."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            validate_sql_query,
        )

        with pytest.raises(ValueError, match='Query contains potentially harmful operations'):
            validate_sql_query("attach database '/tmp/victim.db' as victim_db")

    def test_validate_sql_query_dangerous_detach(self):
        """Symmetric case: DETACH is rejected too."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            validate_sql_query,
        )

        with pytest.raises(ValueError, match='Query contains potentially harmful operations'):
            validate_sql_query('DETACH DATABASE victim_db')


class TestSessionAuthorizer:
    """Engine-level defense against ATTACH DATABASE.

    The authorizer is the second line of defense behind the regex
    denylist in ``validate_sql_query``. Even if the query text were
    to slip past the denylist (comment tricks, whitespace variants,
    dynamic SQL from a trigger), the SQLite parser calls the
    authorizer for every operation the query would perform. ATTACH
    returns SQLITE_DENY here, so the connection refuses to mount any
    external database file.
    """

    def test_authorizer_denies_attach(self, tmp_path):
        """A connection with the authorizer refuses ATTACH DATABASE."""
        import sqlite3
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _session_authorizer,
        )

        conn = sqlite3.connect(':memory:')
        conn.set_authorizer(_session_authorizer)

        victim = tmp_path / 'victim.db'
        # Populate the victim DB with something that would be visible
        # if ATTACH succeeded — the assertion is that ATTACH raises,
        # not that this data is or isn't readable.
        sqlite3.connect(str(victim)).execute(
            'CREATE TABLE secrets (v TEXT)',
        )

        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(f"ATTACH DATABASE '{victim}' AS victim")

    def test_authorizer_denies_detach(self):
        """The authorizer refuses DETACH as well (symmetric coverage)."""
        import sqlite3
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _session_authorizer,
        )

        conn = sqlite3.connect(':memory:')
        conn.set_authorizer(_session_authorizer)
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute('DETACH DATABASE anything')

    def test_authorizer_allows_normal_select(self):
        """Normal SELECT/INSERT/CREATE operations still work.

        The authorizer only denies ATTACH/DETACH; everything else
        returns SQLITE_OK, so the session tool retains full
        read/write access to its own database.
        """
        import sqlite3
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _session_authorizer,
        )

        conn = sqlite3.connect(':memory:')
        conn.set_authorizer(_session_authorizer)
        conn.execute('CREATE TABLE t (a INTEGER, b TEXT)')
        conn.execute("INSERT INTO t VALUES (1, 'hello'), (2, 'world')")
        rows = list(conn.execute('SELECT a, b FROM t ORDER BY a'))
        assert rows == [(1, 'hello'), (2, 'world')]

    def test_get_db_connection_installs_authorizer(self, tmp_path, monkeypatch):
        """The session connection factory installs the authorizer.

        Guarantees the tool-facing code path is guarded end-to-end
        rather than relying on callers to remember to attach the
        authorizer themselves.
        """
        import sqlite3
        from awslabs.billing_cost_management_mcp_server.utilities import sql_utils

        # Isolate the session DB in a tmpdir so this test doesn't
        # pollute the shared session location.
        session_db = tmp_path / 'session.db'
        monkeypatch.setattr(sql_utils, 'get_session_db_path', lambda: str(session_db))

        conn, cursor = sql_utils.get_db_connection()
        try:
            victim = tmp_path / 'victim.db'
            sqlite3.connect(str(victim)).execute('CREATE TABLE secrets (v TEXT)')
            with pytest.raises(sqlite3.DatabaseError):
                cursor.execute(f"ATTACH DATABASE '{victim}' AS victim")
        finally:
            conn.close()


def _cost_and_usage_response(groups: int) -> dict:
    """A Cost Explorer GetCostAndUsage-shaped response with ``groups`` groups per day."""
    return {
        'ResultsByTime': [
            {
                'TimePeriod': {'Start': f'2026-09-{day:02d}', 'End': f'2026-09-{day + 1:02d}'},
                'Estimated': False,
                'Groups': [
                    {
                        'Keys': [f'service-{i}'],
                        'Metrics': {'UnblendedCost': {'Amount': str(i), 'Unit': 'USD'}},
                    }
                    for i in range(groups)
                ],
            }
            for day in range(1, 8)
        ]
    }


def _yielding_context():
    """An MCP context whose logging calls really yield to the event loop, like a live one."""
    import asyncio

    async def _yield(*_args, **_kwargs):
        await asyncio.sleep(0)

    context = MagicMock(spec=Context)
    context.info = AsyncMock(side_effect=_yield)
    context.debug = AsyncMock(side_effect=_yield)
    context.warning = AsyncMock(side_effect=_yield)
    context.error = AsyncMock(side_effect=_yield)
    return context


def _use_session_db(monkeypatch, session_db, busy_timeout_ms=None):
    """Point the module that defines convert_api_response_to_table at ``session_db``.

    Patches that function's own module globals: other tests in this file re-import sql_utils
    via sys.modules, so a fresh ``import sql_utils`` here can be a different module instance.
    """
    module_globals = convert_api_response_to_table.__globals__
    monkeypatch.setitem(module_globals, 'get_session_db_path', lambda: str(session_db))
    if busy_timeout_ms is not None:
        monkeypatch.setitem(module_globals, 'BUSY_TIMEOUT_MS', busy_timeout_ms)


@pytest.mark.asyncio
async def test_convert_registers_table_in_schema_info_durably(tmp_path, monkeypatch):
    """The schema_info row for a converted table is committed, not rolled back on close."""
    session_db = tmp_path / 'session.db'
    _use_session_db(monkeypatch, session_db)

    result = await convert_api_response_to_table(
        _yielding_context(), _cost_and_usage_response(3), 'cost_explorer_get_cost_and_usage'
    )

    assert result['data_stored'] is True
    conn = sqlite3.connect(str(session_db))
    try:
        rows = conn.execute(
            'SELECT operation, row_count FROM schema_info WHERE table_name = ?',
            (result['table_name'],),
        ).fetchall()
    finally:
        conn.close()
    assert rows == [('cost_explorer_get_cost_and_usage', result['row_count'])]


@pytest.mark.asyncio
async def test_concurrent_conversions_on_one_event_loop_do_not_lock(tmp_path, monkeypatch):
    """Parallel tool calls convert concurrently on one loop without "database is locked".

    A write transaction held across an ``await`` would block every other conversion on the
    loop for the full busy timeout (sqlite waits synchronously) and then fail it.
    """
    import asyncio
    import time

    session_db = tmp_path / 'session.db'
    _use_session_db(monkeypatch, session_db, busy_timeout_ms=2000)

    started = time.monotonic()
    results = await asyncio.gather(
        *[
            convert_api_response_to_table(
                _yielding_context(),
                _cost_and_usage_response(5),
                'cost_explorer_get_cost_and_usage',
            )
            for _ in range(3)
        ],
        return_exceptions=True,
    )
    elapsed = time.monotonic() - started

    assert all(isinstance(r, dict) and r['data_stored'] is True for r in results), results
    # No conversion waited out a lock.
    assert elapsed < 2.0
    conn = sqlite3.connect(str(session_db))
    try:
        assert conn.execute('SELECT COUNT(*) FROM schema_info').fetchone()[0] == 3
    finally:
        conn.close()


class TestGetSpecializedConverter:
    """Test _get_specialized_converter function."""

    def test_get_specialized_converter_pricing(self):
        """Test getting specialized converter for pricing."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _get_specialized_converter,
        )

        result = _get_specialized_converter('aws_pricing_get_products')
        assert result == 'pricing_products'

    def test_get_specialized_converter_cost_and_usage(self):
        """Test getting specialized converter for cost and usage."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _get_specialized_converter,
        )

        result = _get_specialized_converter('cost_explorer_get_cost_and_usage')
        assert result == 'cost_and_usage'

        result = _get_specialized_converter('cost_explorer_get_cost_and_usage_with_resources')
        assert result == 'cost_and_usage'

    def test_get_specialized_converter_dimension_values(self):
        """Test getting specialized converter for dimension values."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _get_specialized_converter,
        )

        result = _get_specialized_converter('cost_explorer_get_dimension_values')
        assert result == 'dimension_values'

    def test_get_specialized_converter_forecast(self):
        """Test getting specialized converter for forecast."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _get_specialized_converter,
        )

        result = _get_specialized_converter('cost_explorer_get_cost_forecast')
        assert result == 'forecast'

        result = _get_specialized_converter('cost_explorer_get_usage_forecast')
        assert result == 'forecast'

    def test_get_specialized_converter_tags(self):
        """Test getting specialized converter for tags."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _get_specialized_converter,
        )

        result = _get_specialized_converter('cost_explorer_get_tags')
        assert result == 'tags'

    def test_get_specialized_converter_cost_categories(self):
        """Test getting specialized converter for cost categories."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _get_specialized_converter,
        )

        result = _get_specialized_converter('cost_explorer_get_cost_categories')
        assert result == 'cost_categories'

    def test_get_specialized_converter_unknown(self):
        """Test getting specialized converter for unknown operation."""
        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            _get_specialized_converter,
        )

        result = _get_specialized_converter('unknown_operation')
        assert result is None


@pytest.mark.asyncio
class TestConvertApiResponseToTableSpecificTypes:
    """Test convert_api_response_to_table with specific response types."""

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_pricing_products_response(
        self, mock_get_path, mock_connect, mock_context
    ):
        """Test converting AWS Pricing products response."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        # Mock cursor description for preview
        mock_cursor.description = [
            ('service_code',),
            ('product_family',),
            ('sku',),
            ('attributes',),
            ('pricing_terms',),
        ]
        mock_cursor.fetchall.return_value = [
            ('AmazonEC2', 'Compute Instance', 'SKU123', '{}', '{}')
        ]

        response = {
            'PriceList': [
                '{"product": {"productFamily": "Compute Instance", "sku": "SKU123", "attributes": {"instanceType": "t3.micro"}}, "terms": {"OnDemand": {}}}'
            ]
        }
        operation_name = 'aws_pricing_get_products'

        # Execute
        result = await convert_api_response_to_table(
            mock_context, response, operation_name, service_code='AmazonEC2'
        )

        # Assert
        assert result['status'] == 'success'
        assert result['data_stored'] is True
        assert result['row_count'] == 1
        assert 'table_name' in result
        assert 'sample_queries' in result

    async def test_pricing_products_malformed_entry_is_returned_inline(self, mock_context):
        """A malformed PriceList entry fails the offload, so every product is returned inline.

        Storing it as an empty row would report a product count the data does not have.
        """
        conn = sqlite3.connect(':memory:')
        # The schema table exists, so the malformed entry is the only reason the offload fails.
        conn.execute(
            'CREATE TABLE IF NOT EXISTS schema_info '
            '(table_name TEXT PRIMARY KEY, created_at TEXT, operation TEXT, '
            'query TEXT, row_count INTEGER)'
        )
        price_list = [
            '{"product": {"productFamily": "Compute Instance", "sku": "SKU123"}}',
            '{not json',
            '{"product": {"productFamily": "Storage", "sku": "SKU456"}}',
        ]
        response = {'PriceList': list(price_list)}

        with (
            patch(
                'awslabs.billing_cost_management_mcp_server.utilities.sql_utils.should_convert_to_sql',
                return_value=True,
            ),
            patch(
                'awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_db_connection',
                return_value=(conn, conn.cursor()),
            ),
        ):
            result = await convert_response_if_needed(
                mock_context, response, 'aws_pricing_get_products', service_code='AmazonEC2'
            )

        assert result is response
        assert result['PriceList'] == price_list
        assert 'data_stored' not in result
        assert 'table_name' not in result

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_cost_and_usage_response(
        self, mock_get_path, mock_connect, mock_context
    ):
        """Test converting Cost Explorer cost and usage response."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        # Mock cursor description for preview
        mock_cursor.description = [
            ('time_period_start',),
            ('time_period_end',),
            ('estimated',),
            ('group_key_1',),
            ('group_key_2',),
            ('group_key_3',),
            ('metric_name',),
            ('amount',),
            ('unit',),
        ]
        mock_cursor.fetchall.return_value = [
            (
                '2023-01-01',
                '2023-01-31',
                False,
                'Amazon EC2',
                None,
                None,
                'BlendedCost',
                100.50,
                'USD',
            )
        ]

        response = {
            'ResultsByTime': [
                {
                    'TimePeriod': {'Start': '2023-01-01', 'End': '2023-01-31'},
                    'Estimated': False,
                    'Groups': [
                        {
                            'Keys': ['Amazon EC2'],
                            'Metrics': {'BlendedCost': {'Amount': '100.50', 'Unit': 'USD'}},
                        }
                    ],
                    'Total': {'BlendedCost': {'Amount': '100.50', 'Unit': 'USD'}},
                }
            ]
        }
        operation_name = 'cost_explorer_get_cost_and_usage'

        # Execute
        result = await convert_api_response_to_table(mock_context, response, operation_name)

        # Assert
        assert result['status'] == 'success'
        assert result['data_stored'] is True
        assert result['row_count'] == 2  # One for Groups, one for Total
        assert 'table_name' in result
        assert 'sample_queries' in result

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_dimension_values_response(
        self, mock_get_path, mock_connect, mock_context
    ):
        """Test converting dimension values response."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        # Mock cursor description for preview
        mock_cursor.description = [('value',), ('attributes',)]
        mock_cursor.fetchall.return_value = [('Amazon EC2', '{}')]

        response = {
            'DimensionValues': [
                {'Value': 'Amazon EC2', 'Attributes': {}},
                {'Value': 'Amazon S3', 'Attributes': {}},
            ]
        }
        operation_name = 'cost_explorer_get_dimension_values'

        # Execute
        result = await convert_api_response_to_table(mock_context, response, operation_name)

        # Assert
        assert result['status'] == 'success'
        assert result['data_stored'] is True
        assert result['row_count'] == 2
        assert 'table_name' in result
        assert 'sample_queries' in result

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_forecast_response(self, mock_get_path, mock_connect, mock_context):
        """Test converting forecast response."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        # Mock cursor description for preview
        mock_cursor.description = [
            ('time_period_start',),
            ('time_period_end',),
            ('mean_value',),
            ('lower_bound',),
            ('upper_bound',),
        ]
        mock_cursor.fetchall.return_value = [('2023-02-01', '2023-02-28', 120.0, 100.0, 140.0)]

        response = {
            'ForecastResultsByTime': [
                {
                    'TimePeriod': {'Start': '2023-02-01', 'End': '2023-02-28'},
                    'MeanValue': '120.0',
                    'PredictionIntervalLowerBound': '100.0',
                    'PredictionIntervalUpperBound': '140.0',
                }
            ]
        }
        operation_name = 'cost_explorer_get_cost_forecast'

        # Execute
        result = await convert_api_response_to_table(mock_context, response, operation_name)

        # Assert
        assert result['status'] == 'success'
        assert result['data_stored'] is True
        assert result['row_count'] == 1
        assert 'table_name' in result
        assert 'sample_queries' in result

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_tags_response(self, mock_get_path, mock_connect, mock_context):
        """Test converting tags response."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        # Mock cursor description for preview
        mock_cursor.description = [('tag_value',)]
        mock_cursor.fetchall.return_value = [('Environment',)]

        response = {'Tags': ['Environment', 'Project', 'Owner']}
        operation_name = 'cost_explorer_get_tags'

        # Execute
        result = await convert_api_response_to_table(mock_context, response, operation_name)

        # Assert
        assert result['status'] == 'success'
        assert result['data_stored'] is True
        assert result['row_count'] == 3
        assert 'table_name' in result
        assert 'sample_queries' in result

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_cost_categories_response(
        self, mock_get_path, mock_connect, mock_context
    ):
        """Test converting cost categories response."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        # Mock cursor description for preview
        mock_cursor.description = [('category_type',), ('category_value',)]
        mock_cursor.fetchall.return_value = [('name', 'Production')]

        response = {
            'CostCategoryNames': ['Production', 'Development'],
            'CostCategoryValues': ['team-a', 'team-b'],
        }
        operation_name = 'cost_explorer_get_cost_categories'

        # Execute
        result = await convert_api_response_to_table(mock_context, response, operation_name)

        # Assert
        assert result['status'] == 'success'
        assert result['data_stored'] is True
        assert result['row_count'] == 4  # 2 names + 2 values
        assert 'table_name' in result
        assert 'sample_queries' in result

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_coh_recommendations_order_by_aware_sample(
        self, mock_get_path, mock_connect, mock_context
    ):
        """A requested order_by adds a matching sample query and is not leaked into the payload."""
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection
        mock_cursor.description = [('recommendation_id',), ('account_id',)]
        mock_cursor.fetchall.return_value = [('r-1', '111')]

        response = {'recommendations': [{'recommendation_id': 'r-1', 'account_id': '111'}]}

        result = await convert_api_response_to_table(
            mock_context,
            response,
            'cost_optimization_hub_list_recommendations',
            order_by={'dimension': 'AccountId', 'order': 'Asc'},
        )

        assert result['status'] == 'success'
        # The raw order_by dict is popped, not spread into the response metadata.
        assert 'order_by' not in result
        names = [q['name'] for q in result['sample_queries']]
        sqls = [q['sql'] for q in result['sample_queries']]
        # A requested order_by yields a single coh sample mirroring it; the
        # default savings view is not added on top (the generic "Basic query"
        # is always present and is not counted here).
        coh_samples = [
            n
            for n in names
            if n.startswith('First 20 by requested order') or n == 'Top 20 savings opportunities'
        ]
        assert coh_samples == ['First 20 by requested order (AccountId ASC)']
        assert any('ORDER BY account_id ASC' in s for s in sqls)

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_coh_recommendations_unmapped_dimension_no_extra_sample(
        self, mock_get_path, mock_connect, mock_context
    ):
        """A dimension with no stored column falls back to the default sample only."""
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection
        mock_cursor.description = [('recommendation_id',), ('account_id',)]
        mock_cursor.fetchall.return_value = [('r-1', '111')]

        response = {'recommendations': [{'recommendation_id': 'r-1', 'account_id': '111'}]}

        result = await convert_api_response_to_table(
            mock_context,
            response,
            'cost_optimization_hub_list_recommendations',
            order_by={'dimension': 'NotARealDimension'},
        )

        names = [q['name'] for q in result['sample_queries']]
        assert not any('requested order' in n.lower() for n in names)
        assert any('Top 20 savings opportunities' == n for n in names)

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_coh_recommendations_non_str_dimension_default_sample(
        self, mock_get_path, mock_connect, mock_context
    ):
        """An order_by dict without a string dimension falls back to the default sample."""
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection
        mock_cursor.description = [('recommendation_id',), ('account_id',)]
        mock_cursor.fetchall.return_value = [('r-1', '111')]

        response = {'recommendations': [{'recommendation_id': 'r-1', 'account_id': '111'}]}

        result = await convert_api_response_to_table(
            mock_context,
            response,
            'cost_optimization_hub_list_recommendations',
            order_by={'order': 'Desc'},  # dict, but no string 'dimension'
        )

        names = [q['name'] for q in result['sample_queries']]
        assert not any('requested order' in n.lower() for n in names)
        assert any('Top 20 savings opportunities' == n for n in names)

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_coh_recommendations_boolean_dimension_sample(
        self, mock_get_path, mock_connect, mock_context
    ):
        """RestartNeeded/RollbackPossible now map to stored boolean columns."""
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection
        mock_cursor.description = [('recommendation_id',), ('restart_needed',)]
        mock_cursor.fetchall.return_value = [('r-1', 0)]

        response = {'recommendations': [{'recommendation_id': 'r-1', 'restart_needed': False}]}

        result = await convert_api_response_to_table(
            mock_context,
            response,
            'cost_optimization_hub_list_recommendations',
            order_by={'dimension': 'RestartNeeded', 'order': 'Desc'},
        )

        sqls = [q['sql'] for q in result['sample_queries']]
        assert any('ORDER BY restart_needed DESC' in s for s in sqls)

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_coh_recommendations_omitted_order_defaults_asc(
        self, mock_get_path, mock_connect, mock_context
    ):
        """Omitting ``order`` defaults the sample to ASC, matching the API default."""
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection
        mock_cursor.description = [('recommendation_id',), ('account_id',)]
        mock_cursor.fetchall.return_value = [('r-1', '111')]

        response = {'recommendations': [{'recommendation_id': 'r-1', 'account_id': '111'}]}

        result = await convert_api_response_to_table(
            mock_context,
            response,
            'cost_optimization_hub_list_recommendations',
            order_by={'dimension': 'EstimatedMonthlySavings'},
        )

        sqls = [q['sql'] for q in result['sample_queries']]
        assert any('ORDER BY estimated_monthly_savings ASC' in s for s in sqls)

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_coh_efficiency_order_by_aware_ranked_sample(
        self, mock_get_path, mock_connect, mock_context
    ):
        """A requested order_by drives the group-ranking column/direction and is not leaked."""
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection
        mock_cursor.description = [('group_value',), ('score',)]
        mock_cursor.fetchall.return_value = [('us-east-1', 80.0)]

        response = {
            'groups': [
                {
                    'group': 'us-east-1',
                    'message': None,
                    'metrics_by_time': [
                        {'timestamp': '2026-08', 'score': 80.0, 'savings': 5.0, 'spend': 100.0}
                    ],
                }
            ]
        }

        result = await convert_api_response_to_table(
            mock_context,
            response,
            'cost_optimization_hub_list_efficiency_metrics',
            order_by={'dimension': 'Savings', 'order': 'Asc'},
        )

        assert 'order_by' not in result
        names = [q['name'] for q in result['sample_queries']]
        sqls = [q['sql'] for q in result['sample_queries']]
        assert 'Latest efficiency metrics by group (ranked by savings)' in names
        assert any('ORDER BY savings ASC' in s for s in sqls)

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_coh_efficiency_non_str_dimension_default_rank(
        self, mock_get_path, mock_connect, mock_context
    ):
        """An order_by dict without a string dimension uses the default score ranking."""
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection
        mock_cursor.description = [('group_value',), ('score',)]
        mock_cursor.fetchall.return_value = [('us-east-1', 80.0)]

        response = {
            'groups': [
                {
                    'group': 'us-east-1',
                    'message': None,
                    'metrics_by_time': [
                        {'timestamp': '2026-08', 'score': 80.0, 'savings': 5.0, 'spend': 100.0}
                    ],
                }
            ]
        }

        result = await convert_api_response_to_table(
            mock_context,
            response,
            'cost_optimization_hub_list_efficiency_metrics',
            order_by={'order': 'Desc'},  # dict, but no string 'dimension'
        )

        names = [q['name'] for q in result['sample_queries']]
        sqls = [q['sql'] for q in result['sample_queries']]
        assert 'Latest efficiency metrics by group (ranked by score)' in names
        assert any('ORDER BY score DESC' in s for s in sqls)

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_coh_efficiency_omitted_order_defaults_desc(
        self, mock_get_path, mock_connect, mock_context
    ):
        """Efficiency omits-order default is DESC (opposite of recommendations)."""
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection
        mock_cursor.description = [('group_value',), ('score',)]
        mock_cursor.fetchall.return_value = [('us-east-1', 80.0)]

        response = {
            'groups': [
                {
                    'group': 'us-east-1',
                    'message': None,
                    'metrics_by_time': [
                        {'timestamp': '2026-08', 'score': 80.0, 'savings': 5.0, 'spend': 100.0}
                    ],
                }
            ]
        }

        # No order_by -> API default (Score DESC); dimension with omitted order -> DESC.
        for order_by in (None, {'dimension': 'Score'}):
            result = await convert_api_response_to_table(
                mock_context,
                response,
                'cost_optimization_hub_list_efficiency_metrics',
                order_by=order_by,
            )
            names = [q['name'] for q in result['sample_queries']]
            sqls = [q['sql'] for q in result['sample_queries']]
            assert 'Latest efficiency metrics by group (ranked by score)' in names
            assert any('ORDER BY score DESC' in s for s in sqls)

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_generic_response(self, mock_get_path, mock_connect, mock_context):
        """Test converting generic unknown response type."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        # Mock cursor description for preview
        mock_cursor.description = [('key',), ('value',)]
        mock_cursor.fetchall.return_value = [('data_key1', 'value1')]

        response = {
            'data': {
                'key1': 'value1',
                'nested': {'key2': 'value2'},
                'list_data': ['item1', 'item2'],
            }
        }
        operation_name = 'unknown_operation'

        # Execute
        result = await convert_api_response_to_table(mock_context, response, operation_name)

        # Assert
        assert result['status'] == 'success'
        assert result['data_stored'] is True
        assert result['row_count'] > 0
        assert 'table_name' in result
        assert 'sample_queries' in result

    @patch('sqlite3.connect')
    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.get_session_db_path')
    async def test_convert_response_connection_close_error(
        self, mock_get_path, mock_connect, mock_context
    ):
        """Test convert response handles connection close error gracefully."""
        # Setup
        mock_get_path.return_value = '/mock/path/session.db'
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connection.close.side_effect = sqlite3.Error('Connection close error')
        mock_connect.return_value = mock_connection

        # Mock cursor description for preview
        mock_cursor.description = [('tag_value',)]
        mock_cursor.fetchall.return_value = [('Environment',)]

        response = {'Tags': ['Environment']}
        operation_name = 'cost_explorer_get_tags'

        # Execute - should not raise exception despite close error
        result = await convert_api_response_to_table(mock_context, response, operation_name)

        # Assert - operation should still succeed
        assert result['status'] == 'success'


@pytest.mark.asyncio
class TestConvertResponseIfNeededErrorHandling:
    """Test convert_response_if_needed error handling."""

    @patch('awslabs.billing_cost_management_mcp_server.utilities.sql_utils.json.dumps')
    async def test_convert_response_if_needed_json_error(self, mock_json_dumps, mock_context):
        """Test convert_response_if_needed falls back to the original response on JSON error."""
        # Make json.dumps fail so size computation throws
        mock_json_dumps.side_effect = TypeError('JSON encoding error')
        response = {'data': 'test'}

        result = await convert_response_if_needed(mock_context, response, 'test_api')

        # Offload is an optimization — failure falls back to the original response,
        # not an error envelope the caller would have to unwrap.
        assert result is response

    async def test_convert_response_if_needed_conversion_error(self, mock_context):
        """An oversized response that can't be stored is returned inline, not as an error."""
        # Large enough to trigger the offload branch
        response = {'data': 'x' * 30000}

        with patch.object(
            sys.modules['awslabs.billing_cost_management_mcp_server.utilities.sql_utils'],
            'convert_api_response_to_table',
        ) as mock_convert:
            mock_convert.side_effect = ValueError('Conversion error')

            result = await convert_response_if_needed(mock_context, response, 'test_api')

            assert result is response


class TestInsertDataEdgeCases:
    """Test insert_data edge cases."""

    def test_insert_data_empty_first_row(self):
        """Test inserting data with empty first row."""
        mock_cursor = MagicMock()
        table_name = 'test_table'
        data = [[]]  # Empty first row

        # Execute
        rows_inserted = insert_data(mock_cursor, table_name, data)

        # Assert
        assert rows_inserted == 0
        mock_cursor.execute.assert_not_called()

    def test_insert_data_with_none_values(self):
        """Test inserting data with None values."""
        mock_cursor = MagicMock()
        table_name = 'test_table'
        data = [[1, None, 'test'], [2, 'value', None]]

        # Execute
        rows_inserted = insert_data(mock_cursor, table_name, data)

        # Assert
        assert rows_inserted == 2
        assert mock_cursor.execute.call_count == 2

        # Check calls include None values
        calls = mock_cursor.execute.call_args_list
        assert calls[0][0][1] == [1, None, 'test']
        assert calls[1][0][1] == [2, 'value', None]


@pytest.mark.asyncio
class TestExecuteSessionSqlDangerous:
    """Test execute_session_sql with dangerous queries."""

    @patch('sqlite3.connect')
    async def test_execute_session_sql_dangerous_query(self, mock_connect, mock_context):
        """Test execute_session_sql rejects dangerous queries."""
        # Setup
        mock_cursor = MagicMock()
        mock_connection = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_connect.return_value = mock_connection

        dangerous_query = 'DROP TABLE users'

        # Execute
        result = await execute_session_sql(mock_context, dangerous_query)

        # Assert
        assert result['status'] == 'error'
        assert 'Error executing SQL query' in result['message']
        assert 'Query contains potentially harmful operations' in result['message']


def test_cleanup_session_db_no_directory():
    """Cleanup is a no-op before session storage is created."""
    from awslabs.billing_cost_management_mcp_server.utilities import sql_utils

    with (
        patch.object(sql_utils, '_SESSION_DB_PATH', None),
        patch.object(sql_utils, '_SESSION_DIR', None),
        patch.object(sql_utils.shutil, 'rmtree') as mock_rmtree,
    ):
        sql_utils.cleanup_session_db()
        mock_rmtree.assert_not_called()


def test_cleanup_session_db_retry_after_failure(tmp_path):
    """A failed cleanup retains the directory path for a later retry."""
    from awslabs.billing_cost_management_mcp_server.utilities import sql_utils

    session_dir = tmp_path / 'session'
    session_dir.mkdir()
    db_path = session_dir / 'session.db'
    db_path.touch()
    with (
        patch.object(sql_utils, '_SESSION_DB_PATH', str(db_path)),
        patch.object(sql_utils, '_SESSION_DIR', str(session_dir)),
        patch.object(sql_utils.shutil, 'rmtree', side_effect=OSError('busy')),
    ):
        sql_utils.cleanup_session_db()
        assert sql_utils._SESSION_DIR == str(session_dir)
        assert session_dir.exists()
    with (
        patch.object(sql_utils, '_SESSION_DB_PATH', str(db_path)),
        patch.object(sql_utils, '_SESSION_DIR', str(session_dir)),
    ):
        sql_utils.cleanup_session_db()
        assert not session_dir.exists()


class TestEnvironmentVariables:
    """Test environment variable handling."""

    @patch('os.getenv')
    def test_sql_conversion_threshold_custom(self, mock_getenv):
        """Test custom SQL conversion threshold."""

        # Setup - Mock environment variable
        def mock_env_side_effect(key, default=None):
            if key == 'MCP_SQL_THRESHOLD':
                return '10240'  # 10KB
            elif key == 'MCP_FORCE_SQL':
                return 'false'
            return default

        mock_getenv.side_effect = mock_env_side_effect

        # Force reload of the module to pick up new environment variables
        import sys

        if 'awslabs.billing_cost_management_mcp_server.utilities.sql_utils' in sys.modules:
            del sys.modules['awslabs.billing_cost_management_mcp_server.utilities.sql_utils']

        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            should_convert_to_sql,
        )

        # Test with size above custom threshold
        assert should_convert_to_sql(15000) is True  # 15KB > 10KB
        assert should_convert_to_sql(5000) is False  # 5KB < 10KB

    @patch('os.getenv')
    def test_busy_timeout_custom(self, mock_getenv):
        """Test custom SQLite busy timeout via environment variable."""
        import sys

        def mock_env_side_effect(key, default=None):
            if key == 'BCM_MCP_SQLITE_TIMEOUT_MS':
                return '60000'
            return default

        mock_getenv.side_effect = mock_env_side_effect

        if 'awslabs.billing_cost_management_mcp_server.utilities.sql_utils' in sys.modules:
            del sys.modules['awslabs.billing_cost_management_mcp_server.utilities.sql_utils']

        from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
            BUSY_TIMEOUT_MS,
        )

        assert BUSY_TIMEOUT_MS == 60000


@pytest.mark.asyncio
async def test_get_context_logger_import():
    """Test that get_context_logger is properly imported and used."""
    # This test ensures the import statement on line 198 is covered
    from awslabs.billing_cost_management_mcp_server.utilities.sql_utils import (
        convert_response_if_needed,
    )

    mock_context = MagicMock(spec=Context)
    response = {'small': 'data'}

    # Execute - this will trigger the get_context_logger import
    result = await convert_response_if_needed(mock_context, response, 'test_api')

    # Just verify it doesn't crash
    assert result is not None


def test_coerce_for_column_real_branch():
    """REAL columns float-coerce; unfloatable values fall back to None, non-REAL passes through."""
    assert _coerce_for_column('3.5', 'REAL') == 3.5
    assert _coerce_for_column(None, 'REAL') is None
    # Unfloatable value -> None (ValueError caught).
    assert _coerce_for_column('not-a-number', 'REAL') is None
    # Non-floatable type -> None (TypeError caught).
    assert _coerce_for_column(object(), 'REAL') is None
    # Non-REAL column passes the value through unchanged.
    assert _coerce_for_column('kept', 'TEXT') == 'kept'


@pytest.mark.asyncio
async def test_pricing_products_sample_queries_run_and_read_the_on_demand_price(
    mock_context, tmp_path
):
    """Every pricing sample query runs on the stored rows, and one reads the On-Demand USD price.

    pricing_terms is JSON text keyed by offer and rate codes that differ per product, so a price
    is reachable only by walking the keys (json_each), not by a fixed json_extract path.
    """
    db_path = str(tmp_path / 'session.db')
    conn = sqlite3.connect(db_path)
    conn.execute(
        'CREATE TABLE IF NOT EXISTS schema_info '
        '(table_name TEXT PRIMARY KEY, created_at TEXT, operation TEXT, '
        'query TEXT, row_count INTEGER)'
    )
    product = {
        'product': {
            'productFamily': 'Compute Instance',
            'sku': 'SKU123',
            'attributes': {'instanceType': 'm5.large', 'operatingSystem': 'Linux'},
        },
        'terms': {
            'OnDemand': {
                'SKU123.JRTCKXETXF': {
                    'priceDimensions': {
                        'SKU123.JRTCKXETXF.6YS6EN2CT7': {
                            'unit': 'Hrs',
                            'description': '$0.096 per On Demand Linux m5.large Instance Hour',
                            'pricePerUnit': {'USD': '0.0960000000'},
                        }
                    }
                }
            },
            'Reserved': {
                'SKU123.4NA7Y494T4': {
                    'priceDimensions': {
                        'SKU123.4NA7Y494T4.6YS6EN2CT7': {
                            'unit': 'Hrs',
                            'pricePerUnit': {'USD': '0.0600000000'},
                        }
                    }
                }
            },
        },
    }
    tiered = {
        'product': {'productFamily': 'Storage', 'sku': 'SKU456', 'attributes': {}},
        'terms': {
            'OnDemand': {
                'SKU456.JRTCKXETXF': {
                    'priceDimensions': {
                        'SKU456.JRTCKXETXF.PGHJ3S3EYE': {
                            'unit': 'GB-Mo',
                            'beginRange': '0',
                            'endRange': '51200',
                            'description': 'first 50 TB',
                            'pricePerUnit': {'USD': '0.0230000000'},
                        },
                        'SKU456.JRTCKXETXF.D42MF2PVJS': {
                            'unit': 'GB-Mo',
                            'beginRange': '51200',
                            'endRange': 'Inf',
                            'description': 'over 50 TB',
                            'pricePerUnit': {'USD': '0.0220000000'},
                        },
                    }
                }
            }
        },
    }
    reserved_only = {
        'product': {'productFamily': 'Compute Instance', 'sku': 'SKU789', 'attributes': {}},
        'terms': {'Reserved': product['terms']['Reserved']},
    }
    response = {'PriceList': [json.dumps(product), json.dumps(tiered), json.dumps(reserved_only)]}
    # Other tests in this file re-import sql_utils; patch and call the module now loaded.
    sql_utils = sys.modules['awslabs.billing_cost_management_mcp_server.utilities.sql_utils']

    with (
        patch.object(sql_utils, 'should_convert_to_sql', return_value=True),
        patch.object(sql_utils, 'get_db_connection', return_value=(conn, conn.cursor())),
    ):
        result = await sql_utils.convert_response_if_needed(
            mock_context, response, 'aws_pricing_get_products', service_code='AmazonEC2'
        )

    assert result['data_stored'] is True
    # The conversion closes its connection; query the stored rows as session-sql would.
    conn = sqlite3.connect(db_path)
    priced = []
    for sample in result['sample_queries']:
        cursor = conn.execute(sample['sql'])
        columns = [d[0] for d in cursor.description]
        rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
        if 'usd' in columns:
            priced.append(rows)
    # One row per On-Demand dimension: tiers keep their ranges, the price is a number, and a
    # product with only Reserved terms has no On-Demand row.
    # Rows come out by sku, then tier.
    assert len(priced) == 1
    assert priced[0] == [
        {
            'sku': 'SKU123',
            'product_family': 'Compute Instance',
            'unit': 'Hrs',
            'begin_range': None,
            'end_range': None,
            'usd': 0.096,
            'description': '$0.096 per On Demand Linux m5.large Instance Hour',
        },
        {
            'sku': 'SKU456',
            'product_family': 'Storage',
            'unit': 'GB-Mo',
            'begin_range': '0',
            'end_range': '51200',
            'usd': 0.023,
            'description': 'first 50 TB',
        },
        {
            'sku': 'SKU456',
            'product_family': 'Storage',
            'unit': 'GB-Mo',
            'begin_range': '51200',
            'end_range': 'Inf',
            'usd': 0.022,
            'description': 'over 50 TB',
        },
    ]


@pytest.mark.asyncio
async def test_records_tables_get_only_their_own_sample_queries(mock_context, tmp_path):
    """The pricing price query is offered only for pricing tables; a records table's samples all run."""
    db_path = str(tmp_path / 'session.db')
    conn = sqlite3.connect(db_path)
    conn.execute(
        'CREATE TABLE IF NOT EXISTS schema_info '
        '(table_name TEXT PRIMARY KEY, created_at TEXT, operation TEXT, '
        'query TEXT, row_count INTEGER)'
    )
    response = {'Actions': [{'ActionId': 'a1', 'Status': 'STANDBY'}], 'count': 1}
    sql_utils = sys.modules['awslabs.billing_cost_management_mcp_server.utilities.sql_utils']

    with (
        patch.object(sql_utils, 'should_convert_to_sql', return_value=True),
        patch.object(sql_utils, 'get_db_connection', return_value=(conn, conn.cursor())),
    ):
        result = await sql_utils.convert_response_if_needed(
            mock_context, response, 'budget_actions'
        )

    assert result['data_stored'] is True
    names = [sample['name'] for sample in result['sample_queries']]
    assert 'On-Demand USD prices' not in names
    conn = sqlite3.connect(db_path)
    for sample in result['sample_queries']:
        assert 'pricing_terms' not in sample['sql']
        conn.execute(sample['sql']).fetchall()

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

"""Tests for the database module."""

import pytest
from awslabs.s3_tables_mcp_server.database import (
    _get_query_operations,  # Added for direct testing
    append_rows_to_table_resource,
    query_database_resource,
)
from unittest.mock import MagicMock, patch


class TestQueryDatabaseResource:
    """Test the query_database_resource function (PyIceberg)."""

    @pytest.mark.asyncio
    async def test_query_database_resource_success(self):
        """Test successful read-only query execution."""
        warehouse = 's3://my-warehouse/'
        region = 'us-west-2'
        namespace = 'test-namespace'
        query = 'SELECT * FROM test_table'
        expected_result = {'columns': ['id', 'name'], 'rows': [[1, 'test']]}

        with (
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergConfig') as mock_config,
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergEngine') as mock_engine,
        ):
            engine_instance = MagicMock()
            engine_instance.execute_query.return_value = expected_result
            mock_engine.return_value = engine_instance

            result = await query_database_resource(
                warehouse=warehouse,
                region=region,
                namespace=namespace,
                query=query,
            )
            assert result == expected_result
            mock_config.assert_called_once_with(
                warehouse=warehouse,
                region=region,
                namespace=namespace,
                catalog_name='s3tablescatalog',
            )
            mock_engine.assert_called_once()
            engine_instance.execute_query.assert_called_once_with(query)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'query',
        [
            'SELECT truncate(ts) FROM t',
            'SELECT a, truncate(ts) FROM t',
            "SELECT replace(a, 'x', 'y') FROM t",
            'SELECT * FROM t WHERE truncate(ts) > 1',
        ],
    )
    async def test_allowlisted_functions_named_like_write_keywords_reach_the_engine(self, query):
        """Calls to truncate()/replace() pass the write-keyword check and the validator."""
        with (
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergConfig'),
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergEngine') as mock_engine,
        ):
            engine_instance = MagicMock()
            engine_instance.execute_query.return_value = {'columns': [], 'rows': []}
            mock_engine.return_value = engine_instance

            await query_database_resource(
                warehouse='s3://my-warehouse/',
                region='us-west-2',
                namespace='test-namespace',
                query=query,
            )
            engine_instance.execute_query.assert_called_once_with(query)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'installed',
        [
            {'sqlparse': '0.6.1', 'daft': '0.7.1'},
            {'sqlparse': '0.6.0', 'daft': '0.8.0'},
            {'sqlparse': '0.6.0'},
        ],
    )
    async def test_refuses_queries_with_unaudited_parser_versions(self, installed):
        """query_database fails closed if sqlparse or Daft differ from the audited versions."""
        from importlib.metadata import PackageNotFoundError

        def fake_version(package):
            if package not in installed:
                raise PackageNotFoundError(package)
            return installed[package]

        with (
            patch('awslabs.s3_tables_mcp_server.database.version', side_effect=fake_version),
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergEngine') as mock_engine,
            pytest.raises(ValueError, match='query_database is disabled'),
        ):
            await query_database_resource(
                warehouse='s3://my-warehouse/',
                region='us-west-2',
                namespace='test-namespace',
                query='SELECT a FROM t',
            )
        mock_engine.assert_not_called()

    @pytest.mark.asyncio
    async def test_write_keyword_used_as_a_name_is_rejected_by_the_legacy_check(self):
        """The legacy write-keyword check still rejects a bare name such as SET."""
        with (
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergEngine') as mock_engine,
            pytest.raises(ValueError, match='Write operations are not allowed'),
        ):
            await query_database_resource(
                warehouse='s3://my-warehouse/',
                region='us-west-2',
                namespace='test-namespace',
                query='SELECT set FROM t',
            )
        mock_engine.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'write_query',
        [
            'INSERT INTO test_table VALUES (1)',
            'UPDATE test_table SET name = "x"',
            'DELETE FROM test_table WHERE id = 1',
            'DROP TABLE test_table',
        ],
    )
    async def test_query_database_resource_rejects_write(self, write_query):
        """Test that write queries are rejected by query_database_resource."""
        warehouse = 's3://my-warehouse/'
        region = 'us-west-2'
        namespace = 'test-namespace'
        with pytest.raises(ValueError, match='Write operations are not allowed'):
            await query_database_resource(
                warehouse=warehouse,
                region=region,
                namespace=namespace,
                query=write_query,
            )


class TestAppendRowsToTableResource:
    """Test the append_rows_to_table_resource function (PyIceberg)."""

    @pytest.mark.asyncio
    async def test_append_rows_success(self):
        """Test successful appending of rows to a table using append_rows_to_table_resource."""
        warehouse = 's3://my-warehouse/'
        region = 'us-west-2'
        namespace = 'test-namespace'
        table_name = 'test_table'
        rows = [
            {'id': 1, 'name': 'Alice'},
            {'id': 2, 'name': 'Bob'},
        ]
        with (
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergConfig') as mock_config,
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergEngine') as mock_engine,
        ):
            engine_instance = MagicMock()
            mock_engine.return_value = engine_instance

            result = await append_rows_to_table_resource(
                warehouse=warehouse,
                region=region,
                namespace=namespace,
                table_name=table_name,
                rows=rows,
            )
            assert result['status'] == 'success'
            assert result['rows_appended'] == len(rows)
            mock_config.assert_called_once_with(
                warehouse=warehouse,
                region=region,
                namespace=namespace,
                catalog_name='s3tablescatalog',
            )
            mock_engine.assert_called_once()
            engine_instance.append_rows.assert_called_once_with(table_name, rows)


class TestGetQueryOperations:
    """Test the _get_query_operations function."""

    def test_simple_select(self):
        """Should extract 'SELECT' from a simple SELECT query."""
        query = 'SELECT * FROM table1'
        ops = _get_query_operations(query)
        assert 'SELECT' in ops

    def test_simple_insert(self):
        """Should extract 'INSERT' from a simple INSERT query."""
        query = 'INSERT INTO table1 VALUES (1)'
        ops = _get_query_operations(query)
        assert 'INSERT' in ops

    def test_mixed_case(self):
        """Should extract both 'SELECT' and 'INSERT' from mixed-case queries."""
        query = 'select * from table1; Insert into table2 values (2)'
        ops = _get_query_operations(query)
        # Should be case-insensitive and extract both
        assert 'SELECT' in ops
        assert 'INSERT' in ops

    def test_multiple_statements(self):
        """Should extract all main operations from multiple statements in one query."""
        query = 'SELECT * FROM t1; UPDATE t2 SET x=1; DELETE FROM t3'
        ops = _get_query_operations(query)
        assert 'SELECT' in ops
        assert 'UPDATE' in ops
        assert 'DELETE' in ops

    def test_empty_query(self):
        """Should return an empty set for an empty query string."""
        query = ''
        ops = _get_query_operations(query)
        assert ops == set()

    def test_whitespace_only(self):
        """Should return an empty set for a query with only whitespace."""
        query = '   \n   \t  '
        ops = _get_query_operations(query)
        assert ops == set()

    def test_comment_only(self):
        """Should return an empty set for a query with only comments."""
        query = '-- this is a comment\n'
        ops = _get_query_operations(query)
        assert ops == set()

    def test_complex_query(self):
        """Should extract 'SELECT' and 'INSERT' from a query with comments and multiple statements."""
        query = '/* comment */\nSELECT a FROM t1 WHERE b = 2;\n-- another comment\nINSERT INTO t2 VALUES (3)'
        ops = _get_query_operations(query)
        assert 'SELECT' in ops
        assert 'INSERT' in ops

    def test_punctuation_and_numbers(self):
        """Should ignore punctuation and numbers, not add them as operations."""
        query = '12345 ; , . ( )'
        ops = _get_query_operations(query)
        assert ops == set()

    def test_mixed_tokens(self):
        """Should only add alphabetic tokens as operations, ignore others."""
        query = 'SELECT * FROM t1; 123; -- comment\nINSERT INTO t2; $%^&*()'
        ops = _get_query_operations(query)
        assert 'SELECT' in ops
        assert 'INSERT' in ops
        assert 'FROM' in ops  # FROM is also an alpha token
        # Numbers and symbols should not be present
        assert not any(token in ops for token in ['123', '$', '%', '^', '&', '*', '()'])


class TestQueryDatabaseResourceEdgeCases:
    """Test edge cases and error handling for query_database_resource."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize('query', ['', '   \n  \t  ', '-- comment only\n'])
    async def test_query_without_statement_is_rejected(self, query):
        """Should reject empty, whitespace-only and comment-only queries before the engine runs."""
        with patch('awslabs.s3_tables_mcp_server.database.PyIcebergEngine') as mock_engine:
            with pytest.raises(ValueError, match='exactly one SQL statement'):
                await query_database_resource(
                    warehouse='s3://w/', region='r', namespace='n', query=query
                )
            mock_engine.assert_not_called()

    @pytest.mark.asyncio
    async def test_engine_execute_query_raises(self):
        """Should propagate exceptions from engine.execute_query."""
        with (
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergConfig'),
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergEngine') as mock_engine,
        ):
            engine_instance = MagicMock()
            engine_instance.execute_query.side_effect = RuntimeError('engine error')
            mock_engine.return_value = engine_instance
            with pytest.raises(RuntimeError, match='engine error'):
                await query_database_resource(
                    warehouse='s3://w/', region='r', namespace='n', query='SELECT 1'
                )


class TestAppendRowsToTableResourceEdgeCases:
    """Test edge cases and error handling for append_rows_to_table_resource."""

    @pytest.mark.asyncio
    async def test_append_empty_rows(self):
        """Should succeed and report 0 rows appended if rows is empty."""
        with (
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergConfig'),
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergEngine') as mock_engine,
        ):
            engine_instance = MagicMock()
            mock_engine.return_value = engine_instance
            result = await append_rows_to_table_resource(
                warehouse='s3://w/', region='r', namespace='n', table_name='t', rows=[]
            )
            assert result['status'] == 'success'
            assert result['rows_appended'] == 0
            engine_instance.append_rows.assert_called_once_with('t', [])

    @pytest.mark.asyncio
    async def test_append_rows_engine_raises(self):
        """Should propagate exceptions from engine.append_rows."""
        with (
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergConfig'),
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergEngine') as mock_engine,
        ):
            engine_instance = MagicMock()
            engine_instance.append_rows.side_effect = RuntimeError('append error')
            mock_engine.return_value = engine_instance
            with pytest.raises(RuntimeError, match='append error'):
                await append_rows_to_table_resource(
                    warehouse='s3://w/',
                    region='r',
                    namespace='n',
                    table_name='t',
                    rows=[{'id': 1}],
                )


class TestReadOnlyQueryValidation:
    """Regression tests for the query_database read-only guard (file and network access)."""

    @pytest.mark.parametrize(
        'query',
        [
            # Table functions that read local files
            "SELECT * FROM read_csv('/etc/passwd')",
            "SELECT * FROM read_parquet('/tmp/x.parquet')",
            "SELECT * FROM read_json('/tmp/x.json')",
            "SELECT * FROM read_csv('/etc/passwd', has_headers => false, delimiter => ':')",
            # Scalar functions that read files, fetch URLs or write files
            "SELECT url_download('/tmp/x')",
            "SELECT url_download('http://169.254.169.254/latest/meta-data/')",
            "SELECT url_upload('a', '/tmp/x')",
            "SELECT file('/tmp/x')",
            "SELECT file_size('/tmp/x')",
            "SELECT audio_file('/tmp/x')",
            "SELECT video_file('/tmp/x')",
            "SELECT tokenize_encode(a, 'gpt2') FROM t",
            # Case, quoting and qualification
            "SELECT * FROM READ_CSV('/etc/passwd')",
            "SELECT * FROM Read_Csv('/etc/passwd')",
            'SELECT * FROM "read_csv"(\'/etc/passwd\')',
            "SELECT * FROM daft.read_csv('/etc/passwd')",
            'SELECT x."url_download"(\'/tmp/x\') FROM t',
            # Whitespace and comments between the name and '('
            "SELECT * FROM read_csv ('/etc/passwd')",
            "SELECT * FROM read_csv\n('/etc/passwd')",
            "SELECT * FROM read_csv/**/('/etc/passwd')",
            "SELECT * FROM read_csv -- c\n('/etc/passwd')",
            "/* leading */ SELECT * FROM read_csv('/etc/passwd')",
            # Nested in CTEs, subqueries, joins, unions and allowed functions
            "WITH c AS (SELECT * FROM read_csv('/etc/passwd')) SELECT * FROM c",
            "SELECT * FROM (SELECT * FROM read_csv('/etc/passwd')) s",
            "SELECT * FROM t JOIN read_csv('/etc/passwd') p ON t.a = p.a",
            "SELECT * FROM t LEFT OUTER JOIN read_json('/tmp/x') p ON t.a = p.a",
            "SELECT a FROM t UNION ALL SELECT a FROM read_parquet('/tmp/x')",
            "SELECT * FROM t WHERE a IN (SELECT a FROM read_csv('/etc/passwd'))",
            "SELECT lower(url_download('/tmp/x')) FROM t",
            "SELECT coalesce((SELECT a FROM read_csv('/etc/passwd')), 1)",
            # File paths as table references
            "SELECT * FROM '/etc/passwd'",
            "SELECT * FROM t, '/etc/passwd'",
            "SELECT * FROM t JOIN '/etc/passwd' p ON t.a = p.a",
            "SELECT * FROM (SELECT * FROM '/etc/passwd') s",
            "SELECT * FROM t WHERE a IN (SELECT a FROM '/etc/passwd')",
            "SELECT extract(year FROM (SELECT a FROM '/etc/passwd'))",
            "SELECT * FROM t JOIN u ON t.a = u.a, '/etc/passwd'",
            "SELECT * FROM t JOIN u USING (id), '/etc/passwd'",
            "SELECT * FROM ('/etc/passwd')",
            "SELECT * FROM t, ('/etc/passwd')",
            "SELECT * FROM t JOIN ('/etc/passwd') p ON t.a = p.a",
            "SELECT * FROM ((('/etc/passwd')))",
            "SELECT * FROM E'/etc/passwd'",
            # Clause keywords used as names, which stop FROM-list tracking
            "SELECT * FROM (SELECT 1) AS where, '/etc/passwd'",
            "SELECT * FROM t AS limit, '/etc/passwd'",
            "SELECT * FROM t AS select, '/etc/passwd'",
            "SELECT * FROM t AS union, '/etc/passwd'",
            "SELECT * FROM s.where, '/etc/passwd'",
            "SELECT * FROM where.t, '/etc/passwd'",
            "WITH where AS (SELECT 1) SELECT * FROM where, '/etc/passwd'",
            "SELECT * FROM t, limit, '/etc/passwd'",
            "SELECT * FROM t JOIN where USING (a), '/etc/passwd'",
            "SELECT * FROM /**/ where, '/etc/passwd'",
            # Clause keywords used as columns in a join condition, and APPLY
            'SELECT * FROM t JOIN (SELECT 1 AS "offset") u ON t.a = offset, \'/etc/passwd\'',
            'SELECT * FROM t JOIN (SELECT 1 AS "offset") u ON offset = t.a, \'/etc/passwd\'',
            "SELECT * FROM t JOIN u ON t.a = limit, ('/etc/passwd')",
            "SELECT * FROM t JOIN u ON t.a = window, lower('/etc/passwd')",
            "SELECT * FROM t JOIN u ON t.a = u.a CROSS APPLY '/etc/passwd'",
            "SELECT * FROM t JOIN u USING (a) OUTER APPLY '/etc/passwd'",
            "SELECT * FROM t CROSS APPLY ('/etc/passwd')",
            # IS [NOT] DISTINCT FROM (unsupported by Daft) and look-alikes that are
            # really FROM clauses
            "SELECT * FROM t WHERE a IS DISTINCT FROM 'x'",
            'SELECT * FROM t WHERE 1 IS NOT DISTINCT FROM b',
            # String literals as parts of dotted names
            "SELECT * FROM t JOIN u ON t.a = offset, x.'/etc/passwd'",
            'SELECT * FROM t JOIN u ON t.a = limit, "x".\'/etc/passwd\'',
            "SELECT * FROM s.'/etc/passwd'",
            "SELECT a.'b' FROM t",
            # GROUP BY / ORDER BY used as a table name in a reopened FROM list
            "SELECT * FROM t JOIN u ON t.a = offset, group by, '/etc/passwd'",
            "SELECT * FROM t JOIN u ON t.a = limit, order by, lower('/etc/passwd')",
            "SELECT * FROM t, (order by '/etc/passwd')",
            # TABLE query bodies
            "SELECT * FROM t WHERE a IN (TABLE '/etc/passwd')",
            "SELECT * FROM t WHERE EXISTS (TABLE '/etc/passwd')",
            "WITH c AS (TABLE '/etc/passwd') SELECT * FROM c",
            # WITH subqueries inside call arguments
            "SELECT coalesce(WITH c AS (SELECT 1) FROM '/etc/passwd')",
            "SELECT lower(WITH c AS (SELECT 1) SELECT a FROM '/etc/passwd')",
            "SELECT NOT DISTINCT FROM '/etc/passwd'",
            "SELECT is DISTINCT FROM '/etc/passwd'",
            "SELECT DISTINCT ON (1) is DISTINCT FROM '/etc/passwd'",
            "SELECT DISTINCT ON(1) is DISTINCT FROM '/etc/passwd'",
            "SELECT DISTINCT ON (1) is NOT DISTINCT FROM '/etc/passwd'",
            "SELECT TOP 1 is DISTINCT FROM '/etc/passwd'",
            "SELECT TOP 1 PERCENT is DISTINCT FROM '/etc/passwd'",
            "SELECT TOP 1 WITH TIES is DISTINCT FROM '/etc/passwd'",
            "SELECT DISTINCT TOP 1 is DISTINCT FROM '/etc/passwd'",
            "SELECT a FROM t UNION SELECT TOP 1 is DISTINCT FROM '/etc/passwd'",
            'SELECT top FROM t',
            "SELECT AS STRUCT is DISTINCT FROM '/etc/passwd'",
            "SELECT DISTINCT AS VALUE is DISTINCT FROM '/etc/passwd'",
            "SELECT a b is DISTINCT FROM '/etc/passwd'",
            "SELECT 1 x is NOT DISTINCT FROM '/etc/passwd'",
            'SELECT DISTINCT ON (a) a FROM t',
            "SELECT a, NOT DISTINCT FROM '/etc/passwd'",
            "SELECT a, IS NOT DISTINCT FROM '/etc/passwd'",
            # Allowed scalar function names used as table functions
            "SELECT * FROM lower('/etc/passwd')",
            "SELECT * FROM t JOIN lower('/etc/passwd') p ON 1=1",
            "SELECT * FROM t, upper('/etc/passwd')",
            "SELECT * FROM (lower('/etc/passwd'))",
            'SELECT * FROM unnest(a)',
            # Lexer differences between sqlparse and Daft
            'SELECT "a\\b" FROM t',
            "SELECT E'\\x' FROM t",
            'SELECT `a` FROM t',
            'SELECT a\u00a0FROM t',
            'SELECT a FROM t ORDER\u00a0BY a',
            'SELECT a\u2028FROM t',
            "SELECT * FROM t WHERE a = 1 +-- '\n 0 UNION ALL SELECT * FROM read_csv('/etc/passwd') -- '",
            "SELECT * FROM t WHERE a = 1 %-- '\n 0 UNION ALL SELECT * FROM read_csv('/etc/passwd') -- '",
            "SELECT * FROM t WHERE a = 1 |-- '\n 0 UNION ALL SELECT * FROM read_csv('/etc/passwd') -- '",
            "SELECT * FROM t WHERE a = 1 +/* ' */ 0 UNION ALL SELECT * FROM read_csv('/etc/passwd') -- '",
            "SELECT * FROM t WHERE a = b ||/* ' */ 0 UNION ALL SELECT * FROM read_csv('/x') -- '",
            'SELECT @x FROM t',
            'SELECT ##x FROM t',
            'SELECT ? FROM t',
            'SELECT a FROM t WHERE b = :p',
            "SELECT * #'\nFROM read_csv('/etc/passwd') -- '",
            'SELECT 1 #x',
            'SELECT a FROM t WHERE b = \u00b4x\u00b4',
            "SELECT a WITH' TIME ZONE 'UTC' FROM t",
            "SELECT * FROM t JOIN u ON t.a = u.a JOIN('/etc/passwd') p ON 1=1",
            "SELECT * FROM t WHERE EXISTS(SELECT 1 FROM '/etc/passwd')",
            "SELECT 1 -- x\r' \nFROM read_csv('/etc/passwd') -- '",
            "SELECT 1 /* /* */ ' */ FROM read_csv('/etc/passwd') -- '",
            "SELECT 'x\\' , read_csv('/etc/passwd'), '",
            "SELECT 1 # , read_csv('/etc/passwd')",
            'SELECT $$abc$$',
            # sqlparse lexes '[...]' as one name; Daft evaluates it as an array
            "SELECT [url_download('file:///tmp/x')] AS x FROM t",
            "SELECT [url_upload(s, '/tmp/x')] AS x FROM t",
            "SELECT a, [read_csv('/etc/passwd')] FROM t",
            'SELECT [a] FROM t',
            # Unknown functions and column lists on names
            'SELECT not_a_real_function(a) FROM t',
            'WITH c(a) AS (SELECT 1) SELECT * FROM c',
            'SELECT foo_join(a) FROM t',
            # Multiple statements and non-SELECT statements
            "SELECT 1; SELECT * FROM read_csv('/etc/passwd')",
            'SELECT 1; SELECT 2',
            'SHOW TABLES',
            'DESCRIBE t',
            'EXPLAIN SELECT 1',
            # Unbalanced parentheses
            'SELECT (1',
            'SELECT 1)',
        ],
    )
    @pytest.mark.asyncio
    async def test_rejects_file_network_and_unsafe_queries(self, query):
        """Should reject the query before any engine or Daft session is created.

        query_database_resource can raise ValueError from more than one check, so
        also require that the read-only validator rejects the query on its own and
        that the rejection is not the parser-version check.
        """
        from awslabs.s3_tables_mcp_server.database import _validate_read_only_query

        with patch('awslabs.s3_tables_mcp_server.database.PyIcebergEngine') as mock_engine:
            with pytest.raises(ValueError) as rejection:
                await query_database_resource(
                    warehouse='s3://w/', region='r', namespace='n', query=query
                )
            mock_engine.assert_not_called()
        assert 'query_database is disabled' not in str(rejection.value)
        with pytest.raises(ValueError):
            _validate_read_only_query(query)

    @pytest.mark.parametrize(
        'query',
        [
            'SELECT * FROM customers LIMIT 10',
            'select * from customers',
            'SELECT "Customer Id", "name" FROM "customers"',
            'SELECT region, count(*), sum(amount), avg(amount) FROM orders GROUP BY region',
            'SELECT count(DISTINCT customer_id) FROM orders',
            'SELECT CAST(amount AS DECIMAL(10, 2)) FROM orders',
            'SELECT extract(year FROM order_date), date_trunc_safe FROM orders',
            "SELECT lower(name), upper(name), concat(a, '-', b) FROM t",
            "SELECT coalesce(a, 0), round(b, 2), abs(c) FROM t WHERE d LIKE 'A%'",
            "SELECT * FROM t WHERE note = 'John (Jr)'",
            "SELECT * FROM t WHERE note = 'read_csv(''/etc/passwd'')'",
            'SELECT a, row_number() OVER (PARTITION BY b ORDER BY c DESC) FROM t',
            'SELECT a, lag(a, 1) OVER (ORDER BY b) FROM t',
            'SELECT * FROM t JOIN u ON t.id = u.id',
            'SELECT * FROM t LEFT OUTER JOIN u USING (id)',
            "SELECT * FROM t JOIN u ON t.id = u.id AND u.kind = 'x'",
            'SELECT * FROM t WHERE a IN (SELECT a FROM u)',
            'SELECT * FROM t WHERE EXISTS (SELECT 1 FROM u WHERE u.a = t.a)',
            'SELECT * FROM (SELECT a FROM t) s',
            'SELECT * FROM t JOIN (SELECT id FROM u) s ON t.id = s.id',
            'SELECT a, row_number() OVER(PARTITION BY b ORDER BY c) FROM t',
            'SELECT * FROM t WHERE EXISTS(SELECT 1 FROM u)',
            'SELECT * FROM t JOIN(SELECT id FROM u) s ON t.id = s.id',
            'SELECT * FROM t WHERE NOT(a = 1) AND(b = 2) OR(c = 3)',
            "SELECT a FROM t WHERE note = 'issue #12'",
            'SELECT "col#1" FROM t',
            "SELECT list_join(tags, ',') FROM t",
            "SELECT list_join(a, b), 'x' FROM t",
            "SELECT ts AT TIME ZONE 'UTC' FROM t",
            'SELECT a::int, t.*, -1, a * b, a || b, 1.5e3 FROM t WHERE x <= 1 AND a <> b',
            'SELECT CAST(a AS DOUBLE PRECISION) FROM t ORDER BY a NULLS LAST',
            'SELECT a - -1, a % 2, a / 2 FROM t WHERE b != 3',
            "SELECT a FROM t WHERE b ILIKE 'x%' AND c NOT LIKE 'y'",
            'SELECT 0x1F, .5, 1., 1e-5 FROM t',
            'SELECT a AS total, b AS "where" FROM t AS x',
            'SELECT x.a FROM retail_data.customers AS x',
            'SELECT region, year(d), count(*) FROM orders GROUP BY region, year(d)',
            'SELECT * FROM t ORDER BY a, lower(b)',
            "SELECT * FROM t ORDER BY a, 'x'",
            'SELECT a, count(*) FROM t GROUP BY a, CAST(b AS DATE) ORDER BY a, upper(c)',
            "SELECT a FROM t UNION SELECT 'x' FROM u",
            "WITH c AS (SELECT 1 AS a) SELECT 'x', 'y' FROM c",
            "SELECT * FROM t JOIN u ON t.a = u.a WHERE t.b IN ('x', 'y')",
            'SELECT a FROM t\tWHERE b = 1\r\nORDER BY a',
            'SELECT * FROM (SELECT lower(a) AS l FROM t) s',
            'SELECT * FROM t LEFT JOIN (SELECT id FROM u) s USING (id)',
            'SELECT * FROM (t JOIN u ON t.id = u.id)',
            "SELECT * FROM t JOIN u ON t.id = u.id, v WHERE v.k = 'x'",
            "SELECT a FROM t /* block comment */ WHERE b = 'c'",
            'WITH c AS (SELECT a FROM t) SELECT * FROM c',
            'SELECT a FROM t UNION ALL SELECT a FROM u',
            "SELECT CASE WHEN a > 0 THEN 'pos' ELSE 'neg' END FROM t",
            'SELECT a FROM t -- trailing comment',
            'SELECT a FROM t;',
            'SELECT a FROM retail_data.customers',
        ],
    )
    @pytest.mark.asyncio
    async def test_allows_legitimate_queries(self, query):
        """Should pass legitimate SELECT queries through to the engine unchanged."""
        with (
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergConfig'),
            patch('awslabs.s3_tables_mcp_server.database.PyIcebergEngine') as mock_engine,
        ):
            engine_instance = MagicMock()
            engine_instance.execute_query.return_value = {'columns': [], 'rows': []}
            mock_engine.return_value = engine_instance
            await query_database_resource(
                warehouse='s3://w/', region='r', namespace='n', query=query
            )
            engine_instance.execute_query.assert_called_once_with(query)

    def test_allowlist_excludes_io_functions(self):
        """The allowlist must never contain Daft functions that do file or network I/O."""
        from awslabs.s3_tables_mcp_server.database import ALLOWED_SQL_FUNCTIONS

        io_functions = {
            'audio_file',
            'file',
            'file_size',
            'image_decode',
            'read_csv',
            'read_deltalake',
            'read_iceberg',
            'read_json',
            'read_parquet',
            'tokenize_decode',
            'tokenize_encode',
            'url_download',
            'url_upload',
            'video_file',
        }
        assert not (ALLOWED_SQL_FUNCTIONS & io_functions)
        assert all(
            not name.startswith(('read_', 'url_', 'write_')) for name in ALLOWED_SQL_FUNCTIONS
        )


def test_guard_was_audited_against_pinned_parser_versions():
    """The read-only guard depends on how these exact versions tokenize SQL.

    If this fails after an upgrade, re-audit _validate_read_only_query (and the
    plan check in engines/pyiceberg.py) against the new versions before updating it.
    """
    from awslabs.s3_tables_mcp_server.database import AUDITED_PARSER_VERSIONS
    from importlib.metadata import version

    assert version('sqlparse') == '0.6.0'
    assert version('daft') == '0.7.1'
    assert AUDITED_PARSER_VERSIONS == {'sqlparse': '0.6.0', 'daft': '0.7.1'}


# Daft 0.7.1 SQL functions that are neither allowed nor matched by the plan check's
# I/O pattern. Each was reviewed as not doing file or network I/O; they are left
# out of ALLOWED_SQL_FUNCTIONS only because read-only queries do not need them.
REVIEWED_NON_IO_FUNCTIONS = frozenset(
    {
        'AzureConfig',
        'GCSConfig',
        'HTTPConfig',
        'S3Config',
        'TosConfig',
        'cosine_distance',
        'decode',
        'deserialize',
        'encode',
        'extract_all',
        'jq',
        'minhash',
        'monotonically_increasing_id',
        'partitioning_days',
        'partitioning_hours',
        'partitioning_iceberg_bucket',
        'partitioning_iceberg_truncate',
        'partitioning_months',
        'partitioning_years',
        'serialize',
        'to_mode',
        'try_decode',
        'try_deserialize',
        'try_encode',
    }
)


def test_every_daft_sql_function_is_classified():
    """Every Daft SQL function must be allowed, caught by the plan check, or reviewed.

    A new function after a Daft upgrade fails this test until someone decides which
    group it belongs to.
    """
    from awslabs.s3_tables_mcp_server.database import _PAREN_KEYWORDS, ALLOWED_SQL_FUNCTIONS
    from awslabs.s3_tables_mcp_server.engines.pyiceberg import _IO_FUNCTION_PATTERN
    from daft import daft as daft_native

    names = {function.name for function in daft_native.list_sql_functions()}
    unclassified = {
        name
        for name in names - ALLOWED_SQL_FUNCTIONS - REVIEWED_NON_IO_FUNCTIONS
        if not _IO_FUNCTION_PATTERN.search(f'{name.lower()}(')
    }
    assert not unclassified, sorted(unclassified)
    assert not (ALLOWED_SQL_FUNCTIONS & REVIEWED_NON_IO_FUNCTIONS)
    # A call spelled like one of these keywords skips the function allowlist.
    allowlist_exempt = {k.lower() for k in _PAREN_KEYWORDS} | {'join', 'apply'}
    assert not ({n.lower() for n in names} & allowlist_exempt)

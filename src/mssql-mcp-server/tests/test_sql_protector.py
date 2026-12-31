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

"""Tests for the pluggable SQL protectors."""

import pytest
from awslabs.mssql_mcp_server import server
from awslabs.mssql_mcp_server.connection.db_connection_map import ConnectionMethod
from awslabs.mssql_mcp_server.server import default_sql_protector
from awslabs.mssql_mcp_server.sql_protector import (
    RegexSqlProtector,
    SqlProtectionError,
    SqlProtector,
    SqlProtectorChain,
    query_injection_risk_key,
    write_query_prohibited_key,
)
from awslabs.mssql_mcp_server.sqlglot_sql_protector import (
    SqlglotSqlProtector,
    query_not_verifiable_key,
)
from mcp.shared.exceptions import MCPError
from unittest.mock import AsyncMock, MagicMock


# Batches that hide statements from the regex detector by putting comment markers inside
# string literals or delimited identifiers, or that SQL Server splits where sqlglot would not.
BYPASS_PAYLOADS = [
    "SELECT '/*' AS a; UPDATE t SET x=1; COMMIT; SELECT '*/' AS c",
    "SELECT N'/*' AS a; DROP TABLE t; COMMIT; SELECT N'*/' AS c",
    "SELECT '/*' AS a\nDELETE FROM t\nCOMMIT\nSELECT '*/' AS c",
    'SELECT 1 AS [/*]; DROP TABLE t; COMMIT; SELECT 1 AS [*/]',
    'SELECT 1 AS "/*"; DROP TABLE t; COMMIT; SELECT 1 AS "*/"',
    'SELECT 1\n-- x\rDROP TABLE t\n',
    'SELECT 1\nDELETE FROM t\nCOMMIT',
    'SELECT 1 x\nDBCC CHECKDB',
]

# Statements smuggled between string-literal comment markers, one per denied construct.
SMUGGLED_STATEMENTS = [
    'KILL 55',
    'SELECT * INTO newt FROM t',
    'SELECT NEXT VALUE FOR s',
    "SELECT * FROM OPENROWSET('a','b','c')",
    "SELECT * FROM OPENQUERY(ls, 'SELECT 1')",
    'BEGIN TRAN',
    'USE master',
    "EXEC('x')",
    'GRANT SELECT ON t TO u',
    'TRUNCATE TABLE t',
    'IF 1=1 DELETE FROM t',
    'WITH c AS (SELECT 1 a) DELETE FROM c',
    'MERGE t USING s ON 1=1 WHEN MATCHED THEN DELETE;',
]

READONLY_QUERIES = [
    'SELECT * FROM users',
    "SELECT TOP 10 * FROM dbo.Orders WITH (NOLOCK) WHERE Status = N'Open' ORDER BY OrderDate DESC",
    'SELECT * FROM users WHERE id = %s',
    'SELECT * FROM users WHERE id = @id',
    'WITH c AS (SELECT id, ROW_NUMBER() OVER (PARTITION BY dept ORDER BY id) rn FROM emp) '
    'SELECT * FROM c WHERE rn = 1',
    'SELECT a.id FROM a LEFT JOIN b ON a.id = b.id '
    'CROSS APPLY (SELECT TOP 1 * FROM c WHERE c.id = a.id) x',
    'SELECT @@VERSION',
    'SELECT CURRENT_USER, SYSTEM_USER, SESSION_USER, USER_NAME()',
    'SELECT GETDATE(), CURRENT_TIMESTAMP',
    'SELECT id FROM t FOR JSON PATH',
    "SELECT id FROM t FOR XML PATH('')",
    'SELECT * FROM t ORDER BY id OFFSET 10 ROWS FETCH NEXT 10 ROWS ONLY',
    'SELECT [key], [order], [user] FROM t',
    'SELECT * FROM t PIVOT (SUM(v) FOR k IN ([a],[b])) p',
    'SELECT 1 UNION ALL SELECT 2',
    "SELECT STRING_AGG(name, ',') WITHIN GROUP (ORDER BY name) FROM t",
    'SELECT 1;',
    '-- comment\nSELECT 1',
    "SELECT * FROM t WHERE name = 'INSERT INTO x'",
    'DECLARE @x INT = 1',
    'SET NOCOUNT ON',
    'IF 1=1 SELECT 1 ELSE SELECT 2',
    'IF EXISTS (SELECT 1 FROM t) SELECT 1',
    'WHILE 1=0 SELECT 1',
]


# ─── SqlProtectorChain ───────────────────────────────────────────────────────


class _Recorder(SqlProtector):
    def __init__(self, tag: str, calls: list):
        self.tag = tag
        self.calls = calls

    def protect(self, sql: str, *, readonly: bool) -> str:
        self.calls.append((self.tag, sql, readonly))
        return f'{sql}+{self.tag}'


class _Rejector(SqlProtector):
    def protect(self, sql: str, *, readonly: bool) -> str:
        raise SqlProtectionError('no', 'reason')


def test_chain_runs_protectors_in_order_and_threads_output():
    """Each protector receives the previous protector's output, in order."""
    calls = []
    chain = SqlProtectorChain([_Recorder('a', calls), _Recorder('b', calls)])
    assert chain.protect('q', readonly=True) == 'q+a+b'
    assert calls == [('a', 'q', True), ('b', 'q+a', True)]


def test_chain_stops_at_first_rejection():
    """A rejection stops the chain; later protectors do not run."""
    calls = []
    chain = SqlProtectorChain([_Rejector(), _Recorder('a', calls)])
    with pytest.raises(SqlProtectionError) as exc:
        chain.protect('q', readonly=False)
    assert exc.value.message == 'no'
    assert exc.value.reasons == 'reason'
    assert calls == []


def test_chain_rejects_empty_protector_list():
    """An empty chain would let everything through, so it is refused."""
    with pytest.raises(ValueError):
        SqlProtectorChain([])


def test_default_chain_composition():
    """The server default runs the regex checks first, then the sqlglot checks."""
    chain = default_sql_protector()
    assert isinstance(chain, SqlProtectorChain)
    assert [type(p) for p in chain.protectors] == [RegexSqlProtector, SqlglotSqlProtector]


# ─── RegexSqlProtector ───────────────────────────────────────────────────────


def test_regex_protector_passes_safe_sql_unchanged():
    """Safe SQL is returned as-is."""
    assert RegexSqlProtector().protect('SELECT 1', readonly=True) == 'SELECT 1'


def test_regex_protector_rejects_mutation_in_readonly():
    """Mutating keywords are rejected in read-only mode with the read-only message."""
    with pytest.raises(SqlProtectionError) as exc:
        RegexSqlProtector().protect('DELETE FROM t', readonly=True)
    assert exc.value.message == write_query_prohibited_key
    assert exc.value.reasons == ['DELETE']


def test_regex_protector_allows_mutation_in_write_mode():
    """Mutating keywords are allowed in write mode."""
    assert RegexSqlProtector().protect('DELETE FROM t', readonly=False) == 'DELETE FROM t'


@pytest.mark.parametrize('readonly', [True, False])
def test_regex_protector_rejects_injection_in_every_mode(readonly):
    """Injection patterns are rejected regardless of mode."""
    with pytest.raises(SqlProtectionError) as exc:
        RegexSqlProtector().protect('SELECT 1 WHERE 1 = 1 OR 1=1', readonly=readonly)
    assert exc.value.message == query_injection_risk_key


@pytest.mark.parametrize('sql', BYPASS_PAYLOADS[:5])
def test_regex_protector_alone_misses_lexer_bypasses(sql):
    """Documents the regex detector's known gap that SqlglotSqlProtector closes."""
    assert RegexSqlProtector().protect(sql, readonly=True) == sql


# ─── SqlglotSqlProtector ─────────────────────────────────────────────────────


@pytest.mark.parametrize('sql', READONLY_QUERIES)
def test_sqlglot_protector_allows_readonly_queries(sql):
    """Ordinary read-only T-SQL passes and is returned unmodified."""
    assert SqlglotSqlProtector().protect(sql, readonly=True) == sql


@pytest.mark.parametrize('sql', BYPASS_PAYLOADS)
def test_sqlglot_protector_blocks_bypass_payloads(sql):
    """Batches that hide statements from the regex detector are rejected."""
    with pytest.raises(SqlProtectionError):
        SqlglotSqlProtector().protect(sql, readonly=True)


@pytest.mark.parametrize('statement', SMUGGLED_STATEMENTS)
def test_sqlglot_protector_blocks_smuggled_statements(statement):
    """Each denied construct is rejected even when hidden from the regex detector."""
    sql = f"SELECT '/*'\n{statement}\nSELECT '*/'"
    with pytest.raises(SqlProtectionError):
        SqlglotSqlProtector().protect(sql, readonly=True)


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT * INTO #tmp FROM t',
        'SELECT NEXT VALUE FOR dbo.seq',
        "SELECT * FROM OPENROWSET('SQLNCLI', 'x', 'SELECT 1')",
        "SELECT * FROM OPENDATASOURCE('a', 'b').db.dbo.t",
        "SELECT * FROM OPENXML(@h, '/r')",
    ],
)
def test_sqlglot_protector_blocks_writes_inside_select(sql):
    """Writes and external access that parse as a SELECT are still rejected."""
    with pytest.raises(SqlProtectionError) as exc:
        SqlglotSqlProtector().protect(sql, readonly=True)
    assert exc.value.message == write_query_prohibited_key


@pytest.mark.parametrize('sql', ["WAITFOR DELAY '00:00:05'", 'dbo.usp_x @a=1', ''])
def test_sqlglot_protector_fails_closed_on_unverifiable_sql(sql):
    """SQL that does not parse, or parses to nothing, is rejected."""
    with pytest.raises(SqlProtectionError) as exc:
        SqlglotSqlProtector().protect(sql, readonly=True)
    assert exc.value.message in (query_not_verifiable_key, write_query_prohibited_key)


def test_sqlglot_protector_reports_parse_errors_as_unverifiable():
    """A parse error carries the unverifiable message."""
    with pytest.raises(SqlProtectionError) as exc:
        SqlglotSqlProtector().protect('SELECT FROM WHERE (', readonly=True)
    assert exc.value.message == query_not_verifiable_key


def test_sqlglot_protector_reports_empty_sql_as_unverifiable():
    """Whitespace-only SQL carries the unverifiable message."""
    with pytest.raises(SqlProtectionError) as exc:
        SqlglotSqlProtector().protect('   ', readonly=True)
    assert exc.value.message == query_not_verifiable_key


def test_sqlglot_protector_does_nothing_in_write_mode():
    """In write mode the sqlglot protector passes everything through."""
    sql = 'SELECT 1; DELETE FROM t; COMMIT'
    assert SqlglotSqlProtector().protect(sql, readonly=False) == sql


@pytest.mark.parametrize('sql', BYPASS_PAYLOADS + ['DELETE FROM t'])
def test_default_chain_blocks_bypass_payloads(sql):
    """The server's default chain rejects every bypass payload in read-only mode."""
    with pytest.raises(SqlProtectionError):
        default_sql_protector().protect(sql, readonly=True)


# ─── run_query integration ───────────────────────────────────────────────────


def _mock_connection(mocker, readonly: bool):
    conn = MagicMock()
    conn.readonly_query = readonly
    conn.execute_query = AsyncMock(
        return_value={'columnMetadata': [{'name': 'a'}], 'records': [[{'longValue': 1}]]}
    )
    mocker.patch.object(server.db_connection_map, 'get', return_value=conn)
    return conn


async def _run(sql: str):
    return await server.run_query(
        sql=sql,
        ctx=server.DummyCtx(),
        connection_method=ConnectionMethod.MSSQL_PASSWORD,
        instance_identifier='i',
        db_endpoint='e',
        database='d',
    )


@pytest.mark.asyncio
async def test_run_query_blocks_report_payload_in_readonly(mocker):
    """A write hidden by the reported string-literal comment bypass never reaches the database."""
    conn = _mock_connection(mocker, readonly=True)
    with pytest.raises(MCPError):
        await _run("SELECT '/*' AS a; UPDATE t SET x = 1; COMMIT; SELECT '*/' AS c")
    conn.execute_query.assert_not_called()


@pytest.mark.asyncio
async def test_run_query_executes_sql_returned_by_protector(mocker):
    """run_query executes exactly what the protector chain returns."""
    conn = _mock_connection(mocker, readonly=True)
    protector = MagicMock()
    protector.protect.return_value = 'SELECT 42'
    mocker.patch.object(server, 'sql_protector', protector)
    await _run('SELECT 1')
    protector.protect.assert_called_once_with('SELECT 1', readonly=True)
    assert conn.execute_query.call_args.args[0] == 'SELECT 42'


@pytest.mark.asyncio
async def test_run_query_maps_protection_error_to_invalid_params(mocker):
    """A protector rejection surfaces as an MCPError carrying the protector's message."""
    conn = _mock_connection(mocker, readonly=False)
    mocker.patch.object(server, 'sql_protector', _Rejector())
    with pytest.raises(MCPError) as exc:
        await _run('SELECT 1')
    assert 'no' in str(exc.value)
    conn.execute_query.assert_not_called()


@pytest.mark.parametrize(
    'sql',
    [
        'IF 1=1 DROP TABLE t',
        'IF 1=1 ALTER TABLE t ADD b INT',
        'WHILE 1=1 DROP TABLE t',
        'IF 1=1 SELECT 1 ELSE DROP TABLE t',
        'IF 1=1 BEGIN DROP TABLE t END',
        'IF EXISTS (SELECT 1) CREATE TABLE t (a INT)',
        'SELECT 1 WHERE EXISTS (SELECT * INTO x FROM t)',
    ],
)
def test_sqlglot_protector_blocks_writes_in_control_flow(sql):
    """Writes nested inside IF / WHILE / BEGIN...END blocks are rejected."""
    with pytest.raises(SqlProtectionError):
        SqlglotSqlProtector().protect(sql, readonly=True)


@pytest.mark.parametrize(
    'sql',
    [
        "PRINT 'hello'",
        "print N'it''s'",
        "PRINT @x + N'y'",
        'PRINT CONCAT(1, 2)',
        'PRINT 1 -- trailing comment',
        "PRINT 'contains DELETE and /* markers'",
    ],
)
def test_sqlglot_protector_allows_print(sql):
    """PRINT with a read-only argument is allowed and returned unmodified."""
    assert SqlglotSqlProtector().protect(sql, readonly=True) == sql


@pytest.mark.parametrize(
    'sql',
    [
        'PRINT',
        'PRINT   ',
        'PRINT 1 FROM t',
        'PRINT 1 WHERE 1 = 1',
        'PRINT 1, 2',
        'PRINT 1 UNION SELECT 2',
        "PRINT 'x' DELETE FROM t",
        "PRINT 'x'\nDELETE FROM t\nCOMMIT",
        'PRINT (SELECT NEXT VALUE FOR dbo.seq)',
        "PRINT (SELECT TOP 1 a FROM OPENQUERY(ls, 'SELECT 1'))",
        'PRINT (',
    ],
)
def test_sqlglot_protector_blocks_unsafe_print(sql):
    """PRINT whose argument is missing, not a single expression, or not read-only is rejected."""
    with pytest.raises(SqlProtectionError):
        SqlglotSqlProtector().protect(sql, readonly=True)


def test_default_chain_allows_print():
    """PRINT passes the regex checks and the sqlglot checks together."""
    assert default_sql_protector().protect("PRINT 'hello'", readonly=True) == "PRINT 'hello'"


# ─── batches without semicolons ──────────────────────────────────────────────


@pytest.mark.parametrize(
    'sql',
    [
        'DECLARE @x INT = 1\nSELECT @x',
        'DECLARE @x INT = 1 SELECT @x',
        'SELECT 1\nSELECT 2',
        'SET NOCOUNT ON\nSELECT CASE WHEN 1 = 1 THEN 2 END AS x\nSELECT 3',
        'IF 1=1 SELECT 1\nELSE SELECT 2\nSELECT 3',
        'DECLARE @t TABLE (a INT)\nSELECT * FROM @t',
        "DECLARE @x INT = 1\nPRINT @x\nSELECT 'done'",
        "DECLARE @s NVARCHAR(10) = N'SELECT'\nSELECT @s",
        'SELECT * FROM t WITH (NOLOCK)\nSELECT 2',
        'WITH c AS (SELECT 1 AS a)\nSELECT * FROM c\nSELECT 2',
        'SELECT 1 UNION\nSELECT 2',
        'SELECT 1 AS [select]\nSELECT 2',
        '-- leading comment\nDECLARE @x INT = 1\n-- between\nSELECT @x',
        'DECLARE @id INT = %s\nSELECT * FROM t WHERE id = @id',
    ],
)
def test_sqlglot_protector_allows_readonly_batches_without_semicolons(sql):
    """Read-only statements separated only by whitespace are split and allowed."""
    assert SqlglotSqlProtector().protect(sql, readonly=True) == sql


@pytest.mark.parametrize(
    'sql',
    [
        'DECLARE @x INT = 1\nDELETE FROM t',
        'SELECT 1\nUPDATE t SET x = 1',
        'SELECT 1\nDROP TABLE t',
        'SELECT 1\nINSERT INTO t VALUES (1)\nCOMMIT',
        'DECLARE @x INT = 1\nEXEC sp_who',
        'SELECT 1\nSELECT * INTO x FROM t',
        'SELECT 1\nTRUNCATE TABLE t',
        'SELECT 1\nUSE master',
        'usp_delete_all\nSELECT 1',
        "SELECT 1\nWAITFOR DELAY '00:00:05'",
        'SELECT 1\nBEGIN TRAN',
        'SELECT 1\nPRINT 1 FROM t',
        'SELECT 1\nfoo bar baz',
    ],
)
def test_sqlglot_protector_blocks_writes_in_batches_without_semicolons(sql):
    """A write, or anything unparseable, in a whitespace-separated batch is rejected."""
    with pytest.raises(SqlProtectionError):
        SqlglotSqlProtector().protect(sql, readonly=True)


# ─── false positives fixed after the first release ───────────────────────────


@pytest.mark.parametrize(
    'sql',
    [
        'DECLARE @end INT = 1\nSELECT @end',
        'DECLARE @begin INT = 0, @case INT = 1\nSELECT @begin + @case',
        'BEGIN DECLARE @end INT = 1 SELECT @end END',
        'SELECT 1;\n/* end of query */',
        'SELECT a FROM t;\n-- end of report',
        "PRINT 'a'\nSELECT 1",
        "PRINT 'a'\nPRINT 'b'",
        "BEGIN\n  PRINT 'a'\n  SELECT 1\nEND",
        'DECLARE @i INT = 5\nWHILE @i > 0\nBEGIN\n  PRINT @i\n  SET @i = @i - 1\nEND',
        'IF 1=1 BEGIN SELECT 1; END ELSE BEGIN SELECT 2 END',
        'SELECT * FROM sys.dm_db_index_physical_stats(DEFAULT, DEFAULT, DEFAULT, DEFAULT, DEFAULT)',
        'SELECT dbo.fn_tax(amount, DEFAULT) FROM dbo.orders',
        'SELECT c.name, c.precision, c.scale FROM sys.columns c',
        'SELECT t.[key], t.key FROM dbo.settings t',
    ],
)
def test_sqlglot_protector_allows_previously_rejected_readonly_sql(sql):
    """Read-only SQL that an earlier version of the sqlglot protector wrongly rejected."""
    assert SqlglotSqlProtector().protect(sql, readonly=True) == sql


@pytest.mark.parametrize(
    'sql',
    [
        'DECLARE @end INT = 1\nDELETE FROM t',
        'BEGIN SELECT @end END DELETE FROM t',
        'SELECT 1;\n/* x */\nDELETE FROM t',
        "PRINT 'a'\nDELETE FROM t",
        "BEGIN PRINT 'a' DROP TABLE t END",
        'IF 1=1 BEGIN SELECT 1; END ELSE BEGIN DELETE FROM t END',
        'SELECT dbo.f(DEFAULT)\nDELETE FROM t',
        'SELECT t.\nDELETE FROM u',
    ],
)
def test_sqlglot_protector_still_blocks_writes_near_fixed_false_positives(sql):
    """The relaxed checks for those false positives do not let writes through."""
    with pytest.raises(SqlProtectionError):
        SqlglotSqlProtector().protect(sql, readonly=True)


@pytest.mark.parametrize('sql', ['SELECT 1 AS DELETE', 'SELECT precision FROM sys.columns'])
def test_sqlglot_protector_reports_reserved_keyword_identifiers_as_unverifiable(sql):
    """An unquoted reserved keyword means sqlglot likely misread the query, not that it writes."""
    with pytest.raises(SqlProtectionError) as exc:
        SqlglotSqlProtector().protect(sql, readonly=True)
    assert exc.value.message == query_not_verifiable_key


# ─── BEGIN...END blocks without semicolons ───────────────────────────────────


@pytest.mark.parametrize(
    'sql',
    [
        'BEGIN SELECT 1 END',
        'BEGIN SELECT 1; END',
        'BEGIN SELECT 1 SELECT 2 END',
        'IF 1=1 BEGIN SELECT 1 END',
        'IF 1=1 BEGIN SELECT 1 SELECT 2 END ELSE BEGIN SELECT 3 END',
        'IF 1=1\nBEGIN\n  DECLARE @x INT = 1\n  SELECT @x\nEND\nSELECT 2',
        'WHILE 1=0 BEGIN SELECT 1 END',
        'BEGIN SELECT CASE WHEN 1=1 THEN 1 END END',
        'BEGIN BEGIN SELECT 1 END SELECT 2 END',
        'SELECT 1\nBEGIN SELECT 2 END\nSELECT 3',
        "BEGIN SELECT 'END' AS [end] END",
        'BEGIN /* END */ SELECT 1 -- END\nEND',
    ],
)
def test_sqlglot_protector_allows_readonly_blocks_without_semicolons(sql):
    """Read-only statements inside BEGIN...END blocks need no semicolons."""
    assert SqlglotSqlProtector().protect(sql, readonly=True) == sql


@pytest.mark.parametrize(
    'sql',
    [
        'BEGIN SELECT 1 DELETE FROM t END',
        'BEGIN SELECT 1 END DELETE FROM t',
        'IF 1=1 BEGIN SELECT 1 END ELSE BEGIN DROP TABLE t END',
        'WHILE 1=1 BEGIN SELECT 1 UPDATE t SET a = 1 END',
        'BEGIN BEGIN BEGIN COMMIT END END END',
        'BEGIN SELECT 1 BEGIN TRAN END',
        'BEGIN SELECT 1',
        'SELECT 1 END',
        'BEGIN END',
        'SELECT (BEGIN SELECT 1 END)',
        "BEGIN SELECT 'x' END; EXEC sp_who",
        'BEGIN ' * 20 + 'SELECT 1' + ' END' * 20,
    ],
)
def test_sqlglot_protector_blocks_writes_and_malformed_blocks(sql):
    """Writes inside or around blocks, and blocks that are not well formed, are rejected."""
    with pytest.raises(SqlProtectionError):
        SqlglotSqlProtector().protect(sql, readonly=True)


def test_default_chain_allows_readonly_block_without_semicolons():
    """The server's default chain allows an IF with a BEGIN...END block and no semicolons."""
    sql = 'IF 1=1\nBEGIN\n  SELECT 1\n  SELECT 2\nEND'
    assert default_sql_protector().protect(sql, readonly=True) == sql


def test_sqlglot_protector_rejects_batches_with_too_many_boundaries():
    """Splitting is bounded: a batch with too many possible boundaries is rejected."""
    sql = '\n'.join(['SELECT 1'] * 52) + '\nfoo bar'
    with pytest.raises(SqlProtectionError) as exc:
        SqlglotSqlProtector().protect(sql, readonly=True)
    assert exc.value.message == query_not_verifiable_key


def test_sqlglot_protector_rejects_unsplittable_batch_without_boundaries():
    """SQL that does not parse and has no possible boundary is unverifiable."""
    with pytest.raises(SqlProtectionError) as exc:
        SqlglotSqlProtector().protect('foo bar baz', readonly=True)
    assert exc.value.message == query_not_verifiable_key


def test_default_chain_allows_readonly_batch_without_semicolons():
    """The server's default chain allows a DECLARE followed by a SELECT on the next line."""
    sql = 'DECLARE @x INT = 1\nSELECT @x'
    assert default_sql_protector().protect(sql, readonly=True) == sql


def test_sqlglot_protector_rejects_untokenizable_sql():
    """SQL that sqlglot cannot even tokenize, such as an unterminated string, is unverifiable."""
    with pytest.raises(SqlProtectionError) as exc:
        SqlglotSqlProtector().protect("SELECT 'unterminated", readonly=True)
    assert exc.value.message == query_not_verifiable_key

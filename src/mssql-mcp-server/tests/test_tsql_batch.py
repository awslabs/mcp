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

"""Tests for the T-SQL batch splitter and the sqlglot extension it uses."""

import pytest
from awslabs.mssql_mcp_server.sql_protector import SqlProtectionError
from awslabs.mssql_mcp_server.sqlglot_sql_protector import SqlglotSqlProtector
from awslabs.mssql_mcp_server.sqlglot_tsql import SqlglotTSQL
from awslabs.mssql_mcp_server.tsql_batch import _rewrite, split_batch
from sqlglot import TokenType, exp


def _allowed(sql):
    return SqlglotSqlProtector().protect(sql, readonly=True) == sql


def _rejected(sql):
    with pytest.raises(SqlProtectionError):
        SqlglotSqlProtector().protect(sql, readonly=True)
    return True


# ─── sqlglot extension ───────────────────────────────────────────────────────


def test_tokenize_merges_variables_into_one_word():
    """`@end` and `@@ROWCOUNT` are single words, never the keyword END."""
    words = SqlglotTSQL.tokenize('SELECT @end, @@ROWCOUNT, @ x, [end]')
    assert [w.text for w in words] == [
        'SELECT',
        '@END',
        ',',
        '@@ROWCOUNT',
        ',',
        '@',
        'X',
        ',',
        '[END]',
    ]


def test_tokenize_keeps_keywords_after_commands_visible():
    """PRINT does not swallow the rest of its statement as one string token."""
    words = SqlglotTSQL.tokenize("PRINT 'a' SELECT 1")
    assert [w.text for w in words] == ['PRINT', "'A'", 'SELECT', '1']


def test_tokenize_knows_tsql_only_operators_and_type_names():
    """`!<`, `!>` and ISO type synonyms are T-SQL tokens."""
    words = SqlglotTSQL.tokenize('a !< b !> c NATIONAL CHARACTER VARYING')
    assert [w.token_type for w in words][1:4:2] == [TokenType.GTE, TokenType.LTE]
    assert words[-1].token_type == TokenType.NVARCHAR


def test_parse_rejects_command_fallbacks_and_drops_trailing_comments():
    """A parse with an opaque Command is not clean; a comment-only statement is dropped."""
    assert SqlglotTSQL.parse('SET STATISTICS IO ON') is None
    assert SqlglotTSQL.parse('not sql at all (') is None
    assert SqlglotTSQL.parse('-- only a comment') is None
    parsed = SqlglotTSQL.parse('SELECT 1;\n-- done')
    assert parsed is not None and len(parsed) == 1


def test_is_statement_node():
    """DDL and DML nodes are statement nodes; SELECT is not."""
    assert SqlglotTSQL.is_statement_node(exp.Delete())
    assert not SqlglotTSQL.is_statement_node(exp.Select())


@pytest.mark.parametrize('name', ['Qualify', 'Lateral', 'Using', 'Regexp', 'Xor', 'Ilike'])
def test_words_that_are_not_tsql_keywords_are_identifiers(name):
    """Keywords sqlglot shares with other dialects are plain identifiers in T-SQL."""
    assert _allowed(f'SELECT {name} FROM dbo.T WHERE {name} IS NOT NULL')
    assert _allowed(f'SELECT x FROM dbo.{name}')


# ─── control flow ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    'sql',
    [
        'IF 1=1 PRINT 1',
        "IF 1=1 PRINT 'a' ELSE PRINT 'b'",
        'IF (SELECT COUNT(*) FROM sys.tables) > 0 SELECT 1',
        'IF (1 = 1) AND 2 = 2 SELECT 1',
        'IF @x = 1 SELECT 1 ELSE IF @x = 2 SELECT 2 ELSE SELECT 3',
        'IF NOT EXISTS (SELECT 1 FROM sys.tables)\nBEGIN\n  SELECT 1\n  RETURN\nEND\nSELECT 2',
        'DECLARE @i INT = 0\nWHILE @i < 5 SET @i = @i + 1\nSELECT @i',
        'DECLARE @i INT = 0\nWHILE 1 = 1\nBEGIN\n  SET @i += 1\n  IF @i > 5 BREAK\nEND',
        'WHILE 1=0 BEGIN IF 1=1 CONTINUE SELECT 1 END',
        'BEGIN TRY\n  SELECT 1\nEND TRY\nBEGIN CATCH\n  SELECT ERROR_MESSAGE()\nEND CATCH',
        'BEGIN TRY SELECT 1 END TRY BEGIN CATCH THROW END CATCH',
        'BEGIN TRY SELECT CASE WHEN 1=1 THEN 1 END END TRY BEGIN CATCH END CATCH',
        'IF 1=1 BEGIN TRY SELECT 1 END TRY BEGIN CATCH PRINT ERROR_MESSAGE() END CATCH',
        'GOTO finish\nSELECT 1\nfinish:\nSELECT 2',
        'RETURN',
        'RETURN 0',
        'SELECT 1\nRETURN\nSELECT 2',
    ],
)
def test_allows_readonly_control_flow(sql):
    """IF, ELSE, WHILE, BREAK, CONTINUE, RETURN, GOTO, labels and TRY/CATCH are allowed."""
    assert _allowed(sql)


@pytest.mark.parametrize(
    'sql',
    [
        'IF 1=1 DELETE FROM t',
        'IF EXISTS (SELECT * INTO x FROM t) SELECT 1',
        'IF (SELECT NEXT VALUE FOR s) > 0 SELECT 1',
        'IF SELECT 1',
        'IF (1',
        'IF 1=1 ORDER BY 1',
        'WHILE 1=1 UPDATE t SET a = 1',
        'IF 1=1 SELECT 1 ELSE DROP TABLE t',
        'BEGIN TRY DELETE FROM t END TRY BEGIN CATCH SELECT 1 END CATCH',
        'BEGIN TRY SELECT 1 END TRY BEGIN CATCH DELETE FROM t END CATCH',
        'BEGIN TRY SELECT 1 END CATCH',
        'BEGIN TRY SELECT 1',
        'GOTO',
        'GOTO 1',
        'RETURN 1, 2',
        'RETURN (SELECT NEXT VALUE FOR s)',
        'finish: DELETE FROM t',
        'BEGIN ' * 20 + 'SELECT 1' + ' END' * 20,
    ],
)
def test_rejects_writes_and_malformed_control_flow(sql):
    """Writes anywhere in control flow, and control flow that is not well formed, are rejected."""
    assert _rejected(sql)


# ─── utility statements ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    'sql',
    [
        "RAISERROR('x', 0, 1)",
        "DECLARE @m NVARCHAR(10) = N'hi'\nRAISERROR(@m, 0, 1)",
        "RAISERROR('step %d done', 0, 1, 5) WITH NOWAIT\nSELECT 1",
        "RAISERROR('x', 16, 1) WITH NOWAIT, SETERROR",
        "IF NOT EXISTS (SELECT 1 FROM sys.tables) RAISERROR('no tables', 16, 1)",
        "THROW 50000, 'no rows', 1",
        "PRINT 'a'\nPRINT 'b'",
        "PRINT 'a' + CASE WHEN 1=1 THEN 'b' END\nSELECT 1",
        'DECLARE c CURSOR LOCAL FAST_FORWARD FOR SELECT name FROM sys.tables\n'
        'OPEN c\nFETCH NEXT FROM c INTO @n\nWHILE @@FETCH_STATUS = 0\n'
        'BEGIN\n  PRINT @n\n  FETCH NEXT FROM c INTO @n\nEND\nCLOSE c\nDEALLOCATE c',
        'DECLARE c INSENSITIVE SCROLL CURSOR FOR SELECT 1\nFETCH ABSOLUTE -2 FROM GLOBAL c',
        'FETCH RELATIVE @n FROM c INTO @a, @b',
        'FETCH c',
        'OPEN GLOBAL c',
        'DEALLOCATE @c',
    ],
)
def test_allows_readonly_utility_statements(sql):
    """RAISERROR, THROW, PRINT and read-only cursor statements are allowed."""
    assert _allowed(sql)


@pytest.mark.parametrize(
    'sql',
    [
        "RAISERROR('x', 16, 1) WITH LOG",
        "RAISERROR('x', 16, 1) WITH NOWAIT, LOG",
        "RAISERROR('x', 16, 1) WITH",
        "RAISERROR('x', 16, 1) x",
        "RAISERROR('x', 16)",
        "RAISERROR 50001 'x'",
        "RAISERROR('x', 16, 1",
        'RAISERROR((SELECT NEXT VALUE FOR s), 16, 1)',
        "THROW 50000, 'x'",
        'PRINT 1, 2',
        'DECLARE c CURSOR SCROLL_LOCKS FOR SELECT 1',
        'DECLARE c CURSOR FOR SELECT a FROM t FOR UPDATE',
        'DECLARE c CURSOR FOR DELETE FROM t',
        'DECLARE c SCROLL FOR SELECT 1',
        "OPEN SYMMETRIC KEY k DECRYPTION BY PASSWORD = 'p'",
        'CLOSE ALL SYMMETRIC KEYS',
        'OPEN 1',
        'FETCH ABSOLUTE x FROM c',
        'FETCH NEXT FROM 1',
        'FETCH NEXT FROM c INTO 1',
        'FETCH NEXT FROM c INTO @a,',
        'FETCH NEXT FROM c x',
        'UPDATE t SET a = 1 WHERE CURRENT OF c',
    ],
)
def test_rejects_unsafe_or_malformed_utility_statements(sql):
    """RAISERROR WITH LOG, locking cursors and anything not matching a read-only form are rejected."""
    assert _rejected(sql)


# ─── SET ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    'sql',
    [
        'SET STATISTICS IO ON\nSELECT 1',
        'SET STATISTICS TIME, IO OFF',
        'SET STATISTICS XML ON\nSET STATISTICS PROFILE OFF',
        'SET NOCOUNT, XACT_ABORT ON\nSELECT 1',
        'SET ANSI_NULLS, QUOTED_IDENTIFIER ON',
        'SET TRANSACTION ISOLATION LEVEL SNAPSHOT\nSELECT 1',
        'SET TRANSACTION ISOLATION LEVEL READ COMMITTED',
        'SET DATEFIRST 1',
        'SET DATEFIRST @d',
        'SET DATEFORMAT dmy',
        "SET DATEFORMAT 'ymd'",
        'SET LANGUAGE us_english',
        "SET LANGUAGE N'British'",
        'SET LANGUAGE [Français]',
        'SET LOCK_TIMEOUT -1',
        'SET DEADLOCK_PRIORITY LOW',
        'SET DEADLOCK_PRIORITY -5',
        'SET QUERY_GOVERNOR_COST_LIMIT 0',
        'DECLARE @i INT = 0\nSET @i += 1\nSELECT @i',
        "DECLARE @s VARCHAR(10) = ''\nSET @s += 'abc'",
        'SET @i *= 2',
        'SET @x = 1',
    ],
)
def test_allows_readonly_set_statements(sql):
    """Allowed session options, isolation levels and variable assignments are accepted."""
    assert _allowed(sql)


@pytest.mark.parametrize(
    'sql',
    [
        'SET NOEXEC ON',
        'SET IMPLICIT_TRANSACTIONS ON',
        'SET ANSI_DEFAULTS ON',
        'SET SHOWPLAN_XML ON',
        'SET FMTONLY ON',
        'SET ROWCOUNT 1',
        'SET TEXTSIZE 1',
        'SET IDENTITY_INSERT t ON',
        'SET CONTEXT_INFO 0x01',
        'SET NOCOUNT, NOEXEC ON',
        'SET NOCOUNT, ON',
        'SET NOCOUNT XACT_ABORT ON',
        'SET STATISTICS IO, NOCOUNT, TIME ON',
        'SET STATISTICS FOO ON',
        'SET TRANSACTION ISOLATION LEVEL CHAOS',
        'SET DATEFIRST x',
        'SET DATEFORMAT 1',
        'SET LANGUAGE 1',
        'SET LOCK_TIMEOUT 1 2',
        'SET DEADLOCK_PRIORITY MEDIUM',
        'SET @i += (SELECT NEXT VALUE FOR s)',
        'SELECT 1; SET NOEXEC ON',
        'DECLARE @x INT; SET SHOWPLAN_XML ON',
    ],
)
def test_rejects_unsafe_set_statements(sql):
    """Options that change later queries on a pooled connection, or are malformed, are rejected."""
    assert _rejected(sql)


# ─── clauses sqlglot cannot parse ────────────────────────────────────────────


@pytest.mark.parametrize(
    'sql',
    [
        "WITH XMLNAMESPACES ('urn:x' AS x) SELECT d.c.value('(x:a)[1]', 'int') FROM dbo.Docs d",
        "WITH XMLNAMESPACES (DEFAULT 'urn:x') SELECT 1 AS a FOR XML PATH('row')",
        "WITH XMLNAMESPACES ('urn:x' AS x), c AS (SELECT 1 AS a) SELECT * FROM c",
        'SELECT * FROM dbo.Orders OPTION (OPTIMIZE FOR (@a UNKNOWN))',
        'SELECT * FROM dbo.Orders OPTION (TABLE HINT (dbo.Orders, NOLOCK), MERGE JOIN)',
        'IF 1=1 SELECT 1 OPTION (RECOMPILE) ELSE SELECT 2',
        'SELECT * FROM dbo.Orders WITH (INDEX = IX_Orders_Date, NOLOCK)',
        "SELECT PARSE('1' AS int USING 'en-US')",
        "SELECT TRY_PARSE('2024-01-01' AS date USING @culture)",
        'SELECT * FROM dbo.T WHERE CONTAINS(Description, @term, LANGUAGE 1033)',
        "SELECT * FROM dbo.T WHERE FREETEXT(Description, 'bike', LANGUAGE N'English')",
        'SELECT * FROM ::fn_helpcollations()',
        'SELECT * FROM sys.tables t CROSS APPLY ::fn_virtualfilestats(-1, -1)',
        'SELECT * FROM CHANGETABLE(CHANGES dbo.Orders, 0) AS ct',
        'SELECT * FROM CHANGETABLE(VERSION dbo.Orders, (OrderID), (1)) AS ct',
        'SELECT * FROM dbo.T WHERE x !< 5 AND y !> 1',
        'SELECT CAST(x AS NATIONAL CHAR VARYING(10)), CAST(y AS BINARY VARYING(4)) FROM t',
        'SELECT IDENTITYCOL, ROWGUIDCOL FROM dbo.Orders',
    ],
)
def test_allows_readonly_clauses_sqlglot_cannot_parse(sql):
    """Clauses adjusted in the parsed copy, and tokenizer additions, are accepted."""
    assert _allowed(sql)


@pytest.mark.parametrize(
    'sql',
    [
        "WITH XMLNAMESPACES ('urn:x' AS x) DELETE FROM t",
        'WITH XMLNAMESPACES ((SELECT NEXT VALUE FOR s) AS x) SELECT 1',
        "WITH XMLNAMESPACES ('u' AS x), c AS (SELECT * INTO y FROM t) SELECT 1",
        'SELECT 1 OPTION (RECOMPILE) sp_who',
        'SELECT 1 OPTION ((SELECT 1))',
        'DELETE FROM t OPTION (RECOMPILE)',
        "SELECT * FROM ::OPENQUERY(ls, 'SELECT 1')",
        'SELECT * FROM t WITH (INDEX = (SELECT 1))',
        'SELECT PARSE((SELECT NEXT VALUE FOR s) AS int)',
        "SELECT * FROM t WHERE CONTAINS(d, 'x', LANGUAGE (SELECT NEXT VALUE FOR s))",
    ],
)
def test_rejects_writes_around_adjusted_clauses(sql):
    """Adjusting a clause never hides a write next to or inside it."""
    assert _rejected(sql)


def test_rewrite_only_touches_tokens_not_strings_or_comments():
    """Clause adjustments are made on tokens, so text inside strings and comments is untouched."""
    sql = "SELECT 'OPTION (x)', 1 /* WITH (INDEX = i) */ FROM t"
    assert _rewrite(sql) == sql


def test_rewrite_handles_unbalanced_parentheses():
    """An unclosed OPTION or XMLNAMESPACES group is left for sqlglot to reject."""
    assert _rewrite('SELECT 1 OPTION (RECOMPILE') == 'SELECT 1 OPTION (RECOMPILE'
    assert _rejected('SELECT 1 OPTION (RECOMPILE')
    assert _rejected("WITH XMLNAMESPACES ('u' AS x SELECT 1")
    assert _rejected('SELECT 1)')


# ─── batch structure ─────────────────────────────────────────────────────────


def test_split_batch_returns_none_for_empty_batches():
    """A batch with no statements cannot be verified."""
    assert split_batch('') is None
    assert split_batch(' ; -- nothing') is None


def test_split_batch_returns_no_pieces_for_utility_only_batches():
    """A batch of only grammar-checked statements has nothing left for the AST checks."""
    assert split_batch('SET STATISTICS IO ON') == []


def test_split_batch_rejects_too_many_statements():
    """Splitting is bounded by the number of possible statement boundaries."""
    assert split_batch('\n'.join(['PRINT 1'] * 60)) is None


@pytest.mark.parametrize('sql', ['END', 'BEGIN END', 'SELECT (BEGIN SELECT 1 END)'])
def test_split_batch_rejects_malformed_blocks(sql):
    """Unmatched, empty, or parenthesized blocks are rejected."""
    assert split_batch(sql) is None

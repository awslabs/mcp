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

"""Regression tests: the read-only checks must lex SQL the way SQL Server does.

Comment delimiters inside string literals (and quotes inside comments) must not
desynchronise the detector from the batch SQL Server actually executes.
"""

import pytest
from awslabs.mssql_mcp_server.mutable_sql_detector import (
    _strip_sql_comments_and_strings,
    check_sql_injection_risk,
    detect_mutating_keywords,
)


# ─── Comment delimiters inside string literals ─────────────────────────────────

HIDDEN_WRITE_PAYLOADS = [
    ("SELECT 'a/*' AS c; CREATE TABLE dbo.t (id INT); SELECT '*/'", 'CREATE'),
    ("SELECT 'a/*b'; INSERT INTO t VALUES (1); SELECT 'c*/d'", 'INSERT'),
    ("SELECT 'a/*b'; UPDATE t SET c = 1; SELECT 'c*/d'", 'UPDATE'),
    ("SELECT 'a/*b'; DELETE FROM t; SELECT 'c*/d'", 'DELETE'),
    ("SELECT 'a/*b'; DROP TABLE t; SELECT 'c*/d'", 'DROP'),
    ("SELECT N'a/*'; ALTER TABLE t ADD c INT; SELECT N'*/'", 'ALTER'),
    ("SELECT '--'; DELETE FROM t", 'DELETE'),
    (
        "SELECT 'a/*' AS c; EXEC sp_configure 'xp_cmdshell',1; RECONFIGURE; "
        "EXEC xp_cmdshell 'whoami'; SELECT '*/'",
        'EXEC',
    ),
]


@pytest.mark.parametrize('sql,keyword', HIDDEN_WRITE_PAYLOADS)
def test_write_hidden_behind_string_delimiters_is_detected(sql, keyword):
    """A write hidden between '/*' and '*/' string literals is visible to the gate."""
    assert keyword in detect_mutating_keywords(sql)
    assert check_sql_injection_risk(sql) != []


def test_commit_hidden_in_batch_is_detected():
    """A COMMIT hidden between string delimiters is blocked."""
    sql = "SELECT 'a/*b'; COMMIT; DROP TABLE t; SELECT 'c*/d'"
    found = detect_mutating_keywords(sql)
    assert 'COMMIT' in found
    assert 'DROP' in found


def test_set_noexec_hidden_in_batch_is_detected():
    """SET NOEXEC ON hidden between string delimiters is blocked."""
    sql = "SELECT '/*'; SET NOEXEC ON; SELECT '*/'"
    assert 'SET NOEXEC' in detect_mutating_keywords(sql)
    assert check_sql_injection_risk(sql) != []


# ─── Lexer correctness ─────────────────────────────────────────────────────────


def test_string_contents_are_neutralised():
    """Keywords and delimiters inside strings are removed from the scanned text."""
    assert _strip_sql_comments_and_strings("SELECT 'DROP /* -- ''x'''") == "SELECT ''"


def test_nested_block_comments_follow_tsql_rules():
    """T-SQL block comments nest; the comment ends only when every /* is closed."""
    stripped = _strip_sql_comments_and_strings('/* a /* b */ DROP TABLE t */ SELECT 1')
    assert 'DROP' not in stripped
    assert 'SELECT 1' in stripped
    assert check_sql_injection_risk('SELECT 1 /* outer /* inner */ outer */') == []


@pytest.mark.parametrize(
    'sql,keyword',
    [
        # A non-nesting scanner would end the comment at the first */ and read
        # the rest as a string, hiding the statement SQL Server executes.
        ("/* /* */ ' */ DROP TABLE t --'", 'DROP'),
        # '/*' overlapping the closing '*/' opens a nested comment
        ("SELECT 1 /*/*/ ' */ */ DROP TABLE t --'", 'DROP'),
        ("SELECT 1 /*/*/ ' */ */ EXEC xp_cmdshell 'whoami' --'", 'EXEC'),
    ],
)
def test_write_after_nested_comment_is_detected(sql, keyword):
    """Statements after a nested comment closes are visible to the checks."""
    assert keyword in detect_mutating_keywords(sql)


@pytest.mark.parametrize('sql', ['/*/**/ SELECT 1', '/*/*/', '/* a /* b */ DROP TABLE t'])
def test_unclosed_nested_comment_fails_closed(sql):
    """A nested comment that is never fully closed is rejected."""
    issues = check_sql_injection_risk(sql)
    assert issues and 'Unterminated' in issues[0]['message']


def test_code_after_nested_comment_is_scanned():
    """Code following a nested comment is still visible to the keyword check."""
    assert 'DROP' in detect_mutating_keywords('/* a /* b */ c */ DROP TABLE t')


def test_adjacent_block_comments_allowed():
    """Several separate (non-nested) block comments are fine."""
    sql = '/* one */ /* two */\nSELECT 1 /***/ AS x'
    assert detect_mutating_keywords(sql) == []
    assert check_sql_injection_risk(sql) == []


def test_quote_inside_comment_does_not_open_string():
    """A quote inside a comment must not swallow the following statement."""
    sql = "SELECT 1 /* ' */; DROP TABLE t; SELECT ' '"
    assert 'DROP' in detect_mutating_keywords(sql)


def test_bracket_identifier_contents_preserved():
    """Delimiters inside [identifiers] are not treated as comments."""
    sql = 'SELECT [a/*b] FROM t; DROP TABLE t; SELECT [*/]'
    assert 'DROP' in detect_mutating_keywords(sql)


def test_escaped_closing_bracket_keeps_identifier_open():
    """']]' is an escaped bracket; the identifier continues past it."""
    assert detect_mutating_keywords('SELECT [a]]b] FROM t') == []
    assert 'DROP' in detect_mutating_keywords('SELECT [a]]/*b] FROM t; DROP TABLE t')


# ─── Quotes inside delimited identifiers ───────────────────────────────────────

IDENTIFIER_QUOTE_PAYLOADS = [
    # A ' inside [..] or ".." is part of the identifier, not the start of a
    # string literal, so it must not hide the statements that follow it.
    ("SELECT 1 AS [a']; INSERT INTO t VALUES (1); SELECT 2 AS [b']", 'INSERT'),
    ("SELECT 1 AS [a']; UPDATE t SET c = 1; SELECT 2 AS [b']", 'UPDATE'),
    ("SELECT 1 AS [a']; DELETE FROM t; SELECT 2 AS [b']", 'DELETE'),
    ("SELECT 1 AS [a']; CREATE DATABASE d; SELECT 2 AS [b']", 'CREATE'),
    ("SELECT 1 AS [a']; CREATE LOGIN l WITH PASSWORD = 'p'; SELECT 2 AS [b']", 'CREATE'),
    ("SELECT 1 AS [a']; DROP TABLE t; SELECT 2 AS [b']", 'DROP'),
    (
        "SELECT 1 AS [a']; SELECT * FROM OPENROWSET(BULK 'C:\\f.txt', SINGLE_CLOB) x; "
        "SELECT 2 AS [b']",
        'OPENROWSET',
    ),
    (
        "DECLARE @t TABLE([a'] int); COMMIT; "
        'DECLARE @s varchar(max) = CONVERT(varchar(max), 0x53454c45435420313b); '
        "EXEC(@s); BEGIN TRAN; SELECT 2 AS [b']",
        'COMMIT',
    ),
    ('DECLARE @t TABLE("a\'" int); COMMIT; DROP TABLE t; SELECT 2 AS "b\'"', 'DROP'),
]


@pytest.mark.parametrize('sql,keyword', IDENTIFIER_QUOTE_PAYLOADS)
def test_quote_inside_identifier_cannot_hide_write(sql, keyword):
    """A quote inside a bracketed or double-quoted identifier does not open a string."""
    assert keyword in detect_mutating_keywords(sql)
    assert check_sql_injection_risk(sql) != []


def test_hex_encoded_dynamic_sql_after_identifier_quote_is_blocked():
    """Dynamic SQL built from a hex literal is still caught as EXEC(...)."""
    sql = (
        "DECLARE @t TABLE([a'] int); "
        'DECLARE @s varchar(max) = CONVERT(varchar(max), 0x53454c45435420313b); '
        "EXEC(@s); SELECT 2 AS [b']"
    )
    assert 'EXEC' in detect_mutating_keywords(sql)
    assert check_sql_injection_risk(sql) != []


@pytest.mark.parametrize(
    'sql',
    [
        "SELECT [O'Brien] FROM [dbo].[Customers]",
        "SELECT 1 AS [a'], 2 AS [it''s]",
        'SELECT 1 AS "a\'b" FROM t',
    ],
)
def test_quote_inside_identifier_allowed_in_plain_read(sql):
    """Identifiers that contain quotes are allowed in ordinary reads."""
    assert detect_mutating_keywords(sql) == []
    assert check_sql_injection_risk(sql) == []


# ─── Line comment markers and line endings ─────────────────────────────────────

LINE_COMMENT_PAYLOADS = [
    # A -- inside a string literal is data, not the start of a comment.
    ("SELECT '--' AS x; UPDATE t SET c = 1; COMMIT", 'UPDATE'),
    ("SELECT '--' AS x; DELETE FROM t; COMMIT", 'DELETE'),
    ("SELECT '--' AS x; CREATE TABLE t2 (id INT); COMMIT", 'CREATE'),
    ("SELECT '--' AS x; DROP TABLE t; COMMIT", 'DROP'),
    ("SELECT '--' AS x; GRANT SELECT ON t TO public; COMMIT", 'GRANT'),
    # SQL Server ends a -- comment on a bare CR, so the next line still runs.
    ('SELECT 1 -- note\rDROP TABLE t', 'DROP'),
    ('SELECT 1\r-- note\rINSERT INTO t VALUES (1)\rCOMMIT', 'INSERT'),
    ('-- note\rUPDATE t SET c = 1; COMMIT', 'UPDATE'),
    ('SELECT 1 -- note\r\nDELETE FROM t', 'DELETE'),
    # A batch that opens with a CR-ended comment line must not hide the rest.
    ('-- x\rDROP TABLE t', 'DROP'),
    ('-- x\rCOMMIT', 'COMMIT'),
    ("-- x\rEXEC xp_cmdshell 'whoami'", 'EXEC'),
]


@pytest.mark.parametrize('sql,keyword', LINE_COMMENT_PAYLOADS)
def test_line_comment_cannot_hide_write(sql, keyword):
    """Neither a -- inside a string nor a CR line ending can hide a write."""
    assert keyword in detect_mutating_keywords(sql)
    if ';' in sql:
        assert check_sql_injection_risk(sql) != []


def test_bare_carriage_return_ends_line_comment():
    """The scanner ends a -- comment on CR alone, the same way SQL Server does."""
    stripped = _strip_sql_comments_and_strings('SELECT 1 -- note\rDROP TABLE t')
    assert 'DROP TABLE t' in stripped
    assert 'note' not in stripped


def test_comment_only_lines_with_cr_endings_allowed_in_plain_read():
    """Comment lines ended by CR or CRLF do not block an ordinary read."""
    for sql in ('-- note\rSELECT 1', '-- note\r\nSELECT 1', '/* a */\rSELECT 1'):
        assert detect_mutating_keywords(sql) == []
        assert check_sql_injection_risk(sql) == []


# ─── Server-level escalation hidden in a batch ─────────────────────────────────

ESCALATION_PAYLOADS = [
    "SELECT 'a/*' AS c; ALTER SERVER ROLE sysadmin ADD MEMBER ro_user; SELECT '*/'",
    "SELECT [a']; EXEC sp_addsrvrolemember 'ro_user', 'sysadmin'; SELECT [b']",
    "SELECT '--' AS x; EXEC sp_configure 'show advanced options', 1; RECONFIGURE; "
    "EXEC sp_configure 'xp_cmdshell', 1; RECONFIGURE; EXEC xp_cmdshell 'whoami'",
    "SELECT 1 -- x\rEXEC xp_cmdshell 'whoami'",
]


@pytest.mark.parametrize('sql', ESCALATION_PAYLOADS)
def test_hidden_server_escalation_is_blocked(sql):
    """Changes to the sysadmin role and xp_cmdshell cannot be hidden in a read."""
    assert detect_mutating_keywords(sql) != []
    assert check_sql_injection_risk(sql) != []


@pytest.mark.parametrize('sql', ['', '   ', '(SELECT 1)', '@x'])
def test_no_implicit_procedure_for_empty_or_non_identifier_start(sql):
    """Empty batches and batches starting with punctuation are not procedure calls."""
    assert 'IMPLICIT PROCEDURE CALL' not in detect_mutating_keywords(sql)


def test_unterminated_comment_consumes_rest():
    """An unterminated comment is rejected by SQL Server; nothing after it runs."""
    assert _strip_sql_comments_and_strings('SELECT 1 /* DROP TABLE t').strip() == 'SELECT 1'


@pytest.mark.parametrize(
    'sql',
    [
        "'; DROP TABLE users; --",
        'SELECT 1 /* DROP TABLE t',
        "SELECT 'unterminated",
        'SELECT [unterminated FROM t',
        'SELECT "unterminated FROM t',
    ],
)
def test_unterminated_construct_fails_closed(sql):
    """Unterminated strings, identifiers and comments are rejected, not silently allowed."""
    issues = check_sql_injection_risk(sql)
    assert issues and 'Unterminated' in issues[0]['message']


def test_dash_dash_inside_string_cannot_hide_write():
    """A '--' inside a string literal must not hide the statement that follows."""
    assert 'DELETE' in detect_mutating_keywords("WITH x AS (SELECT '--') DELETE FROM t")


@pytest.mark.parametrize(
    'sql',
    [
        '  SELECT   /* comment */  *\n        FROM     t -- another comment   ',
        ' SELECT 1 -- trailing',
        '\tSELECT 1 -- trailing',
    ],
)
def test_indented_trailing_comment_flagged(sql):
    """Leading whitespace does not exempt a line from the inline-comment rule."""
    issues = check_sql_injection_risk(sql)
    assert issues and 'Inline comments' in issues[0]['message']


def test_indented_standalone_comment_allowed():
    """An indented line that is only a comment is still a standalone comment."""
    assert check_sql_injection_risk('SELECT 1\n    -- note\nFROM t') == []


def test_cr_separated_standalone_comment_not_inline():
    """Lines are split on a bare CR, matching how the scanner ends -- comments."""
    assert check_sql_injection_risk('SELECT 1\r-- note\rFROM t') == []


def test_legitimate_strings_with_delimiters_allowed():
    """Plain reads that merely contain delimiter characters in data are allowed."""
    sql = "SELECT * FROM t WHERE path LIKE '/*%' OR note = 'a -- b'"
    assert detect_mutating_keywords(sql) == []
    assert check_sql_injection_risk(sql) == []


def test_inline_comment_inside_string_not_flagged():
    """'--' inside a string after code is not an inline comment."""
    assert check_sql_injection_risk("SELECT 'a--b' FROM t") == []


def test_inline_comment_after_code_flagged():
    """A real inline comment after code is still rejected."""
    issues = check_sql_injection_risk('SELECT 1 -- trailing')
    assert issues and 'Inline comments' in issues[0]['message']


# ─── Implicit procedure call guard ─────────────────────────────────────────────


@pytest.mark.parametrize('sql', ['[dbo].[proc]', '[proc] 1', '"proc"', '#tmp_proc', '##g_proc'])
def test_delimited_or_temp_procedure_name_is_implicit_call(sql):
    """Bracketed, quoted and temporary procedure names are flagged."""
    assert 'IMPLICIT PROCEDURE CALL' in detect_mutating_keywords(sql)


# ─── SET options that survive rollback ─────────────────────────────────────────


@pytest.mark.parametrize(
    'sql',
    [
        'SET DATEFORMAT dmy',
        'SET LANGUAGE us_english',
        'SET DATEFIRST 1',
        'SET ANSI_NULLS OFF',
        'SET QUOTED_IDENTIFIER OFF',
        'SET XACT_ABORT ON',
        'SET LOCK_TIMEOUT 0',
        'SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED',
        'SET SHOWPLAN_ALL ON',
    ],
)
def test_session_state_set_option_blocked_in_readonly(sql):
    """Non-transactional SET options persist on the pooled connection and are blocked."""
    assert any(k.startswith('SET ') for k in detect_mutating_keywords(sql))


@pytest.mark.parametrize(
    'sql',
    [
        'SET @x = 1',
        'SET NOCOUNT ON',
        'SET STATISTICS IO ON',
        'SET STATISTICS TIME OFF',
        "SELECT 'SET LANGUAGE x'",
        'SELECT [set language] FROM t',
        'SELECT "set dateformat" FROM t',
        'SELECT offset_col, reset_flag FROM t ORDER BY 1 OFFSET 0 ROWS',
    ],
)
def test_benign_set_allowed_in_readonly(sql):
    """Variable assignment and output-only options remain allowed."""
    assert detect_mutating_keywords(sql) == []


@pytest.mark.parametrize(
    'sql', ['SET STATISTICS XML ON', 'SET STATISTICS PROFILE ON', 'SET STATISTICS IO, XML ON']
)
def test_persistent_statistics_options_blocked(sql):
    """SET STATISTICS XML / PROFILE persist on the pooled connection and are blocked."""
    assert 'SET STATISTICS' in detect_mutating_keywords(sql)


# ─── Control characters as token separators ────────────────────────────────────


@pytest.mark.parametrize(
    'sql,keyword',
    [
        ('SET\x01LANGUAGE us_english', 'SET LANGUAGE'),
        ('SET\x01NOEXEC ON', 'SET NOEXEC'),
        ('SET\x1bCONTEXT_INFO 0x01', 'SET CONTEXT_INFO'),
        ('SELECT NEXT\x01VALUE\x01FOR dbo.seq', 'NEXT VALUE FOR'),
        ('SELECT * INTO\x01dbo.t2 FROM t', 'SELECT INTO'),
        ('SELECT 1; BULK\x02INSERT t FROM x', 'BULK INSERT'),
    ],
)
def test_control_character_separator_cannot_hide_keyword(sql, keyword):
    """Control characters outside strings are treated as whitespace."""
    assert keyword in detect_mutating_keywords(sql)


def test_control_characters_inside_strings_untouched():
    """Control characters inside a string literal do not affect a plain read."""
    sql = "SELECT 'a\x01b' AS c FROM t\tWHERE x = 1"
    assert detect_mutating_keywords(sql) == []
    assert check_sql_injection_risk(sql) == []


# ─── Keyword directly after a number ───────────────────────────────────────────


@pytest.mark.parametrize(
    'sql,keyword',
    [
        ('SELECT 1DROP TABLE t', 'DROP'),
        ('SELECT 1COMMIT', 'COMMIT'),
        ('SELECT 0DELETE FROM t', 'DELETE'),
        ('SELECT 1.0DROP TABLE t', 'DROP'),
        ('SELECT 1SET LANGUAGE us_english', 'SET LANGUAGE'),
        ('SELECT 1NEXT VALUE FOR dbo.seq', 'NEXT VALUE FOR'),
    ],
)
def test_keyword_after_number_detected(sql, keyword):
    """A keyword directly after a numeric literal is still a keyword."""
    assert keyword in detect_mutating_keywords(sql)


@pytest.mark.parametrize('sql', ["SELECT 1WAITFOR DELAY '0:0:5'", 'SELECT 1sp_who'])
def test_suspicious_pattern_after_number_detected(sql):
    """Injection patterns are not hidden by a preceding digit either."""
    assert check_sql_injection_risk(sql) != []


@pytest.mark.parametrize(
    'sql', ['SELECT updated_at, deleted FROM t', 'SELECT @drop, #exec FROM t']
)
def test_keyword_inside_identifier_not_flagged(sql):
    """Keywords that are part of a longer identifier or variable are not flagged."""
    assert detect_mutating_keywords(sql) == []


# Built with chr() so the source file stays plain ASCII.
_UNICODE_SEPARATORS = [chr(c) for c in (0x00, 0x1F, 0xA0, 0x2002, 0x2028, 0x3000, 0x200B, 0xFEFF)]


@pytest.mark.parametrize('sep', _UNICODE_SEPARATORS)
@pytest.mark.parametrize(
    'template,keyword',
    [
        ('SET{0}LANGUAGE us_english', 'SET LANGUAGE'),
        ('SELECT NEXT{0}VALUE{0}FOR dbo.seq', 'NEXT VALUE FOR'),
        ('SELECT 1; BULK{0}INSERT t FROM x', 'BULK INSERT'),
        ('SELECT 1{0}DROP TABLE t', 'DROP'),
    ],
)
def test_unicode_and_nul_separators_cannot_hide_keyword(template, keyword, sep):
    """SQL Server separates tokens on NUL and Unicode spaces such as U+200B (verified)."""
    assert keyword in detect_mutating_keywords(template.format(sep))


# ─── Line comment endings (verified against SQL Server 2022) ───────────────────


@pytest.mark.parametrize(
    'sql',
    [
        "-- x\r'\nDROP TABLE t\n--'",
        "SELECT 1\n-- x\rSELECT '\nDROP TABLE t\n--'",
    ],
)
def test_bare_cr_ends_comment_before_quote(sql):
    """A bare CR ends the comment, so the quote after it opens a string, as on SQL Server."""
    assert 'DROP' not in detect_mutating_keywords(sql)
    assert "''" in _strip_sql_comments_and_strings(sql)


@pytest.mark.parametrize('ch', ['\x0b', '\x0c', '\x85', '\u2028', '\u2029', '\x1c'])
def test_other_line_breaks_do_not_end_line_comment(ch):
    """SQL Server keeps a -- comment running past VT, FF, NEL, U+2028 etc. The scanner does too."""
    sql = f'SELECT 1\n-- c{ch}DROP TABLE t'
    assert detect_mutating_keywords(sql) == []
    assert check_sql_injection_risk(sql) == []


def test_detect_mutating_keywords_fails_closed_on_unterminated():
    """detect_mutating_keywords on its own reports input it cannot analyse."""
    assert 'UNTERMINATED' in detect_mutating_keywords("SELECT 'x; DROP TABLE t")

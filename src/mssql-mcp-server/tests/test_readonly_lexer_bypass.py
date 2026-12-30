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
    check_sql_injection_risk,
    detect_mutating_keywords,
    has_placeholder_in_literal_or_comment,
    scan_sql,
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
    assert scan_sql("SELECT 'DROP /* -- ''x'''").stripped == "SELECT ''"


def test_nested_block_comments_follow_tsql_rules():
    """T-SQL block comments nest; the comment ends only when every /* is closed."""
    stripped = scan_sql('/* a /* b */ DROP TABLE t */ SELECT 1').stripped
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
    stripped = scan_sql('SELECT 1 -- note\rDROP TABLE t').stripped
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
    + "EXEC sp_configure 'xp_cmdshell', 1; RECONFIGURE; EXEC xp_cmdshell 'whoami'",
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
    assert scan_sql('SELECT 1 /* DROP TABLE t').stripped.strip() == 'SELECT 1'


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
    assert "''" in scan_sql(sql).stripped


@pytest.mark.parametrize('ch', ['\x0b', '\x0c', '\x85', '\u2028', '\u2029', '\x1c'])
def test_other_line_breaks_do_not_end_line_comment(ch):
    """SQL Server keeps a -- comment running past VT, FF, NEL, U+2028 etc. The scanner does too."""
    sql = f'SELECT 1\n-- c{ch}DROP TABLE t'
    assert detect_mutating_keywords(sql) == []
    assert check_sql_injection_risk(sql) == []


def test_detect_mutating_keywords_fails_closed_on_unterminated():
    """detect_mutating_keywords on its own reports input it cannot analyse."""
    assert 'UNTERMINATED' in detect_mutating_keywords("SELECT 'x; DROP TABLE t")


# ─── Round 2 review: numeric literals of every form end before a keyword ───────


@pytest.mark.parametrize(
    'sql,keyword',
    [
        ('SELECT 0xSET NOEXEC ON', 'SET NOEXEC'),
        ('SELECT 0xSET IMPLICIT_TRANSACTIONS OFF', 'SET IMPLICIT_TRANSACTIONS'),
        ('SELECT 0xKILL 53', 'KILL'),
        ('SELECT 0xUSE master', 'USE'),
        ('SELECT 1eDELETE FROM t', 'DELETE'),
        ('SELECT 1eCOMMIT', 'COMMIT'),
        ('SELECT 1e+DROP TABLE t', 'DROP'),
        ('SELECT 1e5DROP TABLE t', 'DROP'),
        ('SELECT 1.5eDROP TABLE t', 'DROP'),
        ('SELECT .5DROP TABLE t', 'DROP'),
        ('SELECT $1DROP TABLE t', 'DROP'),
        ('SELECT 0x1FKILL 53', 'KILL'),  # not 0x1FDROP: D is a hex digit, K is not
    ],
)
def test_keyword_after_any_numeric_literal_detected(sql, keyword):
    """Hex, float, exponent and money literals end before a keyword (verified on SQL Server 2022)."""
    assert keyword in detect_mutating_keywords(sql)


def test_waitfor_after_hex_literal_detected():
    """Injection patterns see the keyword after a hex literal too."""
    assert check_sql_injection_risk("SELECT 0xWAITFOR DELAY '01:00:00'") != []


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT 0xDE FROM t',  # hex digits that spell part of DELETE stay one literal
        'SELECT col1update, t2delete, v3merge FROM t',
        'SELECT 1e5 AS big, .5 AS half, $1.25 AS price, 0x1F AS hex',
    ],
)
def test_numeric_literals_and_digit_identifiers_not_flagged(sql):
    """Numbers and identifiers that contain digits are not mistaken for keywords."""
    assert detect_mutating_keywords(sql) == []
    assert check_sql_injection_risk(sql) == []


# ─── Round 2 review: comma-separated SET option lists ──────────────────────────


@pytest.mark.parametrize(
    'sql,option',
    [
        ('SET NOCOUNT, NOEXEC ON', 'SET NOEXEC'),
        ('SET NOCOUNT, IMPLICIT_TRANSACTIONS OFF', 'SET IMPLICIT_TRANSACTIONS'),
        ('SET NOCOUNT,FMTONLY ON', 'SET FMTONLY'),
        ('SET NOCOUNT, ANSI_NULLS OFF', 'SET ANSI_NULLS'),
        ('SET STATISTICS IO, XML ON', 'SET STATISTICS'),
    ],
)
def test_every_option_in_set_list_checked(sql, option):
    """Options after the first in a SET list are checked too."""
    assert option in detect_mutating_keywords(sql)


@pytest.mark.parametrize(
    'sql', ['SET STATISTICS IO, TIME ON', 'SET STATISTICS TIME, IO OFF', 'SET NOCOUNT ON']
)
def test_allowed_set_lists_pass(sql):
    """SET STATISTICS IO, TIME is the common form and stays allowed."""
    assert detect_mutating_keywords(sql) == []


# ─── Round 2 review: SELECT INTO without whitespace ────────────────────────────


@pytest.mark.parametrize('sql', ['SELECT * INTO[t2] FROM t', 'SELECT * INTO"t2" FROM t'])
def test_select_into_without_space_detected(sql):
    """INTO directly followed by a delimited name still creates a table."""
    assert 'SELECT INTO' in detect_mutating_keywords(sql)


# ─── Round 2 review: keywords inside delimited identifiers ─────────────────────


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT [Phase1Use] FROM t',
        'SELECT [Q1Update] FROM t',
        'SELECT [Step2Delete] FROM t',
        'SELECT [V2Merge] FROM t',
        'SELECT [drop] FROM [dbo].[delete]',
    ],
)
def test_keyword_inside_delimited_identifier_not_flagged(sql):
    """Delimited identifier contents are names and never run."""
    assert detect_mutating_keywords(sql) == []


# ─── Round 2 review: -- inside a block comment is not an inline comment ────────


@pytest.mark.parametrize(
    'sql',
    [
        '/*\n  header -- note\n*/\nSELECT 1',
        'SELECT 1\n/* a\n   b -- c */',
        '/* x */ -- standalone after a block comment\nSELECT 1',
    ],
)
def test_dash_dash_inside_block_comment_allowed(sql):
    """Only a real -- comment after code counts as inline."""
    assert check_sql_injection_risk(sql) == []


@pytest.mark.parametrize(
    'sql', ['SELECT 1 /* c */ -- trailing', "SELECT 'a\nb' -- trailing", 'SELECT [a] -- trailing']
)
def test_real_inline_comment_still_flagged(sql):
    """A -- comment after code on the same line is still rejected."""
    issues = check_sql_injection_risk(sql)
    assert issues and 'Inline comments' in issues[0]['message']


# ─── Round 2 review: session state that persists (verified on SQL Server 2022) ─


@pytest.mark.parametrize(
    'sql,keyword',
    [
        ("SELECT 1\nSETUSER 'guest'", 'SETUSER'),
        ("OPEN SYMMETRIC KEY k DECRYPTION BY PASSWORD = N'x'", 'OPEN SYMMETRIC KEY'),
        ("OPEN MASTER KEY DECRYPTION BY PASSWORD = N'x'", 'OPEN MASTER KEY'),
        ('DECLARE c CURSOR GLOBAL FOR SELECT 1', 'GLOBAL CURSOR'),
        ('DECLARE c CURSOR FOR SELECT 1', 'CURSOR WITHOUT LOCAL'),
        ('DECLARE c CURSOR FAST_FORWARD FOR SELECT 1', 'CURSOR WITHOUT LOCAL'),
        ('OPEN GLOBAL c', 'GLOBAL CURSOR'),
    ],
)
def test_persistent_session_state_blocked(sql, keyword):
    """Impersonation, open keys and global cursors outlive the rollback."""
    assert keyword in detect_mutating_keywords(sql)


@pytest.mark.parametrize(
    'sql',
    [
        'DECLARE c CURSOR LOCAL FOR SELECT 1\nOPEN c\nFETCH NEXT FROM c\nCLOSE c\nDEALLOCATE c',
        'DECLARE c CURSOR LOCAL FAST_FORWARD FOR SELECT 1',
        'SELECT global_id, local_id FROM t',
    ],
)
def test_local_cursor_allowed(sql):
    """A LOCAL cursor ends with the batch and stays allowed."""
    assert detect_mutating_keywords(sql) == []


# ─── Round 2 review: placeholders and the quote-based patterns ─────────────────


@pytest.mark.parametrize(
    'template',
    [
        "SELECT '%s'",
        'SELECT 1\n-- %s',
        'SELECT 1 /* %s */',
        'SELECT [%s] FROM t',
        "SELECT '%(name)s'",
        # pymssql substitutes the %s in %%s (it has no %% escape), so this is
        # still a placeholder inside a literal.
        "SELECT * FROM t WHERE a LIKE '%%s' AND b = %s",
    ],
)
def test_placeholder_inside_literal_or_comment_detected(template):
    """A placeholder pymssql would substitute inside a literal or comment is detected."""
    assert has_placeholder_in_literal_or_comment(template)


@pytest.mark.parametrize(
    'template',
    [
        'SELECT a FROM t WHERE n = %s',
        "SELECT a FROM t WHERE c LIKE '%' + %s + '%'",
        "SELECT '100%%' AS pct, %s AS v",
    ],
)
def test_placeholder_outside_literals_allowed(template):
    """Placeholders in code and literal percent signs are fine."""
    assert not has_placeholder_in_literal_or_comment(template)


def test_union_with_parameters_checked_on_template():
    """Quote-based patterns run on the template, so a parameterised UNION is allowed."""
    template = 'SELECT a FROM t WHERE n = %s UNION SELECT a FROM u WHERE n = %s'
    rendered = "SELECT a FROM t WHERE n = N'x' UNION SELECT a FROM u WHERE n = N'y'"
    assert check_sql_injection_risk(rendered, template=template) == []
    assert check_sql_injection_risk(rendered) != []  # without the template it looks like injection


def test_issue_messages_do_not_contain_sql():
    """Rejection messages are logged, so they must not echo the (rendered) SQL."""
    marker = 'zz-unique-marker-value'
    for sql in [
        f"SELECT '{marker}' -- x",
        f"SELECT '{marker}",
        f"SELECT '{marker}'; WAITFOR DELAY '0:0:1'",
    ]:
        issues = check_sql_injection_risk(sql)
        assert issues and all(marker not in i['message'] for i in issues)


def test_scan_result_can_be_shared():
    """Both checks accept a precomputed scan and give the same answers."""
    sql = 'SELECT 1DROP TABLE t'
    scan = scan_sql(sql)
    assert detect_mutating_keywords(sql, scan=scan) == detect_mutating_keywords(sql)
    assert check_sql_injection_risk(sql, scan=scan) == check_sql_injection_risk(sql)


# ─── Independent review: cursor declarations are checked one by one ────────────


@pytest.mark.parametrize(
    'sql',
    [
        # A cursor variable, then a column alias named "local", then a GLOBAL cursor.
        'DECLARE @v CURSOR\nSELECT 1 AS local\nDECLARE g CURSOR FOR SELECT name FROM sys.objects\nOPEN g',
        'DECLARE a CURSOR LOCAL FOR SELECT 1\nDECLARE b CURSOR FOR SELECT 2',
        'DECLARE c INSENSITIVE SCROLL CURSOR FOR SELECT 1',  # ISO form cannot be LOCAL
        'DECLARE c CURSOR LOCAL GLOBAL FOR SELECT 1',
        'DECLARE c CURSOR /* LOCAL */ FOR SELECT 1',
    ],
)
def test_every_named_cursor_must_be_local(sql):
    """One LOCAL declaration (or the word local elsewhere) cannot vouch for another cursor."""
    found = detect_mutating_keywords(sql)
    assert 'CURSOR WITHOUT LOCAL' in found or 'GLOBAL CURSOR' in found


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT 1 AS global, 2 AS local',
        'DECLARE @c CURSOR\nSET @c = CURSOR FOR SELECT 1\nOPEN @c',
        'DECLARE @c AS CURSOR\nSET @c = CURSOR FAST_FORWARD FOR SELECT 1',
        "SELECT CURSOR_STATUS('local', 'c') AS s",
    ],
)
def test_cursor_variables_and_words_not_flagged(sql):
    """Cursor variables are always local, and global/local as plain words are fine."""
    assert detect_mutating_keywords(sql) == []


# ─── Independent review: money literals have no exponent ───────────────────────


@pytest.mark.parametrize('symbol', ['$', chr(0x20AC), chr(0x00A3), chr(0x00A5)])
@pytest.mark.parametrize('sign', ['', '-', '+'])
def test_money_literal_does_not_swallow_comment(symbol, sign):
    """SQL Server reads $1e--x as $1, alias e and a -- comment, so the next line runs (verified)."""
    sql = f"SELECT {symbol}{sign}1e--'\nDROP TABLE t --'"
    assert 'DROP' in detect_mutating_keywords(sql)


def test_float_exponent_sign_still_read():
    """For a float, the exponent sign is read (verified: 1e--x is 1e- then -x)."""
    assert scan_sql('SELECT 1e--x').stripped.startswith('SELECT 1e- ')


# ─── Independent review: other implicit procedure call forms ───────────────────


@pytest.mark.parametrize('sql', ['..myproc', '.dbo.myproc 1', 'try', 'catch 1'])
def test_more_implicit_procedure_call_forms(sql):
    """Empty leading name parts and the non-reserved TRY/CATCH run a procedure (verified)."""
    assert 'IMPLICIT PROCEDURE CALL' in detect_mutating_keywords(sql)


def test_begin_try_block_still_allowed():
    """A real TRY/CATCH block starts with BEGIN and is unaffected."""
    sql = 'BEGIN TRY\n  SELECT 1 AS one\nEND TRY\nBEGIN CATCH\n  SELECT ERROR_MESSAGE() AS m\nEND CATCH'
    assert detect_mutating_keywords(sql) == []


# ─── Independent review: identifier contents and the statement patterns ───────


@pytest.mark.parametrize(
    'sql', ['SELECT 1 AS [a;b]', 'SELECT [waitfor] FROM t', 'SELECT [set context_info] FROM t']
)
def test_statement_patterns_ignore_identifier_contents(sql):
    """A ';' or keyword inside a delimited identifier is part of a name."""
    assert check_sql_injection_risk(sql) == []


def test_procedure_patterns_still_see_bracketed_names():
    """[xp_cmdshell] is still caught, including in write mode where EXEC is allowed."""
    assert check_sql_injection_risk("EXEC [master]..[xp_cmdshell] 'whoami'") != []


# ─── Second independent review ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    'sql,keyword',
    [
        # A user ROLLBACK ends the driver's transaction, so later statements commit.
        ('SELECT 1\nROLLBACK TRANSACTION\nRECEIVE TOP (100) message_body FROM dbo.q', 'ROLLBACK'),
        ('IF 1=1 ROLLBACK\nSELECT 1', 'ROLLBACK'),
        ('ROLLBACK', 'ROLLBACK'),
        ('SELECT 1\nRECEIVE TOP (1) * FROM q', 'RECEIVE'),
        ('SELECT 1\nSEND ON CONVERSATION @h (0x01)', 'SEND ON CONVERSATION'),
        ('SELECT 1\nMOVE CONVERSATION @h TO @g', 'MOVE CONVERSATION'),
        ('SELECT 1\nGET CONVERSATION GROUP @g FROM q', 'GET CONVERSATION GROUP'),
        ('BEGIN DISTRIBUTED TRAN', 'BEGIN DISTRIBUTED'),
        ('SELECT 1 AS a INTO ..t', 'SELECT INTO'),
        ('SELECT 1 AS a INTO .dbo.t', 'SELECT INTO'),
        ('IF 1=1 ROLLBACK\nSELECT * INTO ..copy_of_t FROM dbo.t', 'SELECT INTO'),
        ('DECLARE c@x CURSOR FOR SELECT 1', 'CURSOR WITHOUT LOCAL'),
        ('DECLARE c@x CURSOR GLOBAL FOR SELECT 1', 'GLOBAL CURSOR'),
        ('FETCH NEXT FROM GLOBAL c', 'GLOBAL CURSOR'),
        ('SELECT ' + chr(0x20AC) + 'DROP TABLE t', 'DROP'),  # a bare currency symbol is money 0
    ],
)
def test_second_review_bypasses_blocked(sql, keyword):
    """Each of these ran a write or left state behind on SQL Server 2022."""
    assert keyword in detect_mutating_keywords(sql)


@pytest.mark.parametrize('sql', ['select$x', 'IF#x', 'set$x', chr(0x017F) + 'elect', 'ROLLBACK$x'])
def test_first_token_is_matched_as_a_whole_identifier(sql):
    """select$x, IF#x and a long-s 'select' are procedure names (verified on SQL Server 2022)."""
    assert 'IMPLICIT PROCEDURE CALL' in detect_mutating_keywords(sql)


@pytest.mark.parametrize(
    'template',
    [
        "SELECT '%s' AS v, 10 %(/*)*/3)s",  # comment removal would create a %( )s
        "SELECT '%s', %(/*)*/)s",
        'SELECT %([%s])s',
        'SELECT %(name)s',
    ],
)
def test_placeholder_counts_cannot_be_balanced(template):
    """Named placeholders are rejected, so they cannot hide a %s inside a literal."""
    assert has_placeholder_in_literal_or_comment(template)


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT * FROM global',
        'SELECT * FROM dbo.global WHERE x = 1',
        'DECLARE @c CURSOR\nSET @c = CURSOR FOR SELECT 1',
        'SELECT a FROM t ORDER BY a OFFSET 0 ROWS FETCH NEXT 10 ROWS ONLY',
    ],
)
def test_second_review_false_positives_avoided(sql):
    """A table called global and OFFSET/FETCH paging are ordinary reads."""
    assert detect_mutating_keywords(sql) == []


# ─── Round 3 review ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    'sql',
    [
        'SET [NOEXEC] ON',
        'SET "NOEXEC" ON',
        'SET NOCOUNT,[NOEXEC] ON',
        'SET NOCOUNT,"NOEXEC" ON',
        'SET(NOEXEC) ON',
    ],
)
def test_delimited_set_option_refused(sql):
    """An option that is not a plain word is refused rather than blanked past the allowlist."""
    assert any(m.startswith('SET ') for m in detect_mutating_keywords(sql))


@pytest.mark.parametrize(
    'sql',
    [
        'SET NOCOUNT ON',
        'SET NOCOUNT, NOCOUNT ON',
        'SET STATISTICS IO, TIME ON',
        'SET @x = 1',
        'SET @x += 1',
        'DECLARE @c CURSOR\nSET @c = CURSOR LOCAL FOR SELECT 1',
        'SELECT [set] FROM t',
        "SELECT 'set [x] on' AS s",
        'SELECT a FROM t ORDER BY a OFFSET 0 ROWS',
    ],
)
def test_ordinary_set_forms_still_allowed(sql):
    """The stricter SET capture does not reject plain options, variables or the word set."""
    assert detect_mutating_keywords(sql) == []


@pytest.mark.parametrize(
    'sql',
    [
        "RAISERROR('x', 10, 1) WITH NOWAIT, LOG",
        "SELECT 1\nRAISERROR('x', 10, 1) WITH SETERROR,LOG",
    ],
)
def test_raiserror_with_log_after_other_options_detected(sql):
    """WITH takes an option list in any order, so LOG need not follow WITH directly."""
    assert check_sql_injection_risk(sql) != []


def test_raiserror_without_log_allowed():
    """RAISERROR WITH NOWAIT writes nothing to the error log."""
    assert check_sql_injection_risk("RAISERROR('x', 10, 1) WITH NOWAIT") == []


@pytest.mark.parametrize(
    'sql,keyword',
    [
        ('SELECT $DELETE FROM dbo.t SELECT $COMMIT', 'DELETE'),
        ('SELECT $SET LANGUAGE x', 'SET LANGUAGE'),
        ('SELECT * $INTO t2 FROM t', 'SELECT INTO'),
    ],
)
def test_keyword_after_leading_dollar_detected(sql, keyword):
    """A ``$`` that starts a token is not an identifier character, so the keyword after it counts."""
    assert keyword in detect_mutating_keywords(sql)


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT col$drop FROM t',
        'SELECT $IDENTITY, t.$ROWGUID FROM t',
        'SELECT a$exec FROM t',
        'SELECT $1.50 AS price',
    ],
)
def test_dollar_inside_identifier_not_flagged(sql):
    """``$`` inside a regular identifier, a pseudocolumn or money does not start a keyword."""
    assert detect_mutating_keywords(sql) == []
    assert check_sql_injection_risk(sql) == []


def test_many_cursor_tokens_scan_in_linear_time():
    """A batch with thousands of CURSOR tokens and no FOR must not stall the event loop."""
    import time

    sql = 'SELECT 1 ' + 'CURSOR ' * 4000
    start = time.perf_counter()
    assert 'CURSOR WITHOUT LOCAL' in detect_mutating_keywords(sql)
    assert time.perf_counter() - start < 1.0


def test_many_fetch_tokens_scan_in_linear_time():
    """The bounded FETCH orientation list keeps the GLOBAL reference check linear."""
    import time

    sql = 'SELECT 1 ' + 'FETCH NEXT ' * 4000
    start = time.perf_counter()
    detect_mutating_keywords(sql)
    assert time.perf_counter() - start < 1.0


@pytest.mark.parametrize(
    'template',
    [
        "SELECT * FROM t WHERE phone LIKE '%(555)%' AND id = %s",
        'SELECT a %(b+1) FROM t WHERE id = %s',
    ],
)
def test_percent_paren_in_text_is_not_a_named_placeholder(template):
    """Only pymssql's ``%(name)s`` form is a named placeholder."""
    assert has_placeholder_in_literal_or_comment(template) is False


@pytest.mark.parametrize(
    'template,rendered',
    [
        ('SELECT a FROM t WHERE (c = %s OR %s = 1)', "SELECT a FROM t WHERE (c = N'x' OR 1 = 1)"),
        ('SELECT a FROM t WHERE (%s = 0 OR c = %s)', "SELECT a FROM t WHERE (0 = 0 OR c = N'x')"),
    ],
)
def test_optional_filter_idiom_allowed(template, rendered):
    """A tautology that only appears after substitution is the caller's idiom, not injection."""
    assert check_sql_injection_risk(rendered, template=template) == []


def test_typed_tautology_still_rejected():
    """A tautology the caller typed is still rejected, with or without parameters."""
    assert check_sql_injection_risk('SELECT a FROM t WHERE c = 1 OR 1 = 1') != []
    template = 'SELECT a FROM t WHERE c = %s OR 1 = 1'
    assert (
        check_sql_injection_risk("SELECT a FROM t WHERE c = N'x' OR 1 = 1", template=template)
        != []
    )

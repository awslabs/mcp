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

import re
from functools import lru_cache
from typing import NamedTuple


MUTATING_KEYWORDS = {
    # DML
    'INSERT',
    'UPDATE',
    'DELETE',
    'MERGE',
    'TRUNCATE',
    # DDL
    'CREATE',
    'DROP',
    'ALTER',
    'DBCC',
    'KILL',
    'SHUTDOWN',
    'RECONFIGURE',
    # Permissions
    'GRANT',
    'REVOKE',
    'DENY',
    # SQL Server-specific DDL
    'BACKUP',
    'RESTORE',
    'BULK INSERT',
    # Allows access to external data sources / linked servers
    'OPENROWSET',
    'OPENDATASOURCE',
    'OPENQUERY',
    'OPENXML',
    # Deprecated but functional T-SQL DML
    'UPDATETEXT',
    'WRITETEXT',
    # Trigger control
    'DISABLE TRIGGER',
    'ENABLE TRIGGER',
    # Stored procedure execution
    'EXEC',
    'EXECUTE',
    # Transaction control — can commit writes before Python-level rollback fires
    'COMMIT',
    # Connection context — changes active database on pooled connections
    'USE',
    # Database maintenance — flushes dirty pages to disk
    'CHECKPOINT',
    # Service Broker — writes to conversation infrastructure
    'BEGIN DIALOG',
    'BEGIN CONVERSATION',
    'END CONVERSATION',
}


def _keyword_to_pattern(k: str) -> str:
    return r'\s+'.join(re.escape(word) for word in k.split())


# Start-of-keyword boundary. ``\b`` finds no boundary between a digit and a
# letter, so ``SELECT 1DROP TABLE t`` would hide DROP; SQL Server is reported to
# end a numeric literal at the first non-digit. Instead require only that the
# keyword is not preceded by a letter, ``_`` or ``@#$`` (which would make it part
# of a longer identifier or variable). Identifiers such as ``col1update`` are
# flagged as a result, which fails closed.
_KW = r'(?<![^\W\d])(?<![@#$])'

MUTATING_PATTERN = re.compile(
    r'(?i)' + _KW + '(' + '|'.join(_keyword_to_pattern(k) for k in MUTATING_KEYWORDS) + r')\b'
)


class _ScanResult(NamedTuple):
    stripped: str  # comments removed, string literal contents blanked
    strings_blanked: str  # string literal contents blanked, comments kept verbatim
    identifiers_blanked: str  # as ``stripped``, with delimited identifiers replaced by ``[]``
    problem: str | None  # why the text cannot be analysed reliably, if it cannot


_UNTERMINATED = 'Unterminated string literal, identifier or comment'

# Characters that end a ``--`` line comment: exactly CR and LF. Verified against
# SQL Server 2022: a bare CR ends the comment, while VT, FF, FS, GS, RS, NEL,
# U+2028 and U+2029 do not (the comment runs on past them).
_LINE_COMMENT_TERMINATORS = '\r\n'


def _is_separator_like(ch: str) -> bool:
    """Return True for characters to treat as whitespace outside strings and comments.

    SQL Server accepts every control character (including NUL) and Unicode
    space characters such as U+200B ZERO WIDTH SPACE as token separators, but
    the regex whitespace class does not match all of them. Any non-printable or
    whitespace character is therefore normalised to a space. Treating a
    character as a separator when SQL Server does not can only make the checks
    find more tokens, so this fails closed.
    """
    return ch not in '\t\n\r ' and (ch.isspace() or not ch.isprintable())


@lru_cache(maxsize=16)
def _scan_sql(sql_text: str) -> _ScanResult:
    """Remove SQL comments and string literal contents for security analysis.

    Parses character-by-character (the same approach as the oracle and db2
    servers) so that ``--`` and ``/*`` inside single-quoted string literals
    and delimited identifiers are never mistaken for comments. Previously
    three separate regexes stripped comments *before* strings, so
    ``SELECT 'a/*'; <write>; SELECT '*/'`` was reduced to ``SELECT ''`` and the
    hidden write passed every check.

    T-SQL lexical rules:

    * ``'...'`` string literals (``''`` is an escaped quote; ``N'...'`` too).
      Contents are replaced with ``''`` so that keywords inside string values
      do not trigger false positives.
    * ``[...]`` (``]]`` escape) and ``"..."`` (``""`` escape) identifiers are
      preserved as-is since they name schema objects that should be checked.
    * ``-- ...`` line comments end at CR or LF and at nothing else, the same
      as SQL Server (verified against SQL Server 2022).
    * ``/* ... */`` block comments NEST in T-SQL, so the nesting depth is
      tracked; the comment ends only when every ``/*`` has been closed.
    * Outside strings, identifiers and comments, control characters and
      Unicode spaces are normalised to a plain space (see
      ``_is_separator_like``) so that every downstream regex sees a separator
      wherever SQL Server does.

    Comments are replaced with a single space in ``stripped`` and kept verbatim
    in ``strings_blanked``. ``identifiers_blanked`` is ``stripped`` with each
    delimited identifier replaced by ``[]``. An unterminated string, identifier
    or block comment consumes the rest of the input and is reported via
    ``problem`` so callers fail closed (SQL Server rejects such a batch anyway).
    """
    stripped: list[str] = []
    blanked: list[str] = []
    no_idents: list[str] = []
    problem: str | None = None
    i = 0
    n = len(sql_text)

    while i < n:
        # --- delimited identifier [...] or quoted identifier "..." ---
        if sql_text[i] in '["':
            close = ']' if sql_text[i] == '[' else '"'
            start = i
            i += 1
            closed = False
            while i < n:
                if sql_text[i] == close:
                    i += 1
                    if i < n and sql_text[i] == close:
                        i += 1
                        continue
                    closed = True
                    break
                i += 1
            if not closed:
                problem = problem or _UNTERMINATED
            stripped.append(sql_text[start:i])
            blanked.append(sql_text[start:i])
            no_idents.append('[]')
            continue

        # --- single-quoted string literal: '' is an escaped quote ---
        if sql_text[i] == "'":
            i += 1
            closed = False
            while i < n:
                if sql_text[i] == "'":
                    i += 1
                    if i < n and sql_text[i] == "'":
                        i += 1
                        continue
                    closed = True
                    break
                i += 1
            if not closed:
                problem = problem or _UNTERMINATED
            stripped.append("''")
            blanked.append("''")
            no_idents.append("''")
            continue

        # --- block comment /* ... */ (nested) ---
        if sql_text[i] == '/' and i + 1 < n and sql_text[i + 1] == '*':
            start = i
            depth = 1
            i += 2
            while i < n and depth:
                if sql_text[i] == '/' and i + 1 < n and sql_text[i + 1] == '*':
                    depth += 1
                    i += 2
                elif sql_text[i] == '*' and i + 1 < n and sql_text[i + 1] == '/':
                    depth -= 1
                    i += 2
                else:
                    i += 1
            if depth:
                problem = problem or _UNTERMINATED
            stripped.append(' ')
            blanked.append(sql_text[start:i])
            no_idents.append(' ')
            continue

        # --- line comment -- ... ---
        if sql_text[i] == '-' and i + 1 < n and sql_text[i + 1] == '-':
            start = i
            i += 2
            while i < n and sql_text[i] not in _LINE_COMMENT_TERMINATORS:
                i += 1
            stripped.append(' ')
            blanked.append(sql_text[start:i])
            no_idents.append(' ')
            continue

        ch = sql_text[i]
        if _is_separator_like(ch):
            ch = ' '
        stripped.append(ch)
        blanked.append(ch)
        no_idents.append(ch)
        i += 1

    return _ScanResult(''.join(stripped), ''.join(blanked), ''.join(no_idents), problem)


def _strip_sql_comments_and_strings(sql_text: str) -> str:
    """Remove SQL comments and string literal contents (see ``_scan_sql``)."""
    return _scan_sql(sql_text).stripped


# Patterns that must match against the ORIGINAL SQL (before stripping string literals).
# These detect injection signatures that involve the literal quote character itself.
ORIGINAL_SQL_PATTERNS = [
    r"(?i)\bor\b\s*'[^']+'\s*=\s*'[^']+'",  # string tautology e.g. OR '1'='1'
    r"(?i)'[^']*'\s*\bunion\b.*\bselect\b",  # UNION-based injection (closed string followed by UNION SELECT)
    r"(?i)'\s+\bunion\b.*\bselect\b",  # UNION-based injection (bare closing quote followed by UNION SELECT)
]

STRIPPED_SQL_PATTERNS = [
    r'(?i)' + _KW + r'or\b\s+\d+\s*=\s*\d+',  # numeric tautology e.g. OR 1=1
    r';\s*(?!($|\s*--|\s*/\*))(?=\S)',  # stacked queries, excluding semicolons followed by comments or whitespace
    r'(?i)' + _KW + r'waitfor\b',  # SQL Server timing attacks (DELAY and TIME variants)
    r'(?i)' + _KW + r'sp_\w+',  # system stored procedures
    r'(?i)' + _KW + r'xp_\w+',  # extended stored procedures (high risk: xp_cmdshell etc)
    r'(?i)'
    + _KW
    + r'rds_\w+',  # RDS stored procedures (rds_backup_database, rds_restore_database, etc)
    r'(?i)'
    + _KW
    + r'exec(?:ute)?\s*\(',  # EXEC('string') or EXECUTE('string') dynamic SQL injection
    r'(?i)'
    + _KW
    + r'set\s+context_info\b',  # non-transactional session state write (survives rollback)
    r'(?i)'
    + _KW
    + r'set\s+(?:noexec|parseonly|fmtonly|rowcount|implicit_transactions)\b',  # session poisoning (survives rollback, corrupts pooled connections)
    r'(?i)'
    + _KW
    + r'raiserror\b[\s\S]*?\bwith\s+log\b',  # non-transactional write to SQL Server and Windows event logs
]


_SELECT_INTO_RE = re.compile(r'(?is)' + _KW + r'select\b[^;]*?' + _KW + r'into\b\s+[#@\w\[\"]')

# NEXT VALUE FOR permanently advances a SQL Server sequence. Sequence generation
# happens outside transaction scope, so neither the READ COMMITTED isolation level
# nor the post-query rollback reverses it. It therefore mutates database state even
# though the statement begins with the otherwise-safe SELECT token, so it must be
# detected explicitly rather than relying on the leading-keyword check.
_NEXT_VALUE_FOR_RE = re.compile(r'(?i)' + _KW + r'next\s+value\s+for\b')

# Tokens that may validly begin a T-SQL batch in read-only mode.
# Any first token NOT in this set is treated as an implicit stored procedure call.
_SAFE_READONLY_FIRST_TOKENS = frozenset(
    {
        # DQL
        'SELECT',
        'WITH',
        # Variable / session
        'DECLARE',
        'SET',
        'PRINT',
        # Control flow
        'IF',
        'ELSE',
        'BEGIN',
        'END',
        'WHILE',
        'GOTO',
        'RETURN',
        'BREAK',
        'CONTINUE',
        'TRY',
        'CATCH',
        # Error handling
        'RAISERROR',
        'THROW',
        # Transaction control (COMMIT blocked separately)
        'ROLLBACK',
        'SAVE',
        # Cursor operations
        'OPEN',
        'CLOSE',
        'FETCH',
        'DEALLOCATE',
        # Context revert
        'REVERT',
        # Keywords in MUTATING_KEYWORDS / SUSPICIOUS_PATTERNS — included so the
        # specific keyword check fires instead of a generic "implicit proc" flag.
        'INSERT',
        'UPDATE',
        'DELETE',
        'MERGE',
        'TRUNCATE',
        'CREATE',
        'DROP',
        'ALTER',
        'EXEC',
        'EXECUTE',
        'GRANT',
        'REVOKE',
        'DENY',
        'COMMIT',
        'USE',
        'BACKUP',
        'RESTORE',
        'BULK',
        'DBCC',
        'KILL',
        'SHUTDOWN',
        'RECONFIGURE',
        'CHECKPOINT',
        'OPENROWSET',
        'OPENDATASOURCE',
        'OPENQUERY',
        'OPENXML',
        'UPDATETEXT',
        'WRITETEXT',
        'DISABLE',
        'ENABLE',
        'WAITFOR',
    }
)

_FIRST_TOKEN_RE = re.compile(r'\w+')

# A batch that begins with a delimited identifier ([dbo].[proc], "proc") or a
# temporary procedure name (#proc, ##proc) is also an implicit procedure call.
_IDENTIFIER_START_CHARS = frozenset('["#')


def _is_implicit_procedure_call(stripped_sql: str) -> bool:
    """Detect if comment-stripped SQL starts with an implicit stored procedure call.

    In SQL Server, a stored procedure can be called without the EXEC keyword
    when its name is the first statement in a batch.  Any leading identifier
    that is not a recognised T-SQL keyword is treated as a procedure name.
    """
    text = stripped_sql.strip()
    if not text:
        return False
    if text[0] in _IDENTIFIER_START_CHARS:
        return True
    match = _FIRST_TOKEN_RE.match(text)
    if not match:
        return False  # starts with non-identifier char (e.g. parenthesis, @variable)
    first_token = match.group().upper()
    return first_token not in _SAFE_READONLY_FIRST_TOKENS


# SET <option> statements are not transactional: they survive the read-only
# rollback and persist on the pooled connection, altering how later queries
# behave (e.g. SET DATEFORMAT / LANGUAGE silently change parsing, SET NOEXEC
# disables execution). In read-only mode only variable assignment and a small
# allowlist of output-only options are permitted.
_SET_STATEMENT_RE = re.compile(r'(?i)' + _KW + r'set\s+([@\w]+)')
_READONLY_SET_OPTION_ALLOWLIST = frozenset({'NOCOUNT'})
# SET STATISTICS XML / PROFILE persist on the pooled connection and change what
# later queries return, so only the IO and TIME forms are allowed.
_READONLY_SET_STATISTICS_RE = re.compile(r'(?i)set\s+statistics\s+(?:io|time)\s+(?:on|off)\b')


def _disallowed_set_options(identifiers_blanked_sql: str) -> list[str]:
    """Return the session SET options that read-only mode does not allow.

    Takes ``_ScanResult.identifiers_blanked`` so that ``set`` inside a
    delimited identifier (``[set language]``) is not mistaken for a statement.
    """
    found = []
    for m in _SET_STATEMENT_RE.finditer(identifiers_blanked_sql):
        option = m.group(1).upper()
        if option.startswith('@') or option in _READONLY_SET_OPTION_ALLOWLIST:
            continue
        if option == 'STATISTICS' and _READONLY_SET_STATISTICS_RE.match(
            identifiers_blanked_sql, m.start()
        ):
            continue
        found.append(f'SET {option}')
    return found


def detect_mutating_keywords(sql_text: str) -> list[str]:
    """Return a list of mutating keywords found in the SQL (excluding comments and string literals).

    Also returns ``UNTERMINATED`` when the text cannot be analysed reliably
    (see ``_scan_sql``), so this function fails closed when used on its own.
    """
    scan = _scan_sql(sql_text)
    stripped = scan.stripped
    matches = MUTATING_PATTERN.findall(stripped)
    result = list({m.upper() for m in matches})  # Deduplicated and normalized to uppercase
    # SELECT ... INTO creates a new table and is not covered by the keyword pattern above.
    if _SELECT_INTO_RE.search(stripped):
        result.append('SELECT INTO')
    # NEXT VALUE FOR advances a sequence and is not reversed by rollback.
    if _NEXT_VALUE_FOR_RE.search(stripped):
        result.append('NEXT VALUE FOR')
    if _is_implicit_procedure_call(stripped):
        result.append('IMPLICIT PROCEDURE CALL')
    result.extend(_disallowed_set_options(scan.identifiers_blanked))
    if scan.problem:
        result.append('UNTERMINATED')
    return result


# Line breaks as the scanner sees them: CRLF, bare CR or LF.
_LINE_SPLIT_RE = re.compile(r'\r\n|[\r\n]')


def _has_inline_comment(strings_blanked_sql: str) -> bool:
    """Check if any line has a -- comment after non-whitespace content.

    Standalone comment lines (where -- is the first non-whitespace, after any
    indentation) are allowed. Inline comments (-- appearing mid-line after
    code) are rejected because they are indistinguishable from comment
    injection attacks.

    Takes ``_ScanResult.strings_blanked`` so that '--' inside a string literal
    (e.g. WHERE col = 'foo--bar') does not trigger a false positive, and a
    quote inside a comment cannot hide a later '--'. Lines are split on a bare
    CR as well as LF, the same way the scanner ends ``--`` comments.
    """
    for line in _LINE_SPLIT_RE.split(strings_blanked_sql):
        code = line.lstrip()
        if code and not code.startswith('--') and '--' in code:
            return True
    return False


def check_sql_injection_risk(sql: str) -> list[dict]:
    """Check for potential SQL injection risks in sql query.

    Args:
        sql: query string

    Returns:
        dictionaries containing detected security issue
    """
    # ORIGINAL_SQL_PATTERNS run against the raw SQL because they detect
    # injection signatures involving the quote character itself.
    # STRIPPED_SQL_PATTERNS run against fully-stripped SQL (comments AND
    # string literals removed) to avoid false positives from keywords
    # that appear inside quoted string content.
    scan = _scan_sql(sql)
    fully_stripped = scan.stripped
    issues = []

    # Fail closed: an unterminated string, identifier or comment cannot be
    # analysed reliably (SQL Server rejects such a batch anyway).
    if scan.problem:
        issues.append(
            {
                'type': 'sql',
                'message': f'{scan.problem}: {sql}',
                'severity': 'high',
            }
        )
        return issues

    if _has_inline_comment(scan.strings_blanked):
        issues.append(
            {
                'type': 'sql',
                'message': f'Inline comments are not allowed (use standalone comment lines instead): {sql}',
                'severity': 'high',
            }
        )
        return issues

    for pattern in ORIGINAL_SQL_PATTERNS:
        if re.search(pattern, sql):
            issues.append(
                {
                    'type': 'sql',
                    'message': f'Suspicious pattern in query: {sql}',
                    'severity': 'high',
                }
            )
            return issues

    for pattern in STRIPPED_SQL_PATTERNS:
        if re.search(pattern, fully_stripped):
            issues.append(
                {
                    'type': 'sql',
                    'message': f'Suspicious pattern in query: {sql}',
                    'severity': 'high',
                }
            )
            return issues

    return issues

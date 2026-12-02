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
import unicodedata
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
    # A user ROLLBACK ends the transaction the driver opened. pymssql then
    # silently ignores its own rollback failing, so every later statement in
    # the batch runs in autocommit and is committed (verified on SQL Server
    # 2022). Read-only queries never need transaction control.
    'ROLLBACK',
    'BEGIN DISTRIBUTED',
    # Service Broker statements that change queues and conversations
    'RECEIVE',
    'SEND ON CONVERSATION',
    'MOVE CONVERSATION',
    'GET CONVERSATION GROUP',
    # Connection context — changes active database on pooled connections
    'USE',
    # Database maintenance — flushes dirty pages to disk
    'CHECKPOINT',
    # Service Broker — writes to conversation infrastructure
    'BEGIN DIALOG',
    'BEGIN CONVERSATION',
    'END CONVERSATION',
    # Session state that survives the rollback on the pooled connection
    # (verified on SQL Server 2022: both persist into the next batch).
    'SETUSER',
    'OPEN SYMMETRIC KEY',
    'OPEN MASTER KEY',
}


def _keyword_to_pattern(k: str) -> str:
    return r'\s+'.join(re.escape(word) for word in k.split())


# Start-of-keyword boundary. The scanner puts a space after every numeric
# literal (see ``scan_sql``), so ``1DROP`` and ``0xSET`` already reach the
# regexes as ``1 DROP`` and ``0x SET`` and plain ``\b`` is enough. The extra
# lookbehinds stop ``@drop`` or ``#exec`` (a variable or temporary object name)
# and ``col$drop`` (``$`` inside a regular identifier) from matching as a
# keyword. A ``$`` that starts a token is not part of an identifier, so
# ``$DELETE`` is still checked; SQL Server rejects it as an invalid pseudocolumn
# (verified on 2016 and 2022), and failing closed costs nothing.
_KW = r'(?<![@#])(?<!\w\$)\b'

MUTATING_PATTERN = re.compile(
    r'(?i)' + _KW + '(' + '|'.join(_keyword_to_pattern(k) for k in MUTATING_KEYWORDS) + r')\b'
)


class ScanResult(NamedTuple):
    """The views of one SQL batch that the read-only and injection checks use."""

    stripped: str  # comments removed, string literal contents blanked
    identifiers_blanked: str  # as ``stripped``, with delimited identifiers replaced by ``[]``
    inline_comment: bool  # a ``--`` comment follows code on the same line
    problem: str | None  # why the text cannot be analysed reliably, if it cannot


_UNTERMINATED = 'Unterminated string literal, identifier or comment'

# T-SQL numeric literals. SQL Server ends a literal at the first character that
# cannot continue it, even a letter, so ``0xSET``, ``1eDELETE``, ``1e+SELECT``,
# ``.5SELECT`` and ``$1SELECT`` are all a literal followed by a keyword. The
# rules below were each verified on SQL Server 2022:
#
# * Hex binary: ``0x`` followed by hex digits (``0x1FDROP`` is ``0x1FD`` + ``ROP``).
# * Decimal or float, with an optional exponent whose sign is always read, so
#   ``1e--x`` is ``1e-`` followed by ``-x``, not a comment.
# * Money: any currency symbol (Unicode category Sc, e.g. ``$ € £ ¥``) with an
#   optional sign, and NO exponent, so ``$1e--x`` is ``$1``, the alias ``e``
#   and a ``--`` comment.
_NUMBER_RE = re.compile(r'0[xX][0-9A-Fa-f]*|(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]*)?')
_MONEY_RE = re.compile(r'[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)')


def _number_end(sql_text: str, i: int) -> int:
    """Return the end of a numeric literal starting at ``sql_text[i]``, or -1.

    A digit that continues an identifier (``col1update``, ``@v1``) does not
    start a literal.
    """
    if i > 0:
        prev = sql_text[i - 1]
        if prev.isalnum() or prev in '_@#$':
            return -1
    ch = sql_text[i]
    if unicodedata.category(ch) == 'Sc':
        match = _MONEY_RE.match(sql_text, i + 1)
        return match.end() if match else -1
    if '0' <= ch <= '9' or (ch == '.' and sql_text[i + 1 : i + 2].isdecimal()):
        match = _NUMBER_RE.match(sql_text, i)
        return match.end() if match else -1
    return -1


# Characters that end a ``--`` line comment: exactly CR and LF. Verified against
# SQL Server 2022: a bare CR ends the comment, while VT, FF, FS, GS, RS, NEL,
# U+2028 and U+2029 do not (the comment runs on past them).
_LINE_COMMENT_TERMINATORS = '\r\n'


def _is_separator_like(ch: str) -> bool:
    """Return True for characters to treat as whitespace outside strings and comments.

    SQL Server accepts every control character (including NUL), Unicode space
    characters (U+00A0, U+2002, U+3000 ...) and format characters such as
    U+200B ZERO WIDTH SPACE as token separators, but the regex whitespace class
    does not match all of them. Any non-printable or whitespace character is
    therefore normalised to a space (U+200B is caught by the ``isprintable``
    branch, the space characters by ``isspace``). Treating a
    character as a separator when SQL Server does not can only make the checks
    find more tokens, so this fails closed.
    """
    return ch not in '\t\n\r ' and (ch.isspace() or not ch.isprintable())


def scan_sql(sql_text: str) -> ScanResult:
    """Lex a T-SQL batch into the views the read-only and injection checks use.

    Callers that run both ``detect_mutating_keywords`` and
    ``check_sql_injection_risk`` on the same text should scan once and pass
    the result to both through their ``scan`` argument.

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
      kept as-is in ``stripped`` and blanked to ``[]`` in
      ``identifiers_blanked``. Their contents are object names and never run,
      so the keyword checks use the blanked view.
    * ``-- ...`` line comments end at CR or LF and at nothing else, the same
      as SQL Server (verified against SQL Server 2022).
    * ``/* ... */`` block comments NEST in T-SQL, so the nesting depth is
      tracked; the comment ends only when every ``/*`` has been closed.
    * Outside strings, identifiers and comments, control characters and
      Unicode spaces are normalised to a plain space (see
      ``_is_separator_like``) so that every downstream regex sees a separator
      wherever SQL Server does.
    * Numeric literals are read whole (see ``_NUMBER_RE``) and followed by a
      space, so a keyword directly after one (``1DROP``, ``0xSET``,
      ``1eDELETE``) is a separate word for every downstream regex.

    Comments are replaced with a single space. ``identifiers_blanked`` is
    ``stripped`` with each delimited identifier replaced by ``[]``.
    ``inline_comment`` records whether any ``--`` comment starts on a line
    after code (a ``--`` inside a block comment is not a comment start). An
    unterminated string, identifier or block comment consumes the rest of the
    input and is reported via ``problem`` so callers fail closed (SQL Server
    rejects such a batch anyway).
    """
    stripped: list[str] = []
    no_idents: list[str] = []
    problem: str | None = None
    inline_comment = False
    line_has_code = False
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
            no_idents.append('[]')
            line_has_code = True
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
            no_idents.append("''")
            line_has_code = True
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
            no_idents.append(' ')
            # Code before the comment was on an earlier line if it spans one.
            if any(c in _LINE_COMMENT_TERMINATORS for c in sql_text[start:i]):
                line_has_code = False
            continue

        # --- line comment -- ... ---
        if sql_text[i] == '-' and i + 1 < n and sql_text[i + 1] == '-':
            if line_has_code:
                inline_comment = True
            i += 2
            while i < n and sql_text[i] not in _LINE_COMMENT_TERMINATORS:
                i += 1
            stripped.append(' ')
            no_idents.append(' ')
            continue

        # --- numeric literal, followed by a separator ---
        end = _number_end(sql_text, i)
        if end > i:
            literal = sql_text[i:end] + ' '
            stripped.append(literal)
            no_idents.append(literal)
            line_has_code = True
            i = end
            continue

        ch = sql_text[i]
        if ch in _LINE_COMMENT_TERMINATORS:
            line_has_code = False
        elif _is_separator_like(ch):
            ch = ' '
        elif ch not in ' \t':
            line_has_code = True
        stripped.append(ch)
        no_idents.append(ch)
        i += 1

    return ScanResult(''.join(stripped), ''.join(no_idents), inline_comment, problem)


# Patterns that must match against the ORIGINAL SQL (before stripping string literals).
# These detect injection signatures that involve the literal quote character itself.
ORIGINAL_SQL_PATTERNS = [
    r"(?i)\bor\b\s*'[^']+'\s*=\s*'[^']+'",  # string tautology e.g. OR '1'='1'
    r"(?i)'[^']*'\s*\bunion\b.*\bselect\b",  # UNION-based injection (closed string followed by UNION SELECT)
    r"(?i)'\s+\bunion\b.*\bselect\b",  # UNION-based injection (bare closing quote followed by UNION SELECT)
]

# Procedure-name patterns run on ``stripped``, which keeps delimited identifier
# contents, so ``EXEC [master]..[xp_cmdshell]`` is still caught in write mode.
PROCEDURE_NAME_PATTERNS = [
    r'(?i)' + _KW + r'sp_\w+',  # system stored procedures
    r'(?i)' + _KW + r'xp_\w+',  # extended stored procedures (high risk: xp_cmdshell etc)
    r'(?i)'
    + _KW
    + r'rds_\w+',  # RDS stored procedures (rds_backup_database, rds_restore_database, etc)
]

# Patterns about what the caller typed. They run on the blanked TEMPLATE, because
# after substitution a numeric parameter is a bare number and the common
# optional-filter idiom ``WHERE (col = %s OR %s = 1)`` would render to
# ``OR 1 = 1``. A value cannot add code to the template: placeholders inside
# literals and comments are rejected before rendering.
TEMPLATE_SQL_PATTERNS = [
    r'(?i)' + _KW + r'or\b\s+\d+\s*=\s*\d+',  # numeric tautology e.g. OR 1=1
]

# Statement patterns run on ``identifiers_blanked``: a ``;`` or keyword inside a
# delimited identifier (``[a;b]``, ``[waitfor]``) is part of a name, not code.
STRIPPED_SQL_PATTERNS = [
    r';\s*(?!($|\s*--|\s*/\*))(?=\S)',  # stacked queries, excluding semicolons followed by comments or whitespace
    r'(?i)' + _KW + r'waitfor\b',  # SQL Server timing attacks (DELAY and TIME variants)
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
    + r'raiserror\b[\s\S]*?\bwith\b[\s\w,]*?\blog\b',  # non-transactional write to the error log; LOG may follow other WITH options (WITH NOWAIT, LOG verified to log on SQL Server 2016 and 2022)
]


# No whitespace is needed after INTO, and the name may start with empty parts:
# ``INTO[t2]``, ``INTO"t2"``, ``INTO ..t`` and ``INTO .dbo.t`` all create a table
# (verified on SQL Server 2022).
_SELECT_INTO_RE = re.compile(r'(?is)' + _KW + r'select\b[^;]*?' + _KW + r'into\b\s*[#@\w\[\".]')

# Cursors default to GLOBAL scope, and a GLOBAL cursor outlives the batch and
# stays on the pooled connection (verified on SQL Server 2022). In read-only
# mode every named cursor must therefore be declared LOCAL. Each CURSOR keyword
# is checked on its own, so one declaration cannot vouch for another.
_CURSOR_RE = re.compile(r'(?i)' + _KW + r'cursor\b')
# CURSOR right after a cursor variable (``DECLARE @c CURSOR``, ``@c AS CURSOR``)
# or an assignment (``SET @c = CURSOR ... FOR``) is a cursor variable, which is
# always local to the batch.
# The ``@`` must start a token: ``c@x`` is an ordinary cursor name (regular
# identifiers may contain ``@ $ #`` after the first character), and
# ``DECLARE c@x CURSOR FOR`` declares a GLOBAL cursor (verified on SQL Server 2022).
# One forward pass finds every such CURSOR, so the check is linear in the input.
_CURSOR_VARIABLE_CURSOR_RE = re.compile(
    r'(?i)(?:=|(?:^|[^\w@$#])@[\w@$#]+(?:\s+as)?)\s*(cursor)\b'
)
# A named cursor declaration: CURSOR, then only cursor options, then FOR. The
# option list is bounded so that a batch with many CURSOR tokens and no FOR is
# scanned in linear time; a longer list is not a form we can read and fails
# closed.
_CURSOR_OPTIONS_RE = re.compile(r'(?i)\s*((?:\w+\s+){0,12}?)for\b')
_CURSOR_OPTIONS = frozenset(
    {
        'LOCAL',
        'FORWARD_ONLY',
        'SCROLL',
        'STATIC',
        'KEYSET',
        'DYNAMIC',
        'FAST_FORWARD',
        'READ_ONLY',
        'SCROLL_LOCKS',
        'OPTIMISTIC',
        'TYPE_WARNING',
    }
)
# Referring to a cursor in GLOBAL scope (``OPEN GLOBAL c``, ``FETCH NEXT FROM
# GLOBAL c``). A table called ``global`` (``SELECT * FROM global``) is not one.
_GLOBAL_CURSOR_REFERENCE_RE = re.compile(
    r'(?i)'
    + _KW
    + r'(?:(?:open|close|deallocate)\s+global|fetch\s+(?:[\w@+-]+\s+){0,4}?from\s+global)\b'
)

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
        # TRY and CATCH are deliberately absent: they are not reserved words, so
        # a batch that is just ``try`` calls a procedure named ``try`` (verified
        # on SQL Server 2022). A real TRY block always starts with BEGIN.
        # Error handling
        'RAISERROR',
        'THROW',
        # Transaction control. ROLLBACK is listed so it is not reported as an
        # implicit procedure call; it is still rejected, like COMMIT, by
        # MUTATING_KEYWORDS.
        'ROLLBACK',
        'SAVE',
        # Cursor operations
        'OPEN',
        'CLOSE',
        'FETCH',
        'DEALLOCATE',
        # Context revert
        'REVERT',
        # Keywords in MUTATING_KEYWORDS / STRIPPED_SQL_PATTERNS — included so the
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

# A whole regular identifier, which may contain ``@ $ #`` after its first
# character: ``select$x`` and ``IF#x`` are procedure names, not keywords
# (verified on SQL Server 2022).
_FIRST_TOKEN_RE = re.compile(r'[^\W\d][\w@$#]*')

# A batch that begins with a delimited identifier ([dbo].[proc], "proc"), a
# temporary procedure name (#proc, ##proc) or a multi-part name with empty
# leading parts (..proc, .dbo.proc) is also an implicit procedure call. The last
# form was verified to run the procedure on SQL Server 2022.
_IDENTIFIER_START_CHARS = frozenset('["#.')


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
    token = match.group()
    # Compare ASCII tokens only: str.upper() folds some non-ASCII letters into
    # ASCII (``ſelect`` -> ``SELECT``), but SQL Server treats ``ſelect`` as a
    # procedure name (verified on SQL Server 2022).
    return not token.isascii() or token.upper() not in _SAFE_READONLY_FIRST_TOKENS


# SET <option> statements are not transactional: they survive the read-only
# rollback and persist on the pooled connection, altering how later queries
# behave (e.g. SET DATEFORMAT / LANGUAGE silently change parsing, SET NOEXEC
# disables execution). In read-only mode only variable assignment and a small
# allowlist of output-only options are permitted.
# ``SET`` takes a comma-separated list of ON/OFF options (``SET NOCOUNT, NOEXEC
# ON``), so every option in the list is checked, not just the first. An option
# that is not a plain word or variable (``SET [NOEXEC] ON``, ``SET "NOEXEC" ON``,
# ``SET(NOEXEC) ON``) is captured as its first character and refused. SQL Server
# rejects those forms as syntax errors (verified on 2016 and 2022), so this only
# fails closed; without it a delimited name, blanked to ``[]``, would never
# reach the allowlist check.
_SET_STATEMENT_RE = re.compile(r'(?i)' + _KW + r'set\b\s*((?:[@\w]+|\S)(?:\s*,\s*(?:[@\w]+|\S))*)')
# The allowed options persist on the pooled connection too; they are allowed
# because they only change messages and row counts, not results or behaviour.
_READONLY_SET_OPTION_ALLOWLIST = frozenset({'NOCOUNT'})
# SET STATISTICS XML / PROFILE persist on the pooled connection and change what
# later queries return, so only the IO and TIME forms are allowed, alone or as
# a list (``SET STATISTICS IO, TIME ON``).
_READONLY_SET_STATISTICS_RE = re.compile(
    r'(?i)set\s+statistics\s+(?:io|time)(?:\s*,\s*(?:io|time))*\s+(?:on|off)\b'
)


def _disallowed_set_options(identifiers_blanked_sql: str) -> list[str]:
    """Return the session SET options that read-only mode does not allow.

    Takes ``ScanResult.identifiers_blanked`` so that ``set`` inside a
    delimited identifier (``[set language]``) is not mistaken for a statement.
    """
    found = []
    for m in _SET_STATEMENT_RE.finditer(identifiers_blanked_sql):
        options = [o.strip().upper() for o in m.group(1).split(',')]
        if options[0].startswith('@'):
            continue
        if options[0] == 'STATISTICS':
            if not _READONLY_SET_STATISTICS_RE.match(identifiers_blanked_sql, m.start()):
                found.append('SET STATISTICS')
            continue
        found.extend(f'SET {o}' for o in options if o not in _READONLY_SET_OPTION_ALLOWLIST)
    return found


def _persistent_cursors(identifiers_blanked_sql: str) -> list[str]:
    """Return cursor declarations or references that would outlive the batch."""
    found = []
    if _GLOBAL_CURSOR_REFERENCE_RE.search(identifiers_blanked_sql):
        found.append('GLOBAL CURSOR')
    variable_cursor_starts = {
        m.start(1) for m in _CURSOR_VARIABLE_CURSOR_RE.finditer(identifiers_blanked_sql)
    }
    for m in _CURSOR_RE.finditer(identifiers_blanked_sql):
        if m.start() in variable_cursor_starts:
            continue
        options = _CURSOR_OPTIONS_RE.match(identifiers_blanked_sql, m.end())
        words = set(options.group(1).upper().split()) if options else set()
        if 'GLOBAL' in words:
            found.append('GLOBAL CURSOR')
        elif not options or 'LOCAL' not in words or not words <= _CURSOR_OPTIONS:
            # Not LOCAL, or not a form we can read: fail closed.
            found.append('CURSOR WITHOUT LOCAL')
    return list(dict.fromkeys(found))


def detect_mutating_keywords(sql_text: str, scan: ScanResult | None = None) -> list[str]:
    """Return a list of mutating keywords found in the SQL (excluding comments and string literals).

    Also returns ``UNTERMINATED`` when the text cannot be analysed reliably
    (see ``scan_sql``), so this function fails closed when used on its own.

    Args:
        sql_text: the SQL to check
        scan: ``scan_sql(sql_text)``, if the caller already has it
    """
    scan = scan or scan_sql(sql_text)
    code = scan.identifiers_blanked
    matches = MUTATING_PATTERN.findall(code)
    result = list({m.upper() for m in matches})  # Deduplicated and normalized to uppercase
    # SELECT ... INTO creates a new table and is not covered by the keyword pattern above.
    if _SELECT_INTO_RE.search(code):
        result.append('SELECT INTO')
    # NEXT VALUE FOR advances a sequence and is not reversed by rollback.
    if _NEXT_VALUE_FOR_RE.search(code):
        result.append('NEXT VALUE FOR')
    if _is_implicit_procedure_call(code):
        result.append('IMPLICIT PROCEDURE CALL')
    result.extend(_disallowed_set_options(code))
    result.extend(_persistent_cursors(code))
    if scan.problem:
        result.append('UNTERMINATED')
    return result


# Positional pymssql placeholders, the only kind ``render_pymssql_sql`` fills
# (it always passes a tuple). pymssql does NOT treat ``%%`` as an escape, so
# ``'%%s'`` still contains a placeholder that receives a value; the count
# deliberately has no ``%%`` case. Blanking a string, identifier or comment can
# never create a new ``%s`` or ``%d`` (two adjacent characters), so comparing
# the counts before and after blanking is exact.
_POSITIONAL_PLACEHOLDER_RE = re.compile(r'%[sd]')
# Named placeholders (pymssql's form is ``%(name)s`` / ``%(name)d``) are never
# substituted when a tuple is passed, so the placeholder text itself would be
# sent to the server; reject them. The regex mirrors pymssql's so that ``%(``
# inside ordinary text (``LIKE '%(555)%'``, ``a %(b+1)``) is not mistaken for one.
_NAMED_PLACEHOLDER_RE = re.compile(r'%\([^)]*\)[sd]')


def has_placeholder_in_literal_or_comment(template: str) -> bool:
    """Return True if parameter placeholders in the template are unsafe to substitute.

    pymssql substitutes placeholders on the client side wherever they appear,
    so a placeholder inside ``'...'``, ``[...]`` or a comment lets a parameter
    value become SQL. That is never needed by a legitimate query (the
    placeholder itself stands for a whole quoted value), so callers reject it.
    A named placeholder (``%(name)s``) is rejected too.
    """
    if _NAMED_PLACEHOLDER_RE.search(template):
        return True
    code = scan_sql(template).identifiers_blanked
    return len(_POSITIONAL_PLACEHOLDER_RE.findall(template)) != len(
        _POSITIONAL_PLACEHOLDER_RE.findall(code)
    )


def _issue(message: str) -> list[dict]:
    # Messages deliberately omit the SQL: it may contain substituted parameter
    # values, and these issues are logged.
    return [{'type': 'sql', 'message': message, 'severity': 'high'}]


def check_sql_injection_risk(
    sql: str, scan: ScanResult | None = None, template: str | None = None
) -> list[dict]:
    """Check for potential SQL injection risks in sql query.

    Args:
        sql: the SQL that will be sent, with any parameters substituted
        scan: ``scan_sql(sql)``, if the caller already has it
        template: the SQL as the caller wrote it, before parameter
            substitution. The quote-based patterns and the numeric tautology
            pattern run on this text, because after substitution every
            parameter is a literal and ordinary queries such as
            ``WHERE n = %s UNION SELECT ...`` or ``WHERE (c = %s OR %s = 1)``
            would look like injection. Defaults to ``sql``.

    Returns:
        dictionaries containing detected security issue
    """
    # ORIGINAL_SQL_PATTERNS run against the caller's SQL because they detect
    # injection signatures involving the quote character the caller typed.
    # STRIPPED_SQL_PATTERNS run with comments, string literals and delimited
    # identifiers blanked, so keywords and ';' inside data or names don't match.
    # PROCEDURE_NAME_PATTERNS keep identifier contents, so [xp_cmdshell] is caught.
    scan = scan or scan_sql(sql)
    original = sql if template is None else template

    # Fail closed: an unterminated string, identifier or comment cannot be
    # analysed reliably (SQL Server rejects such a batch anyway).
    if scan.problem:
        return _issue(scan.problem)

    # Inline comments (-- after code on the same line) are rejected because
    # they are indistinguishable from comment injection attacks.
    if scan.inline_comment:
        return _issue('Inline comments are not allowed (use standalone comment lines instead)')

    for pattern in ORIGINAL_SQL_PATTERNS:
        if re.search(pattern, original):
            return _issue('Suspicious pattern in query')

    template_code = (
        scan.identifiers_blanked if template is None else scan_sql(template).identifiers_blanked
    )
    for pattern in TEMPLATE_SQL_PATTERNS:
        if re.search(pattern, template_code):
            return _issue('Suspicious pattern in query')

    for pattern in PROCEDURE_NAME_PATTERNS:
        if re.search(pattern, scan.stripped):
            return _issue('Suspicious pattern in query')

    for pattern in STRIPPED_SQL_PATTERNS:
        if re.search(pattern, scan.identifiers_blanked):
            return _issue('Suspicious pattern in query')

    return []

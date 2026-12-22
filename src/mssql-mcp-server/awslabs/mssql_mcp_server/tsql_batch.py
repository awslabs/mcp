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

"""Splits a T-SQL batch into the parsed pieces the read-only protector checks.

sqlglot parses ordinary statements such as SELECT, DECLARE and SET well, but not T-SQL control
flow or utility statements, and it needs semicolons between statements. This module handles
those parts itself, so sqlglot is only ever asked to parse ordinary statements:

- BEGIN...END, BEGIN TRY...END TRY and BEGIN CATCH...END CATCH blocks are taken out, and each
  body is split as a batch of its own.
- IF, ELSE and WHILE are separated from the statements they control, and each condition is
  parsed as an expression. Whether a batch is read-only does not depend on which statements run.
- PRINT, RAISERROR, THROW, RETURN, BREAK, CONTINUE, GOTO, labels, read-only cursor statements
  and session SET options are matched against their T-SQL grammar. Any expression they contain
  is parsed and returned for checking.
- A few clauses sqlglot cannot parse are adjusted in the copy that gets parsed (`_rewrite`).
- Everything else is split into statements at keywords that may start one, taking from each
  statement's start the longest run that sqlglot parses cleanly.

Every token lands in a parsed piece or is consumed by a grammar that only accepts read-only
forms. The adjustments only remove or reshape tokens in positions where SQL Server accepts
nothing but hints or literals; anything else there is a syntax error, and SQL Server runs
nothing from a batch that fails to compile.
"""

import bisect
from awslabs.mssql_mcp_server.sqlglot_tsql import SqlglotTSQL, Word
from sqlglot import Expr, TokenType, exp


# Keywords that can begin a T-SQL statement. T-SQL does not require a separator between
# statements, so any of these outside parentheses and CASE...END may start a new one. Write
# keywords are included so that a write starts its own statement and is rejected.
STATEMENT_START_KEYWORDS = frozenset(
    """
    ALTER BACKUP BEGIN BREAK BULK CHECKPOINT CLOSE COMMIT CONTINUE CREATE DBCC DEALLOCATE
    DECLARE DELETE DENY DISABLE DROP ELSE ENABLE END EXEC EXECUTE FETCH GOTO GRANT IF INSERT
    KILL MERGE OPEN PRINT RAISERROR RECONFIGURE RESTORE RETURN REVERT REVOKE ROLLBACK SAVE
    SELECT SET SHUTDOWN THROW TRUNCATE UPDATE UPDATETEXT USE WAITFOR WHILE WITH WRITETEXT
    """.split()
)

# Reserved keywords that only begin control-flow or utility statements. Being reserved, they
# never appear inside another statement outside parentheses or CASE...END, so an ordinary
# statement always ends before one.
_HARD_STATEMENT_START_KEYWORDS = frozenset(
    {'BREAK', 'CONTINUE', 'ELSE', 'GOTO', 'IF', 'PRINT', 'RAISERROR', 'RETURN', 'WHILE'}
)

# Splitting reparses growing prefixes of the batch, so the number of possible statement
# boundaries is capped to bound the work. Batches beyond the cap are rejected.
_MAX_STATEMENT_BOUNDARIES = 50

# Words after BEGIN that make it something other than a statement block. Such a BEGIN is left in
# place for sqlglot, which rejects it or parses it as a non-read statement.
_NON_BLOCK_BEGIN_SUFFIXES = frozenset(
    {'TRAN', 'TRANSACTION', 'DISTRIBUTED', 'CONVERSATION', 'DIALOG', 'ATOMIC'}
)
_TRY_CATCH = frozenset({'TRY', 'CATCH'})

# Stand-in for an extracted block, so the statements around it stay separate.
_BLOCK_PLACEHOLDER = ' SELECT @__block__ '

# Nested blocks are split recursively; deeper nesting is rejected.
_MAX_BLOCK_DEPTH = 16

# Session options a read-only batch may switch ON or OFF. Options that change what later
# queries on a pooled connection return (ROWCOUNT, TEXTSIZE, NOEXEC, FMTONLY, PARSEONLY,
# IMPLICIT_TRANSACTIONS, ANSI_DEFAULTS, SHOWPLAN_*) are left out.
_SESSION_ON_OFF_OPTIONS = frozenset(
    """
    ANSI_NULLS ANSI_NULL_DFLT_OFF ANSI_NULL_DFLT_ON ANSI_PADDING ANSI_WARNINGS ARITHABORT
    ARITHIGNORE CONCAT_NULL_YIELDS_NULL CURSOR_CLOSE_ON_COMMIT FORCEPLAN NOCOUNT
    NUMERIC_ROUNDABORT QUOTED_IDENTIFIER XACT_ABORT
    """.split()
)
# Session options a read-only batch may set to a value, such as `SET DATEFIRST 1`.
_SESSION_VALUE_OPTIONS = frozenset(
    {
        'DATEFIRST',
        'DATEFORMAT',
        'DEADLOCK_PRIORITY',
        'LANGUAGE',
        'LOCK_TIMEOUT',
        'QUERY_GOVERNOR_COST_LIMIT',
    }
)
_DATE_FORMATS = frozenset({'MDY', 'DMY', 'YMD', 'YDM', 'MYD', 'DYM'})
_STATISTICS_OPTIONS = frozenset({'IO', 'TIME', 'XML', 'PROFILE'})
_ISOLATION_LEVELS = frozenset(
    {
        ('READ', 'UNCOMMITTED'),
        ('READ', 'COMMITTED'),
        ('REPEATABLE', 'READ'),
        ('SNAPSHOT',),
        ('SERIALIZABLE',),
    }
)
_COMPOUND_ASSIGNMENT_OPERATORS = frozenset({'+', '-', '*', '/', '%', '&', '|', '^'})

# RAISERROR ... WITH LOG writes to the SQL Server error log, so only these options are allowed.
_RAISERROR_OPTIONS = frozenset({'NOWAIT', 'SETERROR'})

# Cursor options that only read. SCROLL_LOCKS, which locks rows as they are fetched, is left out.
_CURSOR_OPTIONS = frozenset(
    """
    LOCAL GLOBAL FORWARD_ONLY SCROLL STATIC KEYSET DYNAMIC FAST_FORWARD READ_ONLY OPTIMISTIC
    TYPE_WARNING
    """.split()
)
_FETCH_DIRECTIONS = frozenset({'NEXT', 'PRIOR', 'FIRST', 'LAST'})

_FULL_TEXT_FUNCTIONS = frozenset({'CONTAINS', 'FREETEXT', 'CONTAINSTABLE', 'FREETEXTTABLE'})
_PARSE_FUNCTIONS = frozenset({'PARSE', 'TRY_PARSE'})
_TABLE_SOURCE_PREFIXES = frozenset({'FROM', 'JOIN', 'APPLY', ','})
_STRING_TYPES = frozenset({TokenType.STRING, TokenType.NATIONAL_STRING})


class _Unverifiable(Exception):
    """Raised when part of a batch cannot be split into checkable pieces."""


def split_batch(sql: str) -> list[Expr] | None:
    """Return the parsed pieces of a T-SQL batch to check, or None if it cannot be split.

    The pieces are statements and the expressions found in conditions and utility statements.
    A batch of only utility statements, such as `SET STATISTICS IO ON`, has no pieces. A batch
    with no statements at all returns None.
    """
    rewritten = _rewrite(sql)
    if not any(w.token_type != TokenType.SEMICOLON for w in SqlglotTSQL.tokenize(rewritten)):
        return None
    try:
        return _split(rewritten, depth=0)
    except _Unverifiable:
        return None


def _split(sql: str, depth: int) -> list[Expr]:
    if depth > _MAX_BLOCK_DEPTH:
        raise _Unverifiable('blocks nested too deeply')
    outer, bodies = _extract_blocks(sql)
    pieces = _StatementSplitter(outer).split()
    for body in bodies:
        pieces.extend(_split(body, depth + 1))
    return pieces


def _matching_paren(words: list[Word], open_index: int) -> int | None:
    depth = 0
    for index in range(open_index, len(words)):
        if words[index].token_type == TokenType.L_PAREN:
            depth += 1
        elif words[index].token_type == TokenType.R_PAREN:
            depth -= 1
            if depth == 0:
                return index
    return None


def _is_namespace_word(word: Word) -> bool:
    return (
        word.token_type in _STRING_TYPES
        or word.token_type in (TokenType.COMMA, TokenType.VAR, TokenType.IDENTIFIER)
        or word.text in ('AS', 'DEFAULT')
    )


def _rewrite(sql: str) -> str:
    """Adjust clauses sqlglot cannot parse, in the copy of the SQL that gets parsed.

    - `OPTION (...)` query hints are replaced by `;`. SQL Server only accepts hints there.
    - `WITH XMLNAMESPACES (...)` is removed when it holds only namespace strings and prefixes.
    - Legacy `FROM ::fn_name()` becomes `FROM sys.fn_name()`.
    - `USING <culture>` is removed from PARSE and TRY_PARSE.
    - The `LANGUAGE` keyword is removed from full-text predicate arguments, keeping its value.
    - `CHANGES` and `VERSION` are removed from the start of CHANGETABLE arguments.
    - The table hint `INDEX = name` becomes `INDEX(name)`.
    """
    words = SqlglotTSQL.tokenize(sql)
    edits: list[tuple[int, int, str]] = []
    # For each open parenthesis, the word just before it, such as the function name.
    opened_by: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        previous = words[index - 1] if index else None
        following = words[index + 1] if index + 1 < len(words) else None
        container = opened_by[-1] if opened_by else None
        if word.token_type == TokenType.L_PAREN:
            opened_by.append(previous.text if previous else '')
        elif word.token_type == TokenType.R_PAREN:
            if opened_by:
                opened_by.pop()
        elif (
            word.text == 'OPTION'
            and following is not None
            and following.token_type == TokenType.L_PAREN
        ):
            close = _matching_paren(words, index + 1)
            if close is not None and not any(
                w.text == 'SELECT' or w.token_type == TokenType.SEMICOLON
                for w in words[index + 2 : close]
            ):
                # OPTION always ends its statement, so a separator keeps the next one apart.
                edits.append((word.start, words[close].end + 1, ';'))
                index = close + 1
                continue
        elif (
            word.text == 'WITH'
            and following is not None
            and following.text == 'XMLNAMESPACES'
            and index + 2 < len(words)
            and words[index + 2].token_type == TokenType.L_PAREN
        ):
            close = _matching_paren(words, index + 2)
            if close is not None and all(_is_namespace_word(w) for w in words[index + 3 : close]):
                after = words[close + 1] if close + 1 < len(words) else None
                if after is not None and after.token_type == TokenType.COMMA:
                    # Common table expressions follow, so their WITH stays.
                    edits.append((following.start, after.end + 1, ' '))
                    index = close + 2
                else:
                    edits.append((word.start, words[close].end + 1, ' '))
                    index = close + 1
                continue
        elif (
            word.token_type == TokenType.DCOLON
            and previous is not None
            and previous.text in _TABLE_SOURCE_PREFIXES
            and following is not None
            and following.token_type == TokenType.VAR
        ):
            edits.append((word.start, word.end + 1, ' sys.'))
        elif (
            container in _PARSE_FUNCTIONS
            and word.text == 'USING'
            and following is not None
            and (following.token_type in _STRING_TYPES or following.text.startswith('@'))
        ):
            edits.append((word.start, following.end + 1, ' '))
            index += 2
            continue
        elif (
            container in _FULL_TEXT_FUNCTIONS
            and word.text == 'LANGUAGE'
            and previous is not None
            and previous.token_type == TokenType.COMMA
        ):
            edits.append((word.start, word.end + 1, ' '))
        elif (
            container == 'CHANGETABLE'
            and previous is not None
            and previous.token_type == TokenType.L_PAREN
            and word.text in ('CHANGES', 'VERSION')
        ):
            edits.append((word.start, word.end + 1, ' '))
        elif (
            container == 'WITH'
            and word.text == 'INDEX'
            and following is not None
            and following.token_type == TokenType.EQ
            and index + 2 < len(words)
            and words[index + 2].token_type in (TokenType.VAR, TokenType.NUMBER)
        ):
            name = words[index + 2]
            edits.append((following.start, following.end + 1, '('))
            edits.append((name.end + 1, name.end + 1, ')'))
            index += 3
            continue
        index += 1

    for start, end, replacement in reversed(edits):
        sql = sql[:start] + replacement + sql[end:]
    return sql


def _extract_blocks(sql: str) -> tuple[str, list[str]]:
    """Split out the outermost blocks, returning the SQL around them and each block's body.

    Each outermost BEGIN...END, BEGIN TRY...END TRY or BEGIN CATCH...END CATCH is replaced by a
    placeholder statement. Every token outside the blocks stays in the returned SQL, and every
    token inside one lands in exactly one body. CASE...END is matched so its END never closes a
    block.
    """
    words = SqlglotTSQL.tokenize(sql)
    outer: list[str] = []
    bodies: list[str] = []
    stack: list[str] = []
    paren_depth = 0
    outer_start = 0
    body_start = 0
    index = 0
    while index < len(words):
        word = words[index]
        following = words[index + 1].text if index + 1 < len(words) else ''
        index += 1
        if word.token_type == TokenType.L_PAREN:
            paren_depth += 1
        elif word.token_type == TokenType.R_PAREN:
            paren_depth -= 1
        elif word.text == 'CASE':
            stack.append('CASE')
        elif word.text == 'BEGIN' and following not in _NON_BLOCK_BEGIN_SUFFIXES:
            if paren_depth:
                raise _Unverifiable('BEGIN inside parentheses')
            kind = following if following in _TRY_CATCH else 'BEGIN'
            opener_end = words[index].end if kind in _TRY_CATCH else word.end
            if kind in _TRY_CATCH:
                index += 1
            if not stack:
                outer.append(sql[outer_start : word.start])
                body_start = opener_end + 1
            stack.append(kind)
        elif word.text == 'END':
            if not stack:
                raise _Unverifiable('END without BEGIN')
            kind = stack.pop()
            if kind == 'BEGIN' and words[index - 2].text == 'BEGIN':
                raise _Unverifiable('empty BEGIN...END block')
            closer_end = word.end
            if kind in _TRY_CATCH:
                if following != kind:
                    raise _Unverifiable(f'BEGIN {kind} closed without END {kind}')
                closer_end = words[index].end
                index += 1
            if kind != 'CASE' and not stack:
                bodies.append(sql[body_start : word.start])
                outer.append(_BLOCK_PLACEHOLDER)
                outer_start = closer_end + 1
    if any(kind != 'CASE' for kind in stack):
        raise _Unverifiable('block without END')
    outer.append(sql[outer_start:])
    return ''.join(outer), bodies


class _StatementSplitter:
    """Splits SQL that contains no blocks into checkable pieces."""

    def __init__(self, sql: str):
        self.sql = sql
        self.words = SqlglotTSQL.tokenize(sql)
        self.boundaries = self._find_boundaries()
        self.boundary_set = frozenset(self.boundaries)
        # An ordinary statement never extends past one of these, so sqlglot is only ever given
        # one statement at a time and every statement starts where this module can see it.
        self.hard_boundaries = [
            b
            for b in self.boundaries
            if self.words[b].text in _HARD_STATEMENT_START_KEYWORDS
            or self.words[b].token_type == TokenType.SEMICOLON
        ]

    def _find_boundaries(self) -> list[int]:
        """Return the indices of words where a new statement may begin.

        These are statement-start keywords, labels and semicolons outside parentheses and
        CASE...END. Keywords in string literals, quoted identifiers and comments are never
        boundaries, since they are not words of their own.
        """
        boundaries = []
        paren_depth = 0
        case_depth = 0
        for index, word in enumerate(self.words):
            if word.token_type == TokenType.L_PAREN:
                paren_depth += 1
            elif word.token_type == TokenType.R_PAREN:
                paren_depth -= 1
            elif word.text == 'CASE':
                case_depth += 1
            elif word.text == 'END' and case_depth:
                case_depth -= 1
            elif (
                index > 0
                and paren_depth == 0
                and case_depth == 0
                and (
                    word.token_type == TokenType.SEMICOLON
                    or word.text in STATEMENT_START_KEYWORDS
                    or self._is_label(index)
                )
            ):
                boundaries.append(index)
        if len(boundaries) > _MAX_STATEMENT_BOUNDARIES:
            raise _Unverifiable('too many statements')
        return boundaries

    def split(self) -> list[Expr]:
        pieces: list[Expr] = []
        index = 0
        while index < len(self.words):
            if self.words[index].token_type == TokenType.SEMICOLON:
                index += 1
                continue
            statement = self._utility_statement(index) or self._ordinary_statement(index)
            index, found = statement
            pieces.extend(found)
        return pieces

    # ─── helpers ─────────────────────────────────────────────────────────────

    def _text(self, start: int, end: int) -> str:
        """Return the source text from word `start` up to, not including, word `end`."""
        stop = self.words[end].start if end < len(self.words) else len(self.sql)
        return self.sql[self.words[start].start : stop]

    def _word(self, index: int) -> str:
        return self.words[index].text if index < len(self.words) else ''

    def _is_variable(self, index: int) -> bool:
        text = self._word(index)
        return text.startswith('@') and not text.startswith('@@') and len(text) > 1

    def _is_name(self, index: int) -> bool:
        return index < len(self.words) and self.words[index].token_type == TokenType.VAR

    def _is_label(self, index: int) -> bool:
        return (
            self._is_name(index)
            and index + 1 < len(self.words)
            and self.words[index + 1].token_type == TokenType.COLON
        )

    def _next_boundary(self, index: int) -> int:
        position = bisect.bisect_right(self.boundaries, index)
        return self.boundaries[position] if position < len(self.boundaries) else len(self.words)

    def _is_statement_end(self, index: int) -> bool:
        return index >= len(self.words) or index in self.boundary_set

    def _expressions(self, start: int, end: int) -> exp.Select:
        """Parse words `start` up to `end` as a list of expressions, returned as a SELECT."""
        if start >= end:
            raise _Unverifiable('missing expression')
        parsed = SqlglotTSQL.parse(f'SELECT {self._text(start, end)}')
        if parsed is None or len(parsed) != 1 or not isinstance(parsed[0], exp.Select):
            raise _Unverifiable('not an expression list')
        select = parsed[0]
        if {key for key, value in select.args.items() if value} != {'expressions'} or any(
            isinstance(e, exp.Alias) for e in select.expressions
        ):
            raise _Unverifiable('not an expression list')
        return select

    def _condition(self, start: int, end: int) -> exp.Select:
        """Parse words `start` up to `end` as a condition, returned as `SELECT 1 WHERE ...`."""
        if start >= end:
            raise _Unverifiable('missing condition')
        parsed = SqlglotTSQL.parse(f'SELECT 1 WHERE {self._text(start, end)}')
        if parsed is None or len(parsed) != 1 or not isinstance(parsed[0], exp.Select):
            raise _Unverifiable('not a condition')
        select = parsed[0]
        if {key for key, value in select.args.items() if value} != {'expressions', 'where'}:
            raise _Unverifiable('not a condition')
        return select

    # ─── statements ──────────────────────────────────────────────────────────

    def _ordinary_statement(self, index: int) -> tuple[int, list[Expr]]:
        """Parse the longest run from `index` to a possible boundary that is one statement."""
        position = bisect.bisect_right(self.hard_boundaries, index)
        limit = (
            self.hard_boundaries[position]
            if position < len(self.hard_boundaries)
            else len(self.words)
        )
        ends = [b for b in self.boundaries if index < b < limit] + [limit]
        for end in reversed(ends):
            parsed = SqlglotTSQL.parse(self._text(index, end))
            if parsed is not None and len(parsed) == 1:
                return end, parsed
        raise _Unverifiable('statement does not parse')

    def _utility_statement(self, index: int) -> tuple[int, list[Expr]] | None:
        """Match a statement sqlglot does not model, or return None if it is not one."""
        keyword = self._word(index)
        end = self._next_boundary(index)
        if self._is_label(index):
            return index + 2, []
        if keyword in ('IF', 'WHILE'):
            return end, [self._condition(index + 1, end)]
        if keyword in ('ELSE', 'BREAK', 'CONTINUE'):
            return index + 1, []
        if keyword == 'GOTO':
            if not self._is_name(index + 1):
                raise _Unverifiable('GOTO without a label')
            return index + 2, []
        if keyword == 'PRINT':
            select = self._expressions(index + 1, end)
            if len(select.expressions) != 1:
                raise _Unverifiable('PRINT takes one expression')
            return end, [select]
        if keyword in ('RETURN', 'THROW'):
            if end == index + 1:
                return end, []
            select = self._expressions(index + 1, end)
            if len(select.expressions) != (1 if keyword == 'RETURN' else 3):
                raise _Unverifiable(f'wrong number of {keyword} arguments')
            return end, [select]
        if keyword == 'RAISERROR':
            return self._raiserror(index)
        if keyword == 'SET':
            return self._set(index, end)
        if keyword == 'DECLARE':
            return self._declare_cursor(index)
        if keyword in ('OPEN', 'CLOSE', 'DEALLOCATE'):
            return self._cursor_statement(index + 1)
        if keyword == 'FETCH':
            return self._fetch(index)
        return None

    def _raiserror(self, index: int) -> tuple[int, list[Expr]]:
        """RAISERROR ( msg, severity, state [, argument ...] ) [ WITH NOWAIT | SETERROR ]."""
        if index + 1 >= len(self.words) or self.words[index + 1].token_type != TokenType.L_PAREN:
            raise _Unverifiable('RAISERROR without parentheses')
        close = _matching_paren(self.words, index + 1)
        if close is None:
            raise _Unverifiable('unclosed RAISERROR')
        select = self._expressions(index + 2, close)
        if len(select.expressions) < 3:
            raise _Unverifiable('too few RAISERROR arguments')
        position = close + 1
        if self._word(position) == 'WITH':
            position += 1
            while self._word(position) in _RAISERROR_OPTIONS:
                position += 1
                if self._word(position) != ',':
                    break
                position += 1
            else:
                raise _Unverifiable('RAISERROR option not allowed')
        if not self._is_statement_end(position):
            raise _Unverifiable('unexpected text after RAISERROR')
        return position, [select]

    def _set(self, index: int, end: int) -> tuple[int, list[Expr]] | None:
        """Match a SET statement, or return None for a variable assignment sqlglot parses.

        Session options are only allowed from the lists above, so sqlglot never decides which
        options a read-only batch may change.
        """
        words = [self._word(i) for i in range(index + 1, end)]
        if self._is_variable(index + 1):
            if (
                len(words) >= 3
                and words[1] in _COMPOUND_ASSIGNMENT_OPERATORS
                and words[2] == '='
                and self.words[index + 2].end + 1 == self.words[index + 3].start
            ):
                return end, [self._expressions(index + 4, end)]
            return None
        if words[:3] == ['TRANSACTION', 'ISOLATION', 'LEVEL']:
            if tuple(words[3:]) in _ISOLATION_LEVELS:
                return end, []
            raise _Unverifiable('SET option not allowed')
        if len(words) >= 2 and words[-1] in ('ON', 'OFF') and _is_session_option_list(words[:-1]):
            return end, []
        if (
            words
            and words[0] in _SESSION_VALUE_OPTIONS
            and self._is_session_value(words[0], index + 2, end)
        ):
            return end, []
        raise _Unverifiable('SET option not allowed')

    def _is_session_value(self, option: str, start: int, end: int) -> bool:
        """Return whether words `start` up to `end` are a valid value for a session option."""
        if end - start == 1 and self._is_variable(start):
            return True
        types = [self.words[i].token_type for i in range(start, end)]
        texts = [self.words[i].text for i in range(start, end)]
        if texts and texts[0] == '-' and option in ('LOCK_TIMEOUT', 'DEADLOCK_PRIORITY'):
            types, texts = types[1:], texts[1:]
        if len(texts) != 1:
            return False
        if option == 'LANGUAGE':
            return types[0] in (TokenType.VAR, TokenType.IDENTIFIER) or types[0] in _STRING_TYPES
        if option == 'DATEFORMAT':
            return texts[0] in _DATE_FORMATS or types[0] in _STRING_TYPES
        if option == 'DEADLOCK_PRIORITY' and texts[0] in ('LOW', 'NORMAL', 'HIGH'):
            return True
        return types[0] == TokenType.NUMBER

    def _declare_cursor(self, index: int) -> tuple[int, list[Expr]] | None:
        """Match DECLARE name [INSENSITIVE] [SCROLL] CURSOR [options] FOR, before its SELECT."""
        if not self._is_name(index + 1):
            return None
        position = index + 2
        while self._word(position) in ('INSENSITIVE', 'SCROLL'):
            position += 1
        if self._word(position) != 'CURSOR':
            return None
        position += 1
        while self._word(position) in _CURSOR_OPTIONS:
            position += 1
        if self._word(position) != 'FOR':
            raise _Unverifiable('cursor declaration not allowed')
        return position + 1, []

    def _cursor_statement(self, position: int) -> tuple[int, list[Expr]] | None:
        """Match the cursor name after OPEN, CLOSE or DEALLOCATE, or after FETCH ... FROM."""
        if self._word(position) == 'GLOBAL':
            position += 1
        if not (self._is_name(position) or self._is_variable(position)):
            return None
        position += 1
        if not self._is_statement_end(position):
            return None
        return position, []

    def _fetch(self, index: int) -> tuple[int, list[Expr]] | None:
        """FETCH [direction] [FROM] cursor [INTO @variable, ...]."""
        position = index + 1
        if self._word(position) in _FETCH_DIRECTIONS:
            position += 1
        elif self._word(position) in ('ABSOLUTE', 'RELATIVE'):
            position += 1
            if self._word(position) == '-':
                position += 1
            if not (
                self._is_variable(position)
                or (
                    position < len(self.words)
                    and self.words[position].token_type == TokenType.NUMBER
                )
            ):
                return None
            position += 1
        if self._word(position) == 'FROM':
            position += 1
        if self._word(position) == 'GLOBAL':
            position += 1
        if not (self._is_name(position) or self._is_variable(position)):
            return None
        position += 1
        if self._word(position) == 'INTO':
            position += 1
            while self._is_variable(position):
                position += 1
                if self._word(position) != ',':
                    break
                position += 1
            else:
                return None
        if not self._is_statement_end(position):
            return None
        return position, []


def _is_session_option_list(words: list[str]) -> bool:
    """Return whether words are `option [, option ...]` naming allowed session options.

    STATISTICS options may share one STATISTICS keyword, as in `STATISTICS IO, TIME`.
    """
    position = 0
    statistics = False
    while position < len(words):
        if words[position] == 'STATISTICS' and position + 1 < len(words):
            statistics = True
            position += 1
        if statistics and words[position] in _STATISTICS_OPTIONS:
            position += 1
        elif words[position] in _SESSION_ON_OFF_OPTIONS:
            statistics = False
            position += 1
        else:
            return False
        if position < len(words):
            if words[position] != ',':
                return False
            position += 1
            if position == len(words):
                return False
    return True

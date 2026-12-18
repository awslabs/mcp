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

"""Database query operations for S3 Tables MCP Server.

This module provides functions for executing queries against S3 Tables using Athena.
It handles query execution, result retrieval, and proper formatting of responses.
"""

import re
import sqlparse
from .engines.pyiceberg import PyIcebergConfig, PyIcebergEngine
from importlib.metadata import PackageNotFoundError, version
from sqlparse import tokens as T
from typing import Any, Dict, List, Optional


WRITE_OPERATIONS = {
    'ADD',
    'ALTER',
    'ANALYZE',
    'BEGIN',
    'COMMIT',
    'COPY',
    'CREATE',
    'DELETE',
    'DROP',
    'EXPORT',
    'GRANT',
    'IMPORT',
    'INSERT',
    'LOAD',
    'LOCK',
    'MERGE',
    'MSCK',
    'REDUCE',
    'REFRESH',
    'REPLACE',
    'RESET',
    'REVOKE',
    'ROLLBACK',
    'SET',
    'START',
    'TRUNCATE',
    'UNCACHE',
    'UNLOCK',
    'UPDATE',
    'UPSERT',
    'VACUUM',
    'VALUES',
    'WRITE',
}

# Functions that query_database may call. This is an allowlist: Daft also ships
# functions that read or write the local filesystem or the network (for example
# read_csv, read_parquet, read_json, url_download, url_upload, file, *_file,
# image_*, tokenize_*), and any function not listed here is rejected. Only add
# functions that are pure computations over their arguments.
ALLOWED_SQL_FUNCTIONS = frozenset(
    {
        # Aggregates
        'avg',
        'bool_and',
        'bool_or',
        'count',
        'count_distinct',
        'max',
        'mean',
        'min',
        'product',
        'stddev',
        'stddev_samp',
        'sum',
        # Window functions
        'dense_rank',
        'lag',
        'lead',
        'rank',
        'row_number',
        # Math
        'abs',
        'arccos',
        'arccosh',
        'arcsin',
        'arcsinh',
        'arctan',
        'arctan2',
        'arctanh',
        'atan2',
        'cbrt',
        'ceil',
        'clip',
        'cos',
        'cosh',
        'cot',
        'csc',
        'degrees',
        'exp',
        'expm1',
        'fill_nan',
        'floor',
        'is_inf',
        'is_nan',
        'ln',
        'log',
        'log10',
        'log1p',
        'log2',
        'negate',
        'not_nan',
        'pow',
        'power',
        'radians',
        'round',
        'sec',
        'sign',
        'sin',
        'sinh',
        'sqrt',
        'tan',
        'tanh',
        # Strings
        'capitalize',
        'concat',
        'contains',
        'count_matches',
        'ends_with',
        'find',
        'ilike',
        'left',
        'length',
        'length_bytes',
        'like',
        'lower',
        'lpad',
        'lstrip',
        'normalize',
        'regexp_count',
        'regexp_extract',
        'regexp_extract_all',
        'regexp_match',
        'regexp_replace',
        'regexp_split',
        'repeat',
        'replace',
        'reverse',
        'right',
        'rpad',
        'rstrip',
        'split',
        'starts_with',
        'substr',
        'to_string',
        'upper',
        'utf8_contains',
        # Null handling and conversion
        'coalesce',
        'hash',
        # Dates and times
        'date',
        'day',
        'day_of_month',
        'day_of_week',
        'day_of_year',
        'extract',
        'hour',
        'microsecond',
        'millisecond',
        'minute',
        'month',
        'nanosecond',
        'quarter',
        'second',
        'strftime',
        'time',
        'to_date',
        'to_datetime',
        'to_unix_epoch',
        'total_days',
        'total_hours',
        'total_microseconds',
        'total_milliseconds',
        'total_minutes',
        'total_nanoseconds',
        'total_seconds',
        'truncate',
        'unix_date',
        'week_of_year',
        'year',
        # Lists, structs and maps
        'array_to_string',
        'element',
        'explode',
        'list_append',
        'list_bool_and',
        'list_bool_or',
        'list_chunk',
        'list_count',
        'list_count_distinct',
        'list_distinct',
        'list_fill',
        'list_get',
        'list_join',
        'list_map',
        'list_max',
        'list_mean',
        'list_min',
        'list_sort',
        'list_sum',
        'list_value_counts',
        'map_extract',
        'map_get',
        'slice',
        'struct',
        'struct_extract',
        'struct_get',
        'unnest',
    }
)

# SQL syntax that is written like a call but is not a Daft function: CAST forms and
# type names that take arguments, e.g. CAST(x AS DECIMAL(10, 2)).
_CALL_LIKE_SYNTAX = frozenset(
    {'cast', 'char', 'decimal', 'numeric', 'timestamp', 'try_cast', 'varchar'}
)

# Keywords that may be directly followed by '(' without being a function call,
# e.g. IN (...), OVER (...), AS (...) in a CTE, FROM (subquery).
_PAREN_KEYWORDS = frozenset(
    {
        'ALL',
        'AND',
        'ANY',
        'AS',
        'BETWEEN',
        'CASE',
        'DISTINCT',
        'ELSE',
        'EXCEPT',
        'EXISTS',
        'FILTER',
        'FROM',
        'GROUP BY',
        'HAVING',
        'IN',
        'INTERSECT',
        'IS',
        'LIMIT',
        'NOT',
        'OFFSET',
        'ON',
        'OR',
        'ORDER BY',
        'OVER',
        'PARTITION BY',
        'SELECT',
        'SOME',
        'THEN',
        'UNION',
        'UNION ALL',
        'USING',
        'WHEN',
        'WHERE',
    }
)

# Keywords that end a FROM/JOIN clause at the current parenthesis depth.
_CLAUSE_KEYWORDS = frozenset(
    {
        'EXCEPT',
        'GROUP BY',
        'HAVING',
        'INTERSECT',
        'LIMIT',
        'OFFSET',
        'ON',
        'ORDER BY',
        'QUALIFY',
        'SELECT',
        'UNION',
        'UNION ALL',
        'USING',
        'WHERE',
        'WINDOW',
        'WITH',
    }
)


def _get_query_operations(query: str) -> set:
    """Extract all top-level SQL operations from the query as a set."""
    parsed = sqlparse.parse(query)
    operations = set()
    for stmt in parsed:
        tokens = [token.value.upper() for token in stmt.tokens if not token.is_whitespace]
        for token in tokens:
            if token.isalpha():
                operations.add(token)
    return operations


def _keyword_name(token) -> str:
    """Return a keyword's normalized name with internal whitespace collapsed."""
    return ' '.join(token.normalized.upper().split())


def _identifier_name(token) -> str:
    """Return a name or quoted identifier without quotes, lowercased."""
    value = token.value
    if len(value) >= 2 and value[0] == value[-1] and value[0] in '"`':
        value = value[1:-1]
    return value.lower()


def _keyword_of(token) -> str:
    """Return the keyword a token stands for, or '' if it is not a keyword.

    sqlparse lexes a keyword written directly before '(' (e.g. OVER(, EXISTS(,
    JOIN() as a Name, so unquoted names spelled like a known keyword count too.
    """
    if token.ttype in T.Keyword:
        return _keyword_name(token)
    if token.ttype in T.Name:
        name = token.value.upper()
        # Multi-word joins (LEFT JOIN, ...) are always Keyword tokens; only a bare
        # JOIN( is lexed as a Name. Match it exactly so functions such as list_join
        # are still checked against the allowlist. sqlparse never lexes APPLY (as in
        # CROSS APPLY / OUTER APPLY, which Daft's parser accepts) as a keyword.
        if (
            name in _PAREN_KEYWORDS
            or name in _CLAUSE_KEYWORDS
            or name == 'JOIN'
            or name == 'APPLY'
        ):
            return name
    return ''


def _is_join(name: str) -> bool:
    """Whether a keyword introduces another table: any JOIN, or APPLY."""
    return name.endswith('JOIN') or name == 'APPLY'


def _is_structural_keyword(name: str) -> bool:
    """Whether a keyword changes clause or parenthesis handling in the checks below."""
    return name in _CLAUSE_KEYWORDS or name in _PAREN_KEYWORDS or name == 'FROM' or _is_join(name)


def _expects_name(previous, clause: Optional[str]) -> bool:
    """Whether the token after `previous` is in a position where Daft expects a name."""
    if previous is None:
        return False
    keyword = _keyword_of(previous)
    return (
        keyword in ('AS', 'FROM', 'LATERAL')
        or _is_join(keyword)
        or previous.match(T.Punctuation, '.')
        or (previous.match(T.Punctuation, ',') and clause == 'FROM')
    )


def _starts_select(previous) -> bool:
    """Whether a SELECT after `previous` really starts a new SELECT at this depth."""
    if (
        previous is None
        or previous.match(T.Punctuation, '(')
        or previous.match(T.Punctuation, ')')
    ):
        return True
    return _keyword_of(previous) in (
        'UNION',
        'UNION ALL',
        'INTERSECT',
        'EXCEPT',
        'ALL',
        'DISTINCT',
    )


def _is_callable_token(token) -> bool:
    """Whether a token directly before '(' would be treated as a function name."""
    return (
        token.ttype in T.Name or token.ttype in T.Keyword or token.ttype in T.Literal.String.Symbol
    )


# Shapes every non-comment token must have. sqlparse sometimes folds several
# characters into one token (e.g. '[...]' as a name, '+--' as an operator) that
# Daft's parser splits differently, hiding code from the checks below. Requiring
# each token to look like a plain identifier, keyword, literal, number, operator
# or punctuation rejects such tokens, including ones not yet known.
_SAFE_NAME = re.compile(r'[^\W\d]\w*(?:[ \t\r\n]+[^\W\d]\w*)*\Z')
_SAFE_SINGLE_QUOTED = re.compile(r"'(?:[^'\\]|'')*'\Z")
_SAFE_DOUBLE_QUOTED = re.compile(r'"(?:[^"]|"")*"\Z')
_SAFE_NUMBER = re.compile(r'-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?\Z|0[xX][0-9a-fA-F]+\Z')
_SAFE_OPERATORS = frozenset({'+', '-', '*', '/', '%', '||'})
_SAFE_COMPARISONS = frozenset({'=', '<', '>', '<=', '>=', '<>', '!='})
_SAFE_PUNCTUATION = frozenset({'(', ')', ',', '.', ';', '::'})


def _has_safe_shape(token) -> bool:
    """Whether a non-whitespace, non-comment token has an expected, unfolded shape."""
    ttype, value = token.ttype, token.value
    if ttype in T.Keyword.TZCast:
        # Only AT TIME ZONE '<zone>'; the WITH' form folds in a stray quote.
        return (
            re.fullmatch(
                r"AT[ \t\r\n]+TIME[ \t\r\n]+ZONE[ \t\r\n]+'[^'\\]+'", value, re.IGNORECASE
            )
            is not None
        )
    if ttype in T.Keyword or ttype in T.Name:
        return _SAFE_NAME.match(value) is not None
    if ttype in T.Literal.String.Symbol:
        return _SAFE_DOUBLE_QUOTED.match(value) is not None
    if ttype in T.Literal.String.Single:
        return _SAFE_SINGLE_QUOTED.match(value) is not None
    if ttype in T.Literal.Number:
        return _SAFE_NUMBER.match(value) is not None
    if ttype is T.Operator:
        return value in _SAFE_OPERATORS
    if ttype in T.Operator.Comparison:
        # Symbols such as <=, or words such as LIKE, ILIKE, NOT LIKE.
        return value in _SAFE_COMPARISONS or _SAFE_NAME.match(value) is not None
    if ttype in T.Punctuation:
        return value in _SAFE_PUNCTUATION
    if ttype in T.Wildcard:
        return value == '*'
    return False


def _validate_read_only_query(query: str) -> None:
    """Reject anything other than a single SELECT over catalog tables.

    The checks are an allowlist and fail closed:
    - exactly one statement, and it must be a SELECT (optionally with a CTE);
    - every function call must be in ALLOWED_SQL_FUNCTIONS, which blocks Daft's
      file and network functions (read_csv, url_download, url_upload, ...) in any
      position, including quoted names and calls split by comments;
    - no string literal may appear as a table reference in FROM or JOIN, because
      Daft reads a quoted path there as a file;
    - no syntax that sqlparse and Daft tokenize differently: backslashes in string
      literals, '#' comments, dollar-quoted strings, '[...]' and unrecognized
      characters.

    sqlparse is a different lexer from Daft's parser (sqlparser-rs). Wherever
    sqlparse folds several characters into one token that Daft would parse as
    code, the calls inside are invisible to these checks. The lexer differences
    rejected above are deliberate and must be kept up to date when sqlparse or
    Daft is upgraded.
    """
    statements = [
        stmt
        for stmt in sqlparse.parse(query)
        if any(
            not token.is_whitespace and token.ttype not in T.Comment for token in stmt.flatten()
        )
    ]
    if len(statements) != 1:
        raise ValueError('Read-only queries must contain exactly one SQL statement')
    statement = statements[0]
    if statement.get_type() != 'SELECT':
        raise ValueError('Only SELECT queries are allowed in read-only queries')

    # One entry per open parenthesis: the clause at that depth, or 'CALL' inside
    # function-call arguments. In 'CALL' mode FROM is part of the call, as in
    # EXTRACT(year FROM d), so it does not start a table list. ON and USING end a
    # FROM clause because what follows them is a join condition, not a table.
    clause_stack: List[Optional[str]] = [None]
    # A second, simpler record per parenthesis depth: whether a FROM list has been
    # opened (by FROM, a JOIN or APPLY) and not closed by ')' or a new SELECT. It does
    # not depend on reading clause keywords correctly, so a word that Daft treats as a
    # column but these checks read as a clause keyword (e.g. "ON t.a = offset, ...")
    # cannot hide a table that follows a comma.
    from_open: List[bool] = [False]
    # Whether `previous` was a FROM that opened a table list.
    previous_opened_from = False
    opened_from_before_name = False
    previous = None
    # The last few significant tokens, oldest first; recent[-1] is `previous`.
    recent: List[Any] = []
    for token in statement.flatten():
        if token.is_whitespace:
            # Daft accepts only ASCII whitespace; sqlparse also accepts e.g. U+00A0.
            if token.value.strip(' \t\r\n'):
                raise ValueError('Only ASCII whitespace is allowed in read-only queries')
            continue
        if token.ttype in T.Comment:
            comment = token.value
            if comment.startswith('#'):
                raise ValueError("'#' comments are not allowed in read-only queries")
            # sqlparse ends '--' comments at '\r' and block comments at the first
            # '*/'; Daft ends '--' only at '\n' and nests block comments. Either
            # difference can hide code from these checks.
            if '\r' in comment or (comment.startswith('/*') and '/*' in comment[2:]):
                raise ValueError('Unsupported comment syntax in read-only queries')
            continue
        if token.ttype in T.Error:
            raise ValueError(f'Unrecognized SQL syntax in read-only query: {token.value!r}')
        if token.value.startswith('$'):
            raise ValueError('Dollar-quoted strings and parameters are not allowed')
        if token.value.startswith('['):
            # sqlparse lexes '[...]' as one bracket-quoted name, but Daft parses it
            # as an array literal and evaluates the expressions inside it.
            raise ValueError("'[' is not allowed in read-only queries")
        if token.ttype in T.Literal.String and '\\' in token.value:
            raise ValueError('Backslashes are not allowed in string literals')
        if token.ttype not in T.Literal.String and ('#' in token.value or '\u00b4' in token.value):
            # sqlparse lexes a bare '#' as an operator and U+00B4-quoted text as one name;
            # neither matches how Daft tokenizes them.
            raise ValueError("'#' and '\u00b4' are not allowed outside string literals")
        if token.ttype in T.Keyword.TZCast and not token.value.upper().startswith('AT'):
            # sqlparse folds "WITH' TIME ZONE '...'" into one token, including a stray
            # quote that Daft reads as the start of a string. AT TIME ZONE 'x' is safe.
            raise ValueError('Unsupported time zone syntax in read-only queries')

        if not _has_safe_shape(token):
            raise ValueError(f'Unsupported SQL syntax in read-only query: {token.value!r}')
        if token.ttype in T.Keyword and _keyword_name(token) == 'TABLE':
            # "TABLE <name>" is a query body in Daft's parser, and its name may be a
            # string literal; read-only queries never need it.
            raise ValueError('TABLE is not allowed in read-only queries; quote the name')
        if token.ttype in T.Name and token.value.upper() == 'TOP':
            # Daft reads "SELECT TOP n ..." as a row limit that sqlparse does not know,
            # so the select-list checks below would start at the wrong token.
            raise ValueError(
                'TOP is not allowed in read-only queries; use LIMIT or quote the name'
            )
        if (
            _keyword_of(token) == 'AS'
            and previous is not None
            and _keyword_of(previous) in ('SELECT', 'ALL', 'DISTINCT')
        ):
            raise ValueError('SELECT AS is not allowed in read-only queries')
        if (
            token.match(T.Punctuation, '.')
            and previous is not None
            and _is_structural_keyword(_keyword_of(previous))
        ):
            raise ValueError(f'Keyword {_keyword_of(previous)} cannot be used as a name; quote it')

        if (
            token.ttype in T.Literal.String
            and token.ttype not in T.Literal.String.Symbol
            and previous is not None
            and previous.match(T.Punctuation, '.')
        ):
            # Daft accepts 'x' as part of a dotted name, so x.'/path' can be a table.
            raise ValueError('String literals cannot be used as names in read-only queries')

        # Whether this token is where Daft's parser expects a table: right after FROM,
        # a JOIN or APPLY, or after a comma while a FROM list is open.
        table_position = previous is not None and (
            previous_opened_from
            or _is_join(_keyword_of(previous))
            or (previous.match(T.Punctuation, ',') and from_open[-1])
        )
        if (
            token.ttype in T.Literal.String
            and token.ttype not in T.Literal.String.Symbol
            and table_position
        ):
            raise ValueError('String literals cannot be used as tables in read-only queries')

        if token.match(T.Punctuation, '('):
            is_call = False
            if previous is not None and _is_callable_token(previous):
                keyword = _keyword_of(previous)
                if keyword in _PAREN_KEYWORDS or _is_join(keyword):
                    pass
                elif _identifier_name(previous) in ALLOWED_SQL_FUNCTIONS | _CALL_LIKE_SYNTAX:
                    is_call = True
                else:
                    raise ValueError(
                        f'Function not allowed in read-only queries: {_identifier_name(previous)}'
                    )
            name_in_table_position = len(recent) >= 2 and (
                _is_join(_keyword_of(recent[-2]))
                or (_keyword_of(recent[-2]) == 'FROM' and opened_from_before_name)
                or (recent[-2].match(T.Punctuation, ',') and from_open[-1])
            )
            if is_call and (clause_stack[-1] == 'FROM' or name_in_table_position):
                # Daft treats name(...) in a table position as a table function, which
                # may read files. Allowed scalar names must not become table sources.
                raise ValueError(
                    f'Table functions are not allowed in read-only queries: {_identifier_name(previous)}'
                )
            if is_call:
                clause_stack.append('CALL')
                from_open.append(False)
            elif clause_stack[-1] == 'FROM' or table_position:
                # Parentheses in a table list, e.g. FROM ('path') or FROM (t JOIN u ...),
                # still hold tables. A subquery resets this when its SELECT is seen.
                clause_stack.append('FROM')
                from_open.append(True)
            else:
                clause_stack.append(None)
                from_open.append(False)
        elif token.match(T.Punctuation, ',') and clause_stack[-1] in ('ON', 'USING'):
            # After a join condition, a comma starts another table in the FROM list.
            clause_stack[-1] = 'FROM'
        elif token.match(T.Punctuation, ')'):
            if len(clause_stack) == 1:
                raise ValueError('Unbalanced parentheses in read-only query')
            clause_stack.pop()
            from_open.pop()
        elif _keyword_of(token):
            name = _keyword_of(token)
            if name == 'ON' and previous is not None and _keyword_of(previous) == 'DISTINCT':
                # Not needed for read-only queries, and its parenthesized list
                # complicates the select-list checks.
                raise ValueError('DISTINCT ON is not allowed in read-only queries')
            if _is_structural_keyword(name) and _expects_name(previous, clause_stack[-1]):
                # Daft accepts any word as a name in these positions (e.g. "AS where",
                # "s.where", "FROM where" for a CTE called where), but these checks
                # would read it as a clause keyword and stop tracking the FROM list.
                raise ValueError(f'Keyword {name} cannot be used as a name; quote it')
            if name == 'FROM' and previous is not None and _keyword_of(previous) == 'DISTINCT':
                # Daft 0.7.1 does not support IS [NOT] DISTINCT FROM, and "DISTINCT FROM"
                # is otherwise how "SELECT is DISTINCT FROM '<path>'" (column "is", alias
                # DISTINCT) hides a real FROM clause, so reject the sequence outright.
                raise ValueError('IS [NOT] DISTINCT FROM is not supported in read-only queries')
            if name in ('GROUP BY', 'ORDER BY') and token.ttype in T.Keyword:
                # sqlparse folds these into one keyword token, which Daft never reads
                # as a table name unless it directly follows ',' or '(' in a FROM list.
                # Elsewhere it ends the FROM list, so commas after it separate
                # expressions, not tables.
                if (
                    from_open[-1]
                    and previous is not None
                    and (previous.match(T.Punctuation, ',') or previous.match(T.Punctuation, '('))
                ):
                    raise ValueError(f'Keyword {name} cannot be used as a name; quote it')
                from_open[-1] = False
            # A SELECT or WITH inside call arguments starts a subquery, so leave call mode.
            if clause_stack[-1] != 'CALL' or name in ('SELECT', 'WITH'):
                if name == 'FROM' or _is_join(name):
                    clause_stack[-1] = 'FROM'
                    from_open[-1] = True
                elif name in _CLAUSE_KEYWORDS:
                    clause_stack[-1] = name
                if name == 'SELECT' and _starts_select(previous):
                    from_open[-1] = False
        elif (
            token.ttype in T.Literal.String
            and token.ttype not in T.Literal.String.Symbol
            and clause_stack[-1] == 'FROM'
        ):
            raise ValueError('String literals cannot be used as tables in read-only queries')

        opened_from_before_name = previous_opened_from
        previous_opened_from = (
            _keyword_of(token) == 'FROM' and clause_stack[-1] == 'FROM' and from_open[-1]
        )
        previous = token
        recent = (recent + [token])[-5:]

    if len(clause_stack) != 1:
        raise ValueError('Unbalanced parentheses in read-only query')


# _validate_read_only_query and the plan check in engines/pyiceberg.py were audited
# against how these exact versions tokenize and plan SQL.
AUDITED_PARSER_VERSIONS = {'sqlparse': '0.6.0', 'daft': '0.7.1'}


def _check_parser_versions() -> None:
    """Refuse queries if the installed parser versions differ from the audited ones."""
    for package, expected in AUDITED_PARSER_VERSIONS.items():
        try:
            installed = version(package)
        except PackageNotFoundError:
            installed = None
        if installed != expected:
            raise ValueError(
                f'query_database is disabled: {package} {installed} is installed, but the '
                f'read-only query guard was audited against {package} {expected}'
            )


async def query_database_resource(
    warehouse: str,
    region: str,
    namespace: str,
    query: str,
    catalog_name: str = 's3tablescatalog',
) -> Dict[str, Any]:
    """Execute a read-only query against a database using PyIceberg."""
    _check_parser_versions()
    operations = _get_query_operations(query)
    disallowed = operations & WRITE_OPERATIONS
    if disallowed:
        raise ValueError(f'Write operations are not allowed in read-only queries: {disallowed}')
    _validate_read_only_query(query)
    config = PyIcebergConfig(
        warehouse=warehouse,
        region=region,
        namespace=namespace,
        catalog_name=catalog_name,
    )
    engine = PyIcebergEngine(config)
    result = engine.execute_query(query)
    return result


async def append_rows_to_table_resource(
    warehouse: str,
    region: str,
    namespace: str,
    table_name: str,
    rows: list,
    catalog_name: str = 's3tablescatalog',
) -> Dict[str, Any]:
    """Append rows to an Iceberg table using PyIceberg."""
    config = PyIcebergConfig(
        warehouse=warehouse,
        region=region,
        namespace=namespace,
        catalog_name=catalog_name,
    )
    engine = PyIcebergEngine(config)
    engine.append_rows(table_name, rows)
    return {'status': 'success', 'rows_appended': len(rows)}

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

"""The read-only protector's interface to sqlglot.

This is the only module that relies on sqlglot behavior beyond its public parse and expression
APIs: tokenizer settings, how statements are laid out across its modules, and how it represents
syntax it does not model. If a sqlglot upgrade breaks the protector, the fix belongs here.

The dialect only adjusts the T-SQL tokenizer's tables, the same way sqlglot's own dialects
customize it. The parser is not modified.
"""

import logging
import re
from sqlglot import Expr, TokenType, exp
from sqlglot.dialects.tsql import TSQL
from typing import NamedTuple


# sqlglot warns on every Command fallback, and the protector tries many partial parses.
logging.getLogger('sqlglot').setLevel(logging.ERROR)


# Keywords sqlglot shares across dialects that T-SQL does not have. T-SQL allows these
# words as plain identifiers, such as a column named `Qualify`.
_NOT_TSQL_KEYWORDS = frozenset(
    """
    GLOB ILIKE LATERAL NOTNULL PARTITIONED_BY QUALIFY REGEXP RLIKE UNCACHE USING XOR
    """.split()
    + ['PARTITIONED BY']
)


class _ReadOnlyProtectorTSQL(TSQL):
    """T-SQL as sqlglot reads it, with two tokenizer changes."""

    class Tokenizer(TSQL.Tokenizer):
        """T-SQL tokenizer that keeps every keyword visible and knows a few more T-SQL words."""

        # A command such as PRINT or END at the start of a statement normally takes the rest of
        # the statement as one string token, hiding the keywords after it. The protector parses
        # those statements itself, so commands are tokenized like any other word.
        COMMANDS: set[TokenType] = set()

        # T-SQL operators and ISO type names that the T-SQL tokenizer does not know.
        KEYWORDS = {
            **{k: v for k, v in TSQL.Tokenizer.KEYWORDS.items() if k not in _NOT_TSQL_KEYWORDS},
            '!<': TokenType.GTE,
            '!>': TokenType.LTE,
            'NATIONAL CHARACTER VARYING': TokenType.NVARCHAR,
            'NATIONAL CHAR VARYING': TokenType.NVARCHAR,
            'NCHAR VARYING': TokenType.NVARCHAR,
            'NATIONAL CHARACTER': TokenType.NCHAR,
            'NATIONAL CHAR': TokenType.NCHAR,
            'BINARY VARYING': TokenType.VARBINARY,
        }


_DIALECT = _ReadOnlyProtectorTSQL()

# sqlglot defines every DDL, DML, transaction-control and procedure-execution node in these
# modules (CREATE, DROP, ALTER, INSERT, UPDATE, DELETE, MERGE, COMMIT, ROLLBACK, EXECUTE, USE,
# KILL, TRUNCATE, NEXT VALUE FOR, Command, ...), so nodes added in later releases are covered.
# Matching by module rather than by base class matters: `Drop` and `Alter` do not subclass
# `exp.DDL`.
_STATEMENT_MODULES = frozenset({'sqlglot.expressions.ddl', 'sqlglot.expressions.dml'})

_NAME_RE = re.compile(r'\w+')


class Word(NamedTuple):
    """A T-SQL token.

    `text` is the upper-cased source text, so a quoted form such as `[select]` never equals the
    keyword. A variable such as `@end` or `@@ROWCOUNT` is one word whose text starts with `@`.
    `end` is the offset of the last character.
    """

    token_type: TokenType
    text: str
    start: int
    end: int


class SqlglotTSQL:
    """Tokenizes and parses T-SQL for the read-only protector."""

    @staticmethod
    def tokenize(sql: str) -> list[Word]:
        """Split SQL into words. Raises if the SQL cannot be tokenized."""
        tokens = _DIALECT.tokenize(sql)

        def follows(index: int) -> bool:
            return index < len(tokens) and tokens[index].start == tokens[index - 1].end + 1

        words: list[Word] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            end = index
            # sqlglot splits a variable into its `@` signs followed by its name.
            if token.token_type == TokenType.PARAMETER:
                while follows(end + 1) and tokens[end + 1].token_type == TokenType.PARAMETER:
                    end += 1
                name = tokens[end + 1] if follows(end + 1) else None
                if name is not None and _NAME_RE.fullmatch(sql[name.start : name.end + 1]):
                    end += 1
            last = tokens[end]
            words.append(
                Word(
                    token.token_type,
                    sql[token.start : last.end + 1].upper(),
                    token.start,
                    last.end,
                )
            )
            index = end + 1
        return words

    @staticmethod
    def parse(sql: str) -> list[Expr] | None:
        """Parse SQL into statements, or return None unless sqlglot fully modelled all of it.

        sqlglot falls back to an opaque `Command` for syntax it does not model, so any parse
        containing one is rejected. A comment after the last semicolon is parsed as an empty
        `Semicolon` statement, which is dropped.
        """
        try:
            parsed = _DIALECT.parse(sql)
        except Exception:
            return None
        statements = [s for s in parsed if s is not None and not isinstance(s, exp.Semicolon)]
        if not statements:
            return None
        for statement in statements:
            if any(isinstance(node, exp.Command) for node in statement.walk()):
                return None
        return statements

    @staticmethod
    def is_statement_node(node: Expr) -> bool:
        """Return whether a node is a DDL, DML, transaction or procedure-execution statement."""
        return type(node).__module__ in _STATEMENT_MODULES

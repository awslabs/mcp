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

"""SQL protector that parses queries as T-SQL with sqlglot to verify they are read-only.

`tsql_batch` splits the batch into parsed pieces; this module decides whether each is a read.
"""

import re
from awslabs.mssql_mcp_server.sql_protector import (
    SqlProtectionError,
    SqlProtector,
    write_query_prohibited_key,
)
from awslabs.mssql_mcp_server.sqlglot_tsql import SqlglotTSQL
from awslabs.mssql_mcp_server.tsql_batch import STATEMENT_START_KEYWORDS, split_batch
from loguru import logger
from sqlglot import Expr, exp


query_not_verifiable_key = (
    'Your MCP tool only allows readonly query, and this query could not be verified as '
    'read-only. Use a single SELECT-style query.'
)

# Statement types allowed in a read-only batch. Anything else, including statements sqlglot does
# not model, is rejected.
_READONLY_STATEMENT_TYPES: tuple[type[Expr], ...] = (
    exp.Select,
    exp.SetOperation,  # UNION / INTERSECT / EXCEPT
    exp.Declare,
    exp.Set,  # only variable assignments: `tsql_batch` allowlists session-option SETs itself
)

# Statement nodes (see `SqlglotTSQL.is_statement_node`) that belong to the allowed DECLARE and
# SET statements. Every other statement node is rejected wherever it appears.
_ALLOWED_STATEMENT_NODES: tuple[type[Expr], ...] = (
    exp.Declare,
    exp.DeclareItem,
    exp.Set,
    exp.SetItem,
)

# Other nodes that write, change permissions, or are control flow `tsql_batch` handles itself.
_DENIED_NODE_TYPES: tuple[type[Expr], ...] = (
    exp.Into,  # SELECT ... INTO creates a table
    exp.Grant,
    exp.Revoke,
    exp.Analyze,
    exp.Lock,
    exp.StoredProcedure,
    exp.Block,
    exp.IfBlock,
    exp.WhileBlock,
)

# Rowset functions that reach external data sources or linked servers.
_READONLY_DENIED_FUNCTIONS = frozenset({'OPENROWSET', 'OPENDATASOURCE', 'OPENQUERY', 'OPENXML'})

# T-SQL reserved keywords (learn.microsoft.com/sql/t-sql/language-elements/reserved-keywords-transact-sql),
# minus niladic functions that are legitimately used unquoted (CURRENT_USER, USER, ...).
# SQL Server never accepts these as bare identifiers, so an unquoted identifier with one of
# these names means sqlglot read the batch differently from SQL Server: for example
# `SELECT 1\nDELETE FROM t\nCOMMIT` parses as `SELECT 1 AS DELETE FROM t AS COMMIT`.
_TSQL_RESERVED_KEYWORDS = frozenset(
    """
    ADD ALL ALTER AND ANY AS ASC AUTHORIZATION BACKUP BEGIN BETWEEN BREAK BROWSE BULK BY
    CASCADE CASE CHECK CHECKPOINT CLOSE CLUSTERED COLLATE COLUMN COMMIT COMPUTE CONSTRAINT
    CONTAINS CONTAINSTABLE CONTINUE CREATE CROSS CURRENT CURSOR DATABASE DBCC DEALLOCATE
    DECLARE DEFAULT DELETE DENY DESC DISK DISTINCT DISTRIBUTED DOUBLE DROP DUMP ELSE END
    ERRLVL ESCAPE EXCEPT EXEC EXECUTE EXISTS EXIT EXTERNAL FETCH FILE FILLFACTOR FOR FOREIGN
    FREETEXT FREETEXTTABLE FROM FULL FUNCTION GOTO GRANT GROUP HAVING HOLDLOCK IDENTITY
    IDENTITY_INSERT IDENTITYCOL IF IN INDEX INNER INSERT INTERSECT INTO IS JOIN KEY KILL LEFT
    LIKE LINENO LOAD MERGE NATIONAL NOCHECK NONCLUSTERED NOT NULL OF OFF OFFSETS ON OPEN
    OPENDATASOURCE OPENQUERY OPENROWSET OPENXML OPTION OR ORDER OUTER OVER PERCENT PIVOT PLAN
    PRECISION PRIMARY PRINT PROC PROCEDURE PUBLIC RAISERROR READ READTEXT RECONFIGURE
    REFERENCES REPLICATION RESTORE RESTRICT RETURN REVERT REVOKE RIGHT ROLLBACK ROWCOUNT
    ROWGUIDCOL RULE SAVE SCHEMA SECURITYAUDIT SELECT SEMANTICKEYPHRASETABLE
    SEMANTICSIMILARITYDETAILSTABLE SEMANTICSIMILARITYTABLE SET SETUSER SHUTDOWN SOME
    STATISTICS TABLE TABLESAMPLE TEXTSIZE THEN TO TOP TRAN TRANSACTION TRIGGER TRUNCATE
    TSEQUAL UNION UNIQUE UNPIVOT UPDATE UPDATETEXT USE VALUES VARYING VIEW WAITFOR WHEN WHERE
    WHILE WITH WITHIN WRITETEXT
    """.split()
)

# Reserved keywords that are valid unquoted as column references.
_RESERVED_PSEUDO_COLUMNS = frozenset({'IDENTITYCOL', 'ROWGUIDCOL'})

# pymssql positional placeholders (`%s`, `%d`; run_query binds parameters positionally) are not
# T-SQL. They are replaced with a T-SQL variable in the copy that gets parsed; the SQL that runs
# is never modified. The replacement removes no tokens, so it cannot hide anything from the check.
_PYMSSQL_PLACEHOLDER_RE = re.compile(r'%[sd]')


class _Unverifiable(str):
    """A violation meaning sqlglot probably misread the query, rather than that it writes."""


def _is_reserved_keyword_allowed(identifier: exp.Identifier) -> bool:
    """Return whether an unquoted reserved keyword is valid T-SQL where it appears.

    Three forms are allowed: `DEFAULT` passed as a function argument, the IDENTITYCOL and
    ROWGUIDCOL pseudo-columns, and a reserved word as the column part of a qualified name such
    as `c.precision`. A word that can start a statement is never allowed after a dot, so `t.`
    followed by `DELETE FROM u` on the next line is rejected.
    """
    column = identifier.parent
    if not isinstance(column, exp.Column) or identifier.arg_key != 'this':
        return False
    name = identifier.name.upper()
    if column.args.get('table'):
        return name not in STATEMENT_START_KEYWORDS
    if name in _RESERVED_PSEUDO_COLUMNS:
        return True
    return name == 'DEFAULT' and isinstance(column.parent, exp.Func)


def _expression_violation(expression: Expr) -> str | None:
    """Return why an expression tree is not read-only, or None if it is."""
    for node in expression.walk():
        name = type(node).__name__
        if SqlglotTSQL.is_statement_node(node) and not isinstance(node, _ALLOWED_STATEMENT_NODES):
            return f'{name} is not allowed'
        if isinstance(node, _DENIED_NODE_TYPES):
            return f'{name} is not allowed here'
        if isinstance(node, exp.Anonymous) and node.name.upper() in _READONLY_DENIED_FUNCTIONS:
            return f'{node.name.upper()} is not allowed'
        if (
            isinstance(node, exp.Identifier)
            and not node.quoted
            and node.name.upper() in _TSQL_RESERVED_KEYWORDS
            and not _is_reserved_keyword_allowed(node)
        ):
            return _Unverifiable(
                f'unquoted reserved keyword {node.name.upper()} used as an identifier'
            )
    return None


def _statement_violation(statement: Expr) -> str | None:
    """Return why a parsed statement is not read-only, or None if it is."""
    if not isinstance(statement, _READONLY_STATEMENT_TYPES):
        return f'statement type {type(statement).__name__} is not allowed'
    return _expression_violation(statement)


class SqlglotSqlProtector(SqlProtector):
    """Parses the query as T-SQL and walks the AST to confirm it is read-only.

    Fails closed: a query that does not parse, or contains anything not recognized as a read,
    is rejected. The SQL is returned unchanged rather than regenerated from the AST, so what
    runs is exactly what was checked. Does nothing in write mode.
    """

    def protect(self, sql: str, *, readonly: bool) -> str:
        """Reject any query that cannot be shown to be read-only in read-only mode."""
        if not readonly:
            return sql

        try:
            statements = split_batch(_PYMSSQL_PLACEHOLDER_RE.sub('@p', sql))
        except Exception as e:
            logger.info(f'query rejected: readonly mode, unparseable as T-SQL: {e}')
            raise SqlProtectionError(query_not_verifiable_key, str(e)) from e

        if statements is None:
            logger.info('query rejected: readonly mode, not parseable as T-SQL statements')
            raise SqlProtectionError(query_not_verifiable_key, 'no statements parsed')

        for statement in statements:
            violation = _statement_violation(statement)
            if violation:
                logger.info(f'query rejected: readonly mode, {violation}')
                message = (
                    query_not_verifiable_key
                    if isinstance(violation, _Unverifiable)
                    else write_query_prohibited_key
                )
                raise SqlProtectionError(message, violation)

        return sql

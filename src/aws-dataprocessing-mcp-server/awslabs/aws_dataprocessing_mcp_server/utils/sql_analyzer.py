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

"""SQL Query Analyzer for detecting write operations and preventing SQL injection."""

import re
from typing import Optional, Tuple


class SqlAnalyzer:
    """Utility class for analyzing SQL queries to detect write operations."""

    # Pre-compiled regex patterns for better performance
    # Patterns for write operations that modify data or schema
    WRITE_OPERATION_PATTERNS = [
        # Data modification operations
        r'\b(?:INSERT|UPDATE|DELETE|TRUNCATE|MERGE|REPLACE|UPSERT)\b',
        # Schema modification operations (DDL) - more specific than generic CREATE|DROP|ALTER
        r'\b(?:CREATE|DROP|ALTER)\s+(?:TABLE|VIEW|INDEX|TRIGGER|PROCEDURE|FUNCTION|EVENT)\b',
        # Generic DDL operations (fallback for less common objects)
        r'\b(?:CREATE|DROP|ALTER)\b',
        # Table operations
        r'\b(?:RENAME\s+TABLE)\b',
        # Permission and security operations
        r'\b(?:GRANT|REVOKE)\b',
        # Procedure calls that might modify data
        r'\b(?:CALL|EXEC(?:UTE)?)\b',
        # CTAS and similar operations
        r'\b(?:CREATE\s+TABLE\s+AS\s+SELECT|CREATE\s+VIEW\s+AS\s+SELECT)\b',
        # Import/Export operations - enhanced with specific LOAD operations
        r'\b(?:COPY|IMPORT|EXPORT|BULK\s+INSERT)\b',
        r'\b(?:LOAD\s+DATA|LOAD\s+XML)\b',
        # Athena UNLOAD operation (writes query results to S3)
        r'\b(?:UNLOAD)\b',
        # Athena / Iceberg / Hive table maintenance and prepared-statement operations
        r'\b(?:VACUUM|OPTIMIZE|MSCK|PREPARE|DEALLOCATE)\b',
        # Session and transaction state mutations
        r'\b(?:SET\s+(?:SESSION|ROLE|PATH|TIME\s+ZONE|TRANSACTION)|RESET\s+(?:SESSION|ROLE))\b',
        # Plugin operations
        r'\b(?:INSTALL\s+PLUGIN|UNINSTALL\s+PLUGIN)\b',
    ]

    # Compiled regex patterns for performance optimization
    _COMPILED_WRITE_PATTERNS = None
    _COMPILED_READ_PATTERNS = None

    # Patterns for read-only operations that are explicitly allowed
    READ_ONLY_OPERATION_PATTERNS = [
        r'\b(?:SELECT|WITH|SHOW|DESCRIBE|DESC|EXPLAIN|ANALYZE)\b',
    ]

    @classmethod
    def _get_compiled_write_patterns(cls):
        """Get compiled write operation patterns for better performance."""
        if cls._COMPILED_WRITE_PATTERNS is None:
            cls._COMPILED_WRITE_PATTERNS = [
                re.compile(pattern, re.IGNORECASE | re.VERBOSE)
                for pattern in cls.WRITE_OPERATION_PATTERNS
            ]
        return cls._COMPILED_WRITE_PATTERNS

    @classmethod
    def _get_compiled_read_patterns(cls):
        """Get compiled read-only operation patterns for better performance."""
        if cls._COMPILED_READ_PATTERNS is None:
            cls._COMPILED_READ_PATTERNS = [
                re.compile(pattern, re.IGNORECASE | re.VERBOSE)
                for pattern in cls.READ_ONLY_OPERATION_PATTERNS
            ]
        return cls._COMPILED_READ_PATTERNS

    @classmethod
    def _scan_sql(cls, sql: str, *, mask_quotes: bool) -> Tuple[str, bool]:
        """Scan SQL left to right, stripping comments and optionally masking quoted spans.

        Follows Trino lexical rules: single-quoted strings ('...'), double-quoted
        identifiers ("..."), and backtick identifiers (`...`) support doubled-quote
        escaping; '--' comments terminate at CR or LF; '/*' comments terminate at the
        first '*/'. Tracks whether any quoted span or block comment was unterminated.

        Args:
            sql: The SQL query string
            mask_quotes: Whether to replace each closed quoted span with a neutral placeholder

        Returns:
            Tuple of (scanned SQL string, whether an unterminated quote or block comment was seen)
        """
        out = []
        i = 0
        n = len(sql)
        has_unterminated = False
        no_more_block_close = False
        while i < n:
            ch = sql[i]
            if ch in ("'", '"', '`'):
                # Quoted span; a doubled quote is an escaped quote
                j = i + 1
                closed = False
                while j < n:
                    if sql[j] == ch:
                        if j + 1 < n and sql[j + 1] == ch:
                            j += 2
                            continue
                        closed = True
                        break
                    j += 1
                if closed:
                    out.append(' ? ' if mask_quotes else sql[i : j + 1])
                    i = j + 1
                else:
                    has_unterminated = True
                    out.append(sql[i:])
                    break
            elif sql.startswith('--', i):
                j = i + 2
                while j < n and sql[j] not in '\r\n':
                    j += 1
                i = j
                out.append(' ')
            elif sql.startswith('/*', i):
                end = -1 if no_more_block_close else sql.find('*/', i + 2)
                if end != -1:
                    out.append(' ')
                    i = end + 2
                else:
                    no_more_block_close = True
                    has_unterminated = True
                    out.append(ch)
                    i += 1
            else:
                out.append(ch)
                i += 1
        return ''.join(out), has_unterminated

    @classmethod
    def _remove_sql_comments(cls, sql: str) -> str:
        """Remove SQL comments the way the SQL engine reads them.

        Scans left to right like the Trino lexer, so a comment marker inside a
        quoted string or identifier, or inside another comment, is not a comment.
        A line comment ends at CR or LF. An unterminated '/*' is not a comment.

        Args:
            sql: The SQL query string

        Returns:
            SQL string with comments removed
        """
        cleaned_sql, _ = cls._scan_sql(sql, mask_quotes=False)
        return cleaned_sql

    @classmethod
    def _strip_comments_and_quotes(cls, sql: str) -> Tuple[str, bool]:
        """Strip SQL comments and mask quoted literals/identifiers in a single pass.

        Each closed quoted span is replaced with a padded neutral placeholder so
        adjacent tokens never fuse, leading/trailing quoted tokens cannot vanish,
        and keywords or semicolons inside quotes do not trigger checks.

        Args:
            sql: The raw SQL query string

        Returns:
            Tuple of (normalized SQL string, True if an unterminated quote or comment was seen)
        """
        cleaned_sql, has_unterminated = cls._scan_sql(sql, mask_quotes=True)
        return cls._normalize_whitespace(cleaned_sql), has_unterminated

    @staticmethod
    def _has_balanced_parens(sql: str) -> bool:
        """Check whether parentheses are balanced in comment- and quote-stripped SQL.

        Args:
            sql: Sanitized SQL string with comments and quoted spans stripped

        Returns:
            True if parentheses are balanced, False otherwise
        """
        depth = 0
        for ch in sql:
            if ch == '(':
                depth += 1
            elif ch == ')':
                depth -= 1
                if depth < 0:
                    return False
        return depth == 0

    @classmethod
    def _matches_write_pattern(cls, cleaned_sql: str) -> bool:
        """Check whether comment- and quote-stripped SQL matches any write pattern.

        Args:
            cleaned_sql: Normalized SQL string with comments and quoted spans stripped

        Returns:
            True if any write pattern matches, False otherwise
        """
        for compiled_pattern in cls._get_compiled_write_patterns():
            if compiled_pattern.search(cleaned_sql):
                return True
        return False

    @classmethod
    def _normalize_whitespace(cls, sql: str) -> str:
        """Normalize whitespace in SQL string.

        Args:
            sql: The SQL query string

        Returns:
            SQL string with normalized whitespace
        """
        # Replace multiple whitespace characters with single space
        sql = re.sub(r'\s+', ' ', sql)

        # Remove leading and trailing whitespace
        sql = sql.strip()

        return sql

    @classmethod
    def _preprocess_sql(cls, sql: str) -> str:
        """Preprocess SQL by removing comments and normalizing whitespace.

        Args:
            sql: The raw SQL query string

        Returns:
            Cleaned and normalized SQL string
        """
        if not sql:
            return ''

        # Remove comments first
        cleaned_sql = cls._remove_sql_comments(sql)

        # Normalize whitespace
        cleaned_sql = cls._normalize_whitespace(cleaned_sql)

        return cleaned_sql

    @classmethod
    def contains_write_operations(cls, sql: Optional[str]) -> bool:
        """Check if SQL contains write operations that modify data or schema.

        This method analyzes SQL queries to detect operations that would modify
        data, schema, or system state. It's designed to prevent SQL injection
        attacks that use comments to bypass simple keyword detection.

        Args:
            sql: The SQL query string to analyze

        Returns:
            True if the query contains write operations, False otherwise

        Examples:
            >>> SqlAnalyzer.contains_write_operations('SELECT * FROM table')
            False
            >>> SqlAnalyzer.contains_write_operations('INSERT INTO table VALUES (1,2,3)')
            True
            >>> SqlAnalyzer.contains_write_operations(
            ...     'INSERT /* SELECT */ INTO table VALUES (1,2,3)'
            ... )
            True
            >>> SqlAnalyzer.contains_write_operations(
            ...     'WITH cte AS (SELECT * FROM t1) SELECT * FROM cte'
            ... )
            False
        """
        if not sql:
            return False

        # Strip comments and quoted spans; fail closed on unterminated quotes/comments
        cleaned_sql, has_unterminated = cls._strip_comments_and_quotes(sql)
        if has_unterminated:
            return True

        if not cleaned_sql:
            return False

        return cls._matches_write_pattern(cleaned_sql)

    @classmethod
    def is_read_only_query(cls, sql: Optional[str]) -> bool:
        """Check if SQL is a read-only query.

        This method determines if a query is safe to execute in read-only mode.
        It uses a whitelist approach, only allowing explicitly safe operations.

        Args:
            sql: The SQL query string to analyze

        Returns:
            True if the query is read-only, False otherwise
        """
        if not sql:
            return False

        # Strip comments and quoted spans; fail closed on unterminated quotes/comments
        cleaned_sql, has_unterminated = cls._strip_comments_and_quotes(sql)
        if has_unterminated or not cleaned_sql:
            return False

        # First check if it contains any write operations
        if cls._matches_write_pattern(cleaned_sql):
            return False

        # Reject multi-statement queries while allowing optional trailing semicolons
        stripped_sql = cleaned_sql.rstrip('; ')
        if not stripped_sql or ';' in stripped_sql:
            return False

        # Fail closed on unbalanced unquoted parentheses
        if not cls._has_balanced_parens(stripped_sql):
            return False

        # Allow parenthesized read-only queries such as (SELECT 1)
        candidate_sql = stripped_sql.lstrip('( ')
        first_keyword_match = re.match(r'^\s*(\w+)', candidate_sql, re.IGNORECASE | re.VERBOSE)
        if not first_keyword_match:
            return False

        first_keyword = first_keyword_match.group(1)

        # Use compiled patterns for better performance
        compiled_read_patterns = cls._get_compiled_read_patterns()

        # Check against read-only patterns using compiled regex
        for compiled_pattern in compiled_read_patterns:
            if compiled_pattern.match(first_keyword):
                return True

        return False

    @classmethod
    def get_query_type(cls, sql: Optional[str]) -> str:
        """Get the type of SQL query after preprocessing.

        Args:
            sql: The SQL query string to analyze

        Returns:
            The first SQL keyword found, or 'UNKNOWN' if none found
        """
        if not sql:
            return 'UNKNOWN'

        # Preprocess SQL to remove comments and normalize whitespace
        cleaned_sql = cls._preprocess_sql(sql)

        if not cleaned_sql:
            return 'UNKNOWN'

        # Convert to uppercase and extract first keyword (allowing leading parentheses)
        upper_sql = cleaned_sql.lstrip('( ').upper()
        first_keyword_match = re.match(r'^\s*(\w+)', upper_sql)

        if first_keyword_match:
            return first_keyword_match.group(1)

        return 'UNKNOWN'

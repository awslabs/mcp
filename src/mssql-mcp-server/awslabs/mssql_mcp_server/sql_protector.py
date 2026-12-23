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

"""Pluggable SQL protectors applied to every query before it reaches the database.

A protector takes the SQL a caller submitted and either returns the SQL that is safe to
execute or raises `SqlProtectionError`.
"""

from abc import ABC, abstractmethod
from awslabs.mssql_mcp_server.mutable_sql_detector import (
    check_sql_injection_risk,
    detect_mutating_keywords,
)
from loguru import logger
from typing import Sequence


write_query_prohibited_key = 'Your MCP tool only allows readonly query. If you want to write, change the MCP configuration per README.md'
query_injection_risk_key = 'Your query contains risky injection patterns'


class SqlProtectionError(Exception):
    """Raised when a protector refuses to let a query run.

    `message` is safe to return to the caller; `reasons` holds diagnostic detail for logs.
    """

    def __init__(self, message: str, reasons: object = None):
        """Create the error with a caller-facing message and optional diagnostic reasons."""
        super().__init__(message)
        self.message = message
        self.reasons = reasons


class SqlProtector(ABC):
    """Checks a query and returns the SQL that is safe to execute, or raises."""

    @abstractmethod
    def protect(self, sql: str, *, readonly: bool) -> str:
        """Return SQL that is safe to execute.

        Args:
            sql: the query as submitted, or as returned by the previous protector.
            readonly: whether the target connection is in read-only mode.

        Raises:
            SqlProtectionError: if the query must not run.
        """


class RegexSqlProtector(SqlProtector):
    """The regex-based mutating-keyword and injection-pattern checks."""

    def protect(self, sql: str, *, readonly: bool) -> str:
        """Reject mutating SQL in read-only mode and injection patterns in every mode."""
        if readonly:
            matches = detect_mutating_keywords(sql)
            if matches:
                logger.info(f'query rejected: readonly mode, detected keywords: {matches}')
                raise SqlProtectionError(write_query_prohibited_key, matches)

        issues = check_sql_injection_risk(sql)
        if issues:
            logger.info(f'query rejected: injection risk, reasons:{issues}')
            raise SqlProtectionError(query_injection_risk_key, issues)

        return sql


class SqlProtectorChain(SqlProtector):
    """Runs protectors in order, feeding each one the SQL returned by the previous one.

    The first protector to raise stops the chain, so the query is rejected if any one rejects it.
    """

    def __init__(self, protectors: Sequence[SqlProtector]):
        """Create a chain from protectors, run in the order given. An empty chain is refused."""
        if not protectors:
            raise ValueError('SqlProtectorChain requires at least one protector')
        self.protectors: tuple[SqlProtector, ...] = tuple(protectors)

    def protect(self, sql: str, *, readonly: bool) -> str:
        """Pass the SQL through every protector in order."""
        for protector in self.protectors:
            sql = protector.protect(sql, readonly=readonly)
        return sql

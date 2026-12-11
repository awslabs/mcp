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

"""Abstract database connection interface for mssql MCP Server."""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple, Union


class AbstractDBConnection(ABC):
    """Abstract base class for database connections."""

    def __init__(self, readonly: bool):
        """Initialize the database connection.

        Args:
            readonly: Whether the connection should be read-only
        """
        self._readonly = readonly

    @property
    def readonly_query(self) -> bool:
        """Get whether this connection is read-only.

        Returns:
            bool: True if the connection is read-only, False otherwise
        """
        return self._readonly

    @abstractmethod
    def render_sql(
        self, sql: str, parameters: Optional[Union[List[Dict[str, Any]], Tuple]] = None
    ) -> str:
        """Return the SQL exactly as the driver will send it, with parameters substituted.

        Callers that check a query before running it must check this text and
        then pass it to ``execute_query`` with no parameters, so the text that
        was checked is the text the server runs.
        """
        pass

    @abstractmethod
    async def execute_query(
        self, sql: str, parameters: Optional[Union[List[Dict[str, Any]], Tuple]] = None
    ) -> Dict[str, Any]:
        """Execute a SQL query.

        Args:
            sql: The SQL query to execute
            parameters: Optional parameters for the query. Either a list of
                Data API-style dicts (with 'name' and 'value' keys) or a plain
                tuple of positional values for native pymssql binding.

        Returns:
            Dict containing query results with column metadata and records
        """
        pass

    @abstractmethod
    async def close(self) -> None:
        """Close the database connection."""
        pass

    @abstractmethod
    async def check_connection_health(self) -> bool:
        """Check if the database connection is healthy.

        Returns:
            bool: True if the connection is healthy, False otherwise
        """
        pass

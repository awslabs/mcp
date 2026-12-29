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
"""Tests for the session-scoped read-only transaction in AsyncmyPoolConnection."""

import pytest
from awslabs.mysql_mcp_server.connection.asyncmy_pool_connection import AsyncmyPoolConnection
from unittest.mock import AsyncMock, MagicMock, patch


class TestAsyncmyReadOnlySession:
    """Tests for how a read-only pool sets up and cleans up each query's transaction."""

    @patch(
        'awslabs.mysql_mcp_server.connection.asyncmy_pool_connection.asyncmy.create_pool',
        new_callable=AsyncMock,
    )
    async def test_readonly_is_session_scoped_and_set_before_transaction(self, mock_create_pool):
        """Session-scoped read-only is set before START TRANSACTION, and only once."""
        mock_cursor = AsyncMock()
        mock_dict_cursor = AsyncMock()
        mock_dict_cursor.description = None

        mock_conn = AsyncMock()

        def cursor_side_effect(*args, **kwargs):
            cm = AsyncMock()
            cm.__aenter__ = AsyncMock(
                return_value=mock_dict_cursor if 'cursor' in kwargs else mock_cursor
            )
            cm.__aexit__ = AsyncMock(return_value=False)
            return cm

        mock_conn.cursor = MagicMock(side_effect=cursor_side_effect)
        mock_pool = MagicMock()
        mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
        mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_create_pool.return_value = mock_pool

        conn = AsyncmyPoolConnection(
            host='localhost',
            port=3306,
            database='testdb',
            readonly=True,
            secret_arn='arn:secret',  # pragma: allowlist secret
            db_user='',
            region='us-east-1',
            is_iam_auth=False,
            is_test=True,
        )
        await conn.initialize_pool()
        await conn.execute_query('SELECT 1')

        statements = [c.args[0] for c in mock_cursor.execute.call_args_list]
        assert statements == ['SET SESSION TRANSACTION READ ONLY', 'START TRANSACTION']

    @patch(
        'awslabs.mysql_mcp_server.connection.asyncmy_pool_connection.asyncmy.create_pool',
        new_callable=AsyncMock,
    )
    async def test_readonly_cleanup_runs_when_query_fails(self, mock_create_pool):
        """A failing query still rolls back and restores autocommit."""
        mock_cursor = AsyncMock()
        mock_dict_cursor = AsyncMock()
        mock_dict_cursor.execute = AsyncMock(side_effect=RuntimeError('boom'))

        mock_conn = AsyncMock()

        def cursor_side_effect(*args, **kwargs):
            cm = AsyncMock()
            cm.__aenter__ = AsyncMock(
                return_value=mock_dict_cursor if 'cursor' in kwargs else mock_cursor
            )
            cm.__aexit__ = AsyncMock(return_value=False)
            return cm

        mock_conn.cursor = MagicMock(side_effect=cursor_side_effect)
        mock_pool = MagicMock()
        mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
        mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_create_pool.return_value = mock_pool

        conn = AsyncmyPoolConnection(
            host='localhost',
            port=3306,
            database='testdb',
            readonly=True,
            secret_arn='arn:secret',  # pragma: allowlist secret
            db_user='',
            region='us-east-1',
            is_iam_auth=False,
            is_test=True,
        )
        await conn.initialize_pool()
        with pytest.raises(RuntimeError, match='boom'):
            await conn.execute_query('SELECT 1')

        mock_conn.rollback.assert_called_once()
        mock_conn.autocommit.assert_any_call(True)

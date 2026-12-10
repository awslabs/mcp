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

"""Database connection map for postgres MCP Server."""

import asyncio
import json
import threading
from awslabs.postgres_mcp_server.connection.abstract_db_connection import AbstractDBConnection
from enum import Enum
from loguru import logger
from typing import List


# Per-connection bound for close_all_async. psycopg's pool.close() already
# waits up to 5s for checked-out connections; this is the outer bound so one
# close that never returns cannot stall MCP shutdown.
_CLOSE_TIMEOUT_SECONDS = 5.0


class DatabaseType(str, Enum):
    """Database type enumeration."""

    APG = ('APG',)
    RPG = 'RPG'


class ConnectionMethod(str, Enum):
    """Connection method enumeration."""

    RDS_API = 'rdsapi'
    PG_WIRE_PROTOCOL = 'pgwire'
    PG_WIRE_IAM_PROTOCOL = 'pgwire_iam'


def _normalize_key_part(value: str) -> str:
    """Normalize a cluster identifier or endpoint for use in a map key.

    AWS treats DB cluster identifiers and endpoint hostnames as
    case-insensitive and reports them in lowercase. Lowercasing every key part
    here means a caller's ``ClusterA`` and AWS's ``clustera`` name the same
    connection, on every path (``get``, ``set``, ``remove``).
    """
    return (value or '').strip().lower()


class DBConnectionMap:
    """Manages Postgres DB connection map.

    Keys are ``(method, cluster_identifier, db_endpoint, database, port)``.
    ``cluster_identifier`` and ``db_endpoint`` are compared case-insensitively.
    The server always uses the default ``port``: a target's endpoint already
    identifies it, and the real port is recorded on the connection
    (``target_port``). Keys have no region; the server records the region on
    the connection and refuses a same-named target in another region.
    """

    def __init__(self):
        """Initialize the connection map."""
        self.map = {}
        self._lock = threading.Lock()

    def get(
        self,
        method: ConnectionMethod,
        cluster_identifier: str,
        db_endpoint: str,
        database: str,
        port: int = 5432,
    ) -> AbstractDBConnection | None:
        """Get a database connection from the map."""
        if not method:
            raise ValueError('method cannot be None')

        if not database:
            raise ValueError('database cannot be None or empty')

        with self._lock:
            return self.map.get(self._key(method, cluster_identifier, db_endpoint, database, port))

    def set(
        self,
        method: ConnectionMethod,
        cluster_identifier: str,
        db_endpoint: str,
        database: str,
        conn: AbstractDBConnection,
        port: int = 5432,
    ) -> None:
        """Set a database connection in the map, replacing any connection under the key.

        The server does not use this: it caches with ``get_or_set``, which never
        replaces (and so never orphans) a live connection.
        """
        if not database:
            raise ValueError('database cannot be None or empty')

        if not conn:
            raise ValueError('conn cannot be None')

        with self._lock:
            self.map[self._key(method, cluster_identifier, db_endpoint, database, port)] = conn

    def get_or_set(
        self,
        method: ConnectionMethod,
        cluster_identifier: str,
        db_endpoint: str,
        database: str,
        conn: AbstractDBConnection,
        port: int = 5432,
    ) -> AbstractDBConnection:
        """Cache ``conn`` unless a connection is already cached under the same key.

        Returns the connection that is cached after the call: the existing one
        when the key was taken (``conn`` is then left unused and must not be
        opened), otherwise ``conn``. Never overwrites, so a live connection is
        never orphaned without being closed.
        """
        if not database:
            raise ValueError('database cannot be None or empty')

        if not conn:
            raise ValueError('conn cannot be None')

        key = self._key(method, cluster_identifier, db_endpoint, database, port)
        with self._lock:
            existing = self.map.get(key)
            if existing is not None:
                return existing
            self.map[key] = conn
            return conn

    @staticmethod
    def _key(
        method: ConnectionMethod,
        cluster_identifier: str,
        db_endpoint: str,
        database: str,
        port: int,
    ) -> tuple:
        return (
            method,
            _normalize_key_part(cluster_identifier),
            _normalize_key_part(db_endpoint),
            database,
            port,
        )

    def remove(
        self,
        method: ConnectionMethod,
        cluster_identifier: str,
        db_endpoint: str,
        database: str,
        port: int = 5432,
    ) -> None:
        """Remove a database connection from the map."""
        if not database:
            raise ValueError('database cannot be None or empty')

        with self._lock:
            try:
                self.map.pop(self._key(method, cluster_identifier, db_endpoint, database, port))
            except KeyError:
                logger.info(
                    f'Try to remove a non-existing connection. {method} {cluster_identifier} {db_endpoint} {database} {port}'
                )

    def remove_connection(self, conn: AbstractDBConnection) -> bool:
        """Remove a connection by object identity, regardless of its map key.

        The server does not use this: it caches a connection only after
        validating it, so it never has to evict one.

        Returns:
            True if a matching connection was found and removed, else False.
        """
        with self._lock:
            for key, existing in list(self.map.items()):
                if existing is conn:
                    del self.map[key]
                    return True
        return False

    def list_connections(self) -> List[AbstractDBConnection]:
        """Return a snapshot list of the currently cached connection objects.

        Holds object references (not keys) so callers can test membership by
        identity. connect_to_database uses this to tell whether
        internal_create_connection returned an already-cached (and thus
        already-validated) connection or a freshly created one.
        """
        with self._lock:
            return list(self.map.values())

    def list_keys(self) -> List[tuple]:
        """Return a snapshot of the cache keys (normalized, as stored)."""
        with self._lock:
            return list(self.map.keys())

    def get_keys_json(self) -> str:
        """Get all connection keys as JSON string.

        Includes ``effective_is_over_privileged`` per connection for
        diagnostics: True/False once the privilege probe has run, or None when
        it was not determined (e.g. privilege_check=off). Observability only.
        ``port`` and ``region`` are the target's, as recorded on the
        connection (the key always holds the default port); ``port`` is None
        for RDS_API, which has no endpoint.
        """
        entries: List[dict] = []
        with self._lock:
            for key, conn in self.map.items():
                # Coerce to a JSON-safe bool-or-None: a real connection exposes
                # Optional[bool], but be defensive against test doubles whose
                # attribute access auto-creates non-serializable objects.
                raw = getattr(conn, 'effective_is_over_privileged', None)
                # Same defensiveness for the proxy endpoint: the key is always the
                # instance endpoint, so this is the only place the map reveals that
                # a connection is actually routed through a proxy.
                raw_proxy = getattr(conn, 'proxy_endpoint', None)
                raw_port = getattr(conn, 'target_port', None)
                raw_region = getattr(conn, 'target_region', None)
                entry = {
                    'connection_method': key[0],
                    'cluster_identifier': key[1],
                    'db_endpoint': key[2],
                    'database': key[3],
                    'port': raw_port if isinstance(raw_port, int) else None,
                    'region': raw_region if isinstance(raw_region, str) else None,
                    'effective_is_over_privileged': raw if isinstance(raw, bool) else None,
                    'proxy_endpoint': raw_proxy if isinstance(raw_proxy, str) else None,
                }
                entries.append(entry)
        return json.dumps(entries, indent=2)

    async def close_all_async(self) -> None:
        """Close cached connections on the current event loop.

        MCP's lifespan calls this before its serving loop shuts down. In
        particular, direct psycopg pools hold asyncio primitives that must be
        closed on the same loop that initialized them.

        Closes run concurrently, and each one is bounded by
        ``_CLOSE_TIMEOUT_SECONDS``. A connection leaves the map only after
        ``close()`` succeeds, so a timed-out or failed pool stays visible.
        """
        with self._lock:
            connections = list(self.map.items())

        timeout = _CLOSE_TIMEOUT_SECONDS

        async def _close_one(key: tuple, conn: AbstractDBConnection) -> None:
            try:
                await asyncio.wait_for(conn.close(), timeout)
            except (asyncio.TimeoutError, TimeoutError):
                # 3.10 raises asyncio.TimeoutError; 3.11+ aliases the builtin.
                logger.warning(f'Failed to close connection {key}: timed out after {timeout}s')
                return
            except Exception as e:
                logger.warning(f'Failed to close connection {key}: {e}')
                return

            with self._lock:
                if self.map.get(key) is conn:
                    del self.map[key]

        await asyncio.gather(*(_close_one(key, conn) for key, conn in connections))

    def close_all(self) -> None:
        """Close all connections and clear the map.

        Connection ``close()`` methods are coroutines (see
        ``AbstractDBConnection.close``). When ``close_all`` is called from
        sync code (e.g. server.main's finally block), we drive each
        coroutine to completion via ``asyncio.run`` so the underlying
        pool workers actually get a chance to shut down. When called
        from inside a running event loop, ``asyncio.run`` cannot be nested,
        so the coroutine is closed without being awaited and a warning is
        logged. Any other failure while awaiting ``close()``, including a
        cross-loop ``RuntimeError`` from a lock bound to a dead loop, is
        logged and is not treated as the nested-loop case.
        """
        with self._lock:
            connections = list(self.map.items())
            self.map.clear()

        for key, conn in connections:
            try:
                result = conn.close()
            except Exception as e:
                logger.warning(f'Failed to close connection {key}: {e}')
                continue

            if not asyncio.iscoroutine(result):
                continue

            try:
                asyncio.get_running_loop()
                in_running_loop = True
            except RuntimeError:
                in_running_loop = False

            if in_running_loop:
                # Closing the un-awaited coroutine cancels it. The outer
                # loop's teardown reaps pool workers.
                logger.warning(
                    f'Cannot await close() for {key} from a running event loop; '
                    'cancelling the coroutine without awaiting it'
                )
                result.close()
                continue

            try:
                asyncio.run(result)
            except Exception as e:
                logger.warning(f'Failed to await close() for {key}: {e}')

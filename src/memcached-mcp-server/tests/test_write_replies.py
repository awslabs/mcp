"""Tests that write tools report what the server answered, not what was sent."""

import pytest
import socketserver
import threading
from awslabs.memcached_mcp_server.common.connection import MemcachedConnectionManager
from awslabs.memcached_mcp_server.tools import cache


class _EmptyCacheHandler(socketserver.StreamRequestHandler):
    """Speaks the memcached text protocol for a cache that stores nothing."""

    REPLIES = {
        b'set': b'SERVER_ERROR object too large for cache',
        b'add': b'NOT_STORED',
        b'replace': b'NOT_STORED',
        b'append': b'NOT_STORED',
        b'prepend': b'NOT_STORED',
        b'delete': b'NOT_FOUND',
        b'touch': b'NOT_FOUND',
    }

    def handle(self):
        """Answer each command, unless the client asked for no reply."""
        while line := self.rfile.readline():
            words = line.split()
            if words[0] in (b'set', b'add', b'replace', b'append', b'prepend'):
                self.rfile.read(int(words[4]) + 2)
            if words[-1] != b'noreply':
                self.wfile.write(self.REPLIES[words[0]] + b'\r\n')


@pytest.fixture
def empty_cache(monkeypatch):
    """Point the connection manager at a server that holds no keys and stores nothing."""
    with socketserver.ThreadingTCPServer(('127.0.0.1', 0), _EmptyCacheHandler) as server:
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setenv('MEMCACHED_HOST', '127.0.0.1')
        monkeypatch.setenv('MEMCACHED_PORT', str(server.server_address[1]))
        monkeypatch.setenv('MEMCACHED_MAX_RETRIES', '1')
        monkeypatch.setattr(MemcachedConnectionManager, '_client', None)
        yield
        MemcachedConnectionManager.close_connection()
        server.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'call, expected',
    [
        (lambda: cache.cache_add('k', 'v', expire=60), "Key 'k' already exists"),
        (lambda: cache.cache_replace('k', 'v', expire=60), "Key 'k' not found"),
        (lambda: cache.cache_append('k', 'v'), "Key 'k' not found or not a string"),
        (lambda: cache.cache_prepend('k', 'v'), "Key 'k' not found or not a string"),
        (lambda: cache.cache_delete('k'), "Key 'k' not found"),
        (lambda: cache.cache_touch('k', 60), "Key 'k' not found"),
    ],
    ids=['add', 'replace', 'append', 'prepend', 'delete', 'touch'],
)
async def test_write_that_changed_nothing_is_not_a_success(empty_cache, call, expected):
    """A write the server turned down is reported as such."""
    assert await call() == expected


@pytest.mark.asyncio
async def test_set_rejected_by_the_server_is_an_error(empty_cache):
    """A value the server refused to store is not reported as set."""
    result = await cache.cache_set('k', 'v', expire=60)
    assert result.startswith("Error setting key 'k'")
    assert 'object too large for cache' in result

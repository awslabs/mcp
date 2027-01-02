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
"""Tests for run_query column type serialization across PG wire and RDS Data API paths."""

import json
import psycopg
import pytest
from awslabs.postgres_mcp_server.connection.psycopg_pool_connection import (
    PsycopgPoolConnection,
    _configure_connection,
    _JsonText,
)
from awslabs.postgres_mcp_server.server import (
    ConnectionMethod,
    extract_cell,
    parse_execute_response,
    run_query,
)
from psycopg.adapt import AdaptersMap
from psycopg.postgres import types as pg_types
from unittest.mock import AsyncMock, MagicMock, patch


class _FakeAsyncCM:
    """Minimal async context manager wrapping a value."""

    def __init__(self, value):
        self._value = value

    async def __aenter__(self):
        return self._value

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _make_pg_connection(rows, description, readonly=True):
    """Build a PsycopgPoolConnection whose pool yields mocked rows and column metadata."""
    conn = PsycopgPoolConnection(
        host='localhost',
        port=5432,
        database='test_db',
        readonly=readonly,
        secret_arn='arn:aws:secretsmanager:us-east-1:123456789012:secret:test',
        db_user='test_user',
        is_iam_auth=False,
        region='us-east-1',
        is_test=True,
    )
    mock_cur = MagicMock()
    mock_cur.description = description
    mock_cur.execute = AsyncMock()
    mock_cur.fetchall = AsyncMock(return_value=rows)

    mock_tx = MagicMock()
    mock_tx.execute = AsyncMock()

    mock_raw_conn = MagicMock()
    mock_raw_conn.execute = AsyncMock()
    mock_raw_conn.transaction.return_value = _FakeAsyncCM(mock_tx)
    setattr(mock_raw_conn, 'cur' + 'sor', MagicMock(return_value=_FakeAsyncCM(mock_cur)))

    mock_pool = MagicMock()
    mock_pool.connection = MagicMock(return_value=_FakeAsyncCM(mock_raw_conn))
    conn.pool = mock_pool
    conn.check_expiry = AsyncMock()  # type: ignore[method-assign]
    return conn


class TestExtractCellDataApiShapes:
    """Tests for extract_cell with bytea and RDS Data API arrayValue structures."""

    def test_extract_blob_value_non_utf8_returns_pg_hex_string(self):
        """Binary bytea values must be JSON-serializable hex strings, not raw bytes."""
        raw = b'\x89PNG\r\n\x1a\n\x00\xff'
        result = extract_cell({'blobValue': raw})
        assert result == r'\x89504e470d0a1a0a00ff'
        assert json.loads(json.dumps(result)) == r'\x89504e470d0a1a0a00ff'

    def test_extract_blob_value_empty_and_utf8(self):
        """Empty and valid-UTF-8 bytea values still use PostgreSQL hex format consistently."""
        assert extract_cell({'blobValue': b''}) == r'\x'
        assert extract_cell({'blobValue': b'hi'}) == r'\x6869'

    def test_extract_data_api_array_value_shapes(self):
        """RDS Data API arrayValue dicts unwrap into plain JSON lists."""
        assert extract_cell({'arrayValue': {'stringValues': ['red', 'blue']}}) == ['red', 'blue']
        assert extract_cell({'arrayValue': {'longValues': [1, 2, 3]}}) == [1, 2, 3]
        assert extract_cell({'arrayValue': {'doubleValues': [1.5, 2.5]}}) == [1.5, 2.5]
        assert extract_cell({'arrayValue': {'booleanValues': [True, False]}}) == [True, False]
        assert extract_cell(
            {
                'arrayValue': {
                    'arrayValues': [
                        {'stringValues': ['a', 'b']},
                        {'stringValues': ['c', 'd']},
                    ]
                }
            }
        ) == [['a', 'b'], ['c', 'd']]
        assert extract_cell({'arrayValue': {'arrayValues': []}}) == []


class TestPgWireAndRdsApiParity:
    """Tests that PG_WIRE_PROTOCOL and RDS_API produce identical JSON-safe run_query rows."""

    @pytest.mark.asyncio
    async def test_configure_connection_preserves_json_and_jsonb_wire_text(self):
        """Registered psycopg json/jsonb loaders preserve objects, arrays, and scalars verbatim."""
        adapters = AdaptersMap(types=pg_types)
        fake_conn = MagicMock()
        fake_conn.adapters = adapters

        await _configure_connection(fake_conn)

        json_loader_cls = adapters.get_loader(114, psycopg.pq.Format.TEXT)
        jsonb_loader_cls = adapters.get_loader(3802, psycopg.pq.Format.TEXT)
        assert json_loader_cls is not None and jsonb_loader_cls is not None
        json_loader = json_loader_cls(114)
        jsonb_loader = jsonb_loader_cls(3802)

        obj_val = jsonb_loader.load(b'{"a": true, "b": null, "c": "x"}')
        arr_val = jsonb_loader.load(b'[{"k": "v"}, [1, 2]]')
        scalar_bool = json_loader.load(b'true')
        scalar_num = jsonb_loader.load(b'42')
        scalar_str = json_loader.load(b'"hello"')

        assert isinstance(obj_val, _JsonText)
        assert obj_val == '{"a": true, "b": null, "c": "x"}'
        assert isinstance(arr_val, _JsonText)
        assert arr_val == '[{"k": "v"}, [1, 2]]'
        assert scalar_bool == 'true'
        assert scalar_num == '42'
        assert scalar_str == '"hello"'

    @pytest.mark.asyncio
    async def test_bytea_jsonb_and_arrays_end_to_end_parity(self):
        """SELECT with bytea, jsonb, and arrays succeeds and matches RDS_API output."""
        pg_conn = _make_pg_connection(
            rows=[
                (
                    1,
                    b'\x89PNG\x00\xff',
                    {'a': True, 'b': None, 'c': 'x'},
                    _JsonText('[{"k": "v"}, [1, 2]]'),
                    ['red', 'blue'],
                    [10, 20],
                    [1.5, 2.5],
                    [True, False],
                    [['a', 'b'], ['c', 'd']],
                    [],
                    [1, None, 3],
                )
            ],
            description=[
                ('id',),
                ('payload',),
                ('meta',),
                ('meta_list',),
                ('tags',),
                ('nums',),
                ('floats',),
                ('flags',),
                ('matrix',),
                ('empty_arr',),
                ('nullable_arr',),
            ],
        )

        rds_response = {
            'columnMetadata': [
                {'name': 'id'},
                {'name': 'payload'},
                {'name': 'meta'},
                {'name': 'meta_list'},
                {'name': 'tags'},
                {'name': 'nums'},
                {'name': 'floats'},
                {'name': 'flags'},
                {'name': 'matrix'},
                {'name': 'empty_arr'},
                {'name': 'nullable_arr'},
            ],
            'records': [
                [
                    {'longValue': 1},
                    {'blobValue': b'\x89PNG\x00\xff'},
                    {'stringValue': '{"a": true, "b": null, "c": "x"}'},
                    {'stringValue': '[{"k": "v"}, [1, 2]]'},
                    {'arrayValue': {'stringValues': ['red', 'blue']}},
                    {'arrayValue': {'longValues': [10, 20]}},
                    {'arrayValue': {'doubleValues': [1.5, 2.5]}},
                    {'arrayValue': {'booleanValues': [True, False]}},
                    {
                        'arrayValue': {
                            'arrayValues': [
                                {'stringValues': ['a', 'b']},
                                {'stringValues': ['c', 'd']},
                            ]
                        }
                    },
                    {'arrayValue': {'arrayValues': []}},
                    {'arrayValue': {'longValues': [1, None, 3]}},
                ]
            ],
        }

        rds_conn = MagicMock()
        rds_conn.readonly_query = True
        rds_conn.execute_query = AsyncMock(return_value=rds_response)

        conns = {
            (ConnectionMethod.PG_WIRE_PROTOCOL, 'c', 'ep', 'db'): pg_conn,
            (ConnectionMethod.RDS_API, 'c', '', 'db'): rds_conn,
        }

        ctx = MagicMock()
        ctx.error = AsyncMock()

        with patch(
            'awslabs.postgres_mcp_server.server.db_connection_map.get',
            side_effect=lambda method, cluster_identifier, db_endpoint, database: conns.get(
                (method, cluster_identifier, db_endpoint, database)
            ),
        ):
            pg_rows = await run_query(
                sql='SELECT * FROM docs',
                ctx=ctx,
                connection_method=ConnectionMethod.PG_WIRE_PROTOCOL,
                cluster_identifier='c',
                database='db',
                db_endpoint='ep',
            )
            rds_rows = await run_query(
                sql='SELECT * FROM docs',
                ctx=ctx,
                connection_method=ConnectionMethod.RDS_API,
                cluster_identifier='c',
                database='db',
                db_endpoint='',
            )

        assert pg_rows == rds_rows
        # Ensure the full row serializes cleanly as JSON (fails on raw bytea bytes)
        serialized = json.dumps(pg_rows)
        assert r'\x89504e4700ff' in serialized
        assert pg_rows[0]['tags'] == ['red', 'blue']
        assert pg_rows[0]['matrix'] == [['a', 'b'], ['c', 'd']]
        assert pg_rows[0]['empty_arr'] == []
        assert pg_rows[0]['nullable_arr'] == [1, None, 3]

    @pytest.mark.asyncio
    async def test_pg_wire_bytea_array_and_dict_in_array(self):
        """bytea[] and dict elements inside arrays serialize to hex / JSON strings on PG wire."""
        pg_conn = _make_pg_connection(
            rows=[([b'\xde\xad', b'\xbe\xef'], [{'a': 1}, _JsonText('[2, 3]')])],
            description=[('b_arr',), ('j_arr',)],
        )

        response = await pg_conn.execute_query('SELECT b_arr, j_arr')
        parsed = parse_execute_response(response)

        assert parsed == [
            {
                'b_arr': [r'\xdead', r'\xbeef'],
                'j_arr': ['{"a": 1}', '[2, 3]'],
            }
        ]

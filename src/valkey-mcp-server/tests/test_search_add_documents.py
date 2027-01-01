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

"""Unit tests for add_documents tool."""

import pytest
import struct
from awslabs.valkey_mcp_server.tools.search_add_documents import add_documents
from glide_shared.commands.server_modules.ft_options.ft_create_options import (
    DistanceMetricType,
    VectorAlgorithm,
)
from unittest.mock import AsyncMock, Mock, patch


pytestmark = pytest.mark.asyncio

MODULE = 'awslabs.valkey_mcp_server.tools.search_add_documents'


@pytest.fixture()
def mock_client():
    c = AsyncMock()
    c.hset = AsyncMock()
    return c


@pytest.fixture(autouse=True)
def _patch_client(mock_client):
    with patch(f'{MODULE}.get_client', return_value=mock_client):
        yield


@pytest.fixture()
def mock_provider():
    p = Mock()
    p.generate_embedding = AsyncMock(return_value=[0.1, 0.2, 0.3, 0.4])
    p.get_provider_name = Mock(return_value='fake')
    p.get_dimensions = Mock(return_value=4)
    return p


class TestAddDocumentsPlain:
    async def test_add_plain_documents(self, mock_client):
        result = await add_documents(
            index_name='idx',
            documents=[{'id': '1', 'title': 'Hello'}, {'id': '2', 'title': 'World'}],
            prefix='doc:',
        )
        assert result['status'] == 'success'
        assert result['added'] == 2
        assert result['errors'] == 0
        assert mock_client.hset.call_count == 2

    async def test_default_prefix(self, mock_client):
        await add_documents(index_name='myidx', documents=[{'id': '1', 'title': 'x'}])
        mock_client.hset.assert_called_once()
        key = mock_client.hset.call_args[0][0]
        assert key == 'myidx:1'

    async def test_missing_id_skipped(self):
        result = await add_documents(
            index_name='idx', documents=[{'title': 'no id'}], prefix='doc:'
        )
        assert result['status'] == 'error'
        assert result['added'] == 0
        assert result['errors'] == 1

    async def test_dict_values_json_serialized(self, mock_client):
        await add_documents(
            index_name='idx',
            documents=[{'id': '1', 'meta': {'a': 1}}],
            prefix='doc:',
        )
        mapping = mock_client.hset.call_args[0][1]
        assert mapping['meta'] == '{"a": 1}'


class TestAddDocumentsWithEmbeddings:
    async def test_empty_embedding_does_not_set_inferred_dimensions(
        self, mock_client, mock_provider
    ):
        mock_provider.generate_embedding.side_effect = [[], [1, 2, 3, 4]]
        with (
            patch(f'{MODULE}._get_provider', return_value=mock_provider),
            patch(f'{MODULE}.index_exists', return_value=False),
            patch(f'{MODULE}.ft.create', new_callable=AsyncMock) as create,
        ):
            result = await add_documents(
                index_name='idx',
                documents=[{'id': '1'}, {'id': '2'}],
                embedding_field='emb',
                text_fields=['title'],
            )
        assert result['added'] == 1
        assert result['errors'] == 1
        assert result['embedding_dimensions'] == 4
        assert mock_client.hset.await_args_list[0].args[0] == 'idx:2'
        assert mock_client.hset.await_count == 1
        create.assert_awaited_once()
        assert create.await_args is not None
        assert create.await_args.args[2][0].attributes.dimensions == 4

    @pytest.mark.parametrize('vector', [[1, 2, 3, 4], []])
    async def test_first_mismatch_does_not_create_index_or_write(
        self, mock_client, mock_provider, vector
    ):
        mock_provider.generate_embedding.return_value = vector
        with (
            patch(f'{MODULE}._get_provider', return_value=mock_provider),
            patch(f'{MODULE}.index_exists', new_callable=AsyncMock) as exists,
            patch(f'{MODULE}.ft.create', new_callable=AsyncMock) as create,
        ):
            result = await add_documents(
                index_name='idx',
                documents=[{'id': '1', 'title': 'first'}],
                embedding_field='emb',
                text_fields=['title'],
                embedding_dimensions=3,
            )
        assert result['status'] == 'error'
        assert result['added'] == 0
        assert result['errors'] == 1
        assert result['dimension_errors'] == [{'id': '1', 'expected': 3, 'actual': len(vector)}]
        exists.assert_not_awaited()
        create.assert_not_awaited()
        mock_client.hset.assert_not_awaited()

    @pytest.mark.parametrize(
        ('dimensions', 'vectors', 'written', 'errors'),
        [
            (4, [[1, 2, 3, 4], [5, 6, 7, 8]], ['1', '2'], 0),
            (None, [[1, 2, 3, 4], [5, 6, 7, 8]], ['1', '2'], 0),
            (4, [[1, 2, 3], [5, 6, 7, 8]], ['2'], 1),
            (4, [[1, 2, 3, 4], [5, 6, 7]], ['1'], 1),
            (None, [[1, 2, 3, 4], [5, 6, 7]], ['1'], 1),
        ],
    )
    async def test_embedding_dimensions(
        self, mock_client, mock_provider, caplog, dimensions, vectors, written, errors
    ):
        mock_provider.generate_embedding.side_effect = vectors
        with (
            patch(f'{MODULE}._get_provider', return_value=mock_provider),
            patch(f'{MODULE}.index_exists', return_value=False),
            patch(f'{MODULE}.ft.create', new_callable=AsyncMock) as create,
        ):
            result = await add_documents(
                index_name='idx',
                documents=[{'id': '1', 'title': 'first'}, {'id': '2', 'title': 'second'}],
                embedding_field='emb',
                text_fields=['title'],
                embedding_dimensions=dimensions,
            )
        assert result['added'] == len(written)
        assert result['errors'] == errors
        assert result['embedding_dimensions'] == 4
        assert [call.args[0] for call in mock_client.hset.await_args_list] == [
            f'idx:{doc_id}' for doc_id in written
        ]
        for call in mock_client.hset.await_args_list:
            vector = vectors[int(call.args[0][-1]) - 1]
            assert call.args[1]['emb'] == struct.pack(f'{len(vector)}f', *vector)
        create.assert_awaited_once()
        assert create.await_args is not None
        schema = create.await_args.args[2]
        assert schema[0].attributes.dimensions == 4
        if errors:
            failed_id = next(doc_id for doc_id in ['1', '2'] if doc_id not in written)
            assert result['dimension_errors'] == [{'id': failed_id, 'expected': 4, 'actual': 3}]
            assert 'expected 4' in caplog.text
            assert 'got 3' in caplog.text

    async def test_embedding_generation(self, mock_client, mock_provider):
        with (
            patch(f'{MODULE}._get_provider', return_value=mock_provider),
            patch(f'{MODULE}.index_exists', return_value=True),
        ):
            result = await add_documents(
                index_name='idx',
                documents=[{'id': '1', 'title': 'Hello'}],
                prefix='doc:',
                embedding_field='embedding',
                text_fields=['title'],
            )
        assert result['status'] == 'success'
        assert result['added'] == 1
        assert result['embedding_dimensions'] == 4
        assert result['embeddings_provider'] == 'fake'
        mapping = mock_client.hset.call_args[0][1]
        assert 'embedding' in mapping

    async def test_auto_creates_index(self, mock_client, mock_provider):
        with (
            patch(f'{MODULE}._get_provider', return_value=mock_provider),
            patch(f'{MODULE}.index_exists', return_value=False),
            patch(f'{MODULE}._auto_create_index', new_callable=AsyncMock) as mock_create,
        ):
            result = await add_documents(
                index_name='idx',
                documents=[{'id': '1', 'title': 'Hello'}],
                prefix='doc:',
                embedding_field='emb',
                text_fields=['title'],
            )
        assert result['status'] == 'success'
        mock_create.assert_called_once()

    async def test_auto_create_respects_vector_settings(self, mock_provider):
        from awslabs.valkey_mcp_server.common.config import VALKEY_CFG

        with (
            patch(f'{MODULE}._get_provider', return_value=mock_provider),
            patch(f'{MODULE}.index_exists', return_value=False),
            patch.dict(VALKEY_CFG, {'vector_algorithm': 'FLAT', 'vector_distance_metric': 'L2'}),
            patch(f'{MODULE}.ft.create', new_callable=AsyncMock) as create,
        ):
            await add_documents(
                index_name='idx', documents=[{'id': '1'}], embedding_field='emb', text_fields=['x']
            )
        create.assert_awaited_once()
        assert create.await_args is not None
        field = create.await_args.args[2][0]
        assert field.algorithm == VectorAlgorithm.FLAT
        assert field.attributes.distance_metric == DistanceMetricType.L2

    async def test_embedding_field_without_text_fields(self):
        result = await add_documents(
            index_name='idx',
            documents=[{'id': '1'}],
            embedding_field='emb',
        )
        assert result['status'] == 'error'
        assert 'text_fields' in result['reason']


class TestAddDocumentsReadonly:
    async def test_readonly_blocked(self):
        with patch('awslabs.valkey_mcp_server.context.Context') as mock_ctx:
            mock_ctx.readonly_mode.return_value = True
            result = await add_documents(index_name='idx', documents=[{'id': '1'}])
        assert result['status'] == 'error'
        assert 'Readonly' in result['reason']


class TestAddDocumentsErrorHandling:
    async def test_request_error_on_hset(self):
        """RequestError from GLIDE hset should be caught per-document."""
        from glide_shared.exceptions import RequestError

        mock_client = AsyncMock()
        mock_client.hset = AsyncMock(side_effect=RequestError('connection refused'))
        with patch(f'{MODULE}.get_client', AsyncMock(return_value=mock_client)):
            result = await add_documents(
                index_name='idx',
                documents=[{'id': '1', 'title': 'test'}],
                prefix='doc:',
            )
        assert result['status'] == 'error'
        assert result['errors'] == 1

    async def test_connection_error_propagates(self):
        """RequestError from get_client should propagate via @tool_errors."""
        from glide_shared.exceptions import RequestError

        with patch(f'{MODULE}.get_client', AsyncMock(side_effect=RequestError('no connection'))):
            result = await add_documents(
                index_name='idx',
                documents=[{'id': '1', 'title': 'test'}],
                prefix='doc:',
            )
        assert result['status'] == 'error'
        assert 'no connection' in result['reason']

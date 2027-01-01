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

"""Document ingestion tool for Valkey Search (GLIDE)."""

from __future__ import annotations

import json
import logging
from awslabs.valkey_mcp_server.common.connection import get_client
from awslabs.valkey_mcp_server.common.server import mcp
from awslabs.valkey_mcp_server.common.utils import (
    index_exists,
    pack_embedding,
    readonly_guard,
    tool_errors,
)
from awslabs.valkey_mcp_server.embeddings import get_provider as _get_provider
from glide import ft
from glide_shared.commands.server_modules.ft_options.ft_create_options import (
    DataType,
    DistanceMetricType,
    FtCreateOptions,
    VectorAlgorithm,
    VectorField,
    VectorFieldAttributesFlat,
    VectorFieldAttributesHnsw,
    VectorType,
)
from typing import Any


logger = logging.getLogger(__name__)


async def _auto_create_index(client, index_name, prefix, embedding_field, dimensions):
    """Create a minimal vector index for auto-creation.

    Reads defaults from VALKEY_VECTOR_ALGORITHM and VALKEY_VECTOR_DISTANCE_METRIC
    environment variables (falling back to HNSW and COSINE).
    """
    from awslabs.valkey_mcp_server.common.config import VALKEY_CFG

    algo_map = {'HNSW': VectorAlgorithm.HNSW, 'FLAT': VectorAlgorithm.FLAT}
    metric_map = {
        'COSINE': DistanceMetricType.COSINE,
        'L2': DistanceMetricType.L2,
        'IP': DistanceMetricType.IP,
    }
    algo = algo_map.get(VALKEY_CFG.get('vector_algorithm', 'HNSW'), VectorAlgorithm.HNSW)
    metric = metric_map.get(
        VALKEY_CFG.get('vector_distance_metric', 'COSINE'), DistanceMetricType.COSINE
    )

    if algo == VectorAlgorithm.HNSW:
        attrs = VectorFieldAttributesHnsw(
            dimensions=dimensions,
            distance_metric=metric,
            type=VectorType.FLOAT32,
        )
    else:
        attrs = VectorFieldAttributesFlat(
            dimensions=dimensions,
            distance_metric=metric,
            type=VectorType.FLOAT32,
        )
    schema: list = [VectorField(embedding_field, algo, attrs)]
    prefixes: list[str | bytes | bytearray | memoryview] = [prefix]
    await ft.create(
        client,
        index_name,
        schema,
        FtCreateOptions(data_type=DataType.HASH, prefixes=prefixes),
    )


@mcp.tool()
@tool_errors
@readonly_guard
async def add_documents(
    index_name: str,
    documents: list[dict[str, Any]],
    id_field: str = 'id',
    prefix: str | None = None,
    embedding_field: str | None = None,
    text_fields: list[str] | None = None,
    embedding_dimensions: int | None = None,
) -> dict[str, Any]:
    """Add documents to a Valkey Search index with optional embedding generation.

    Stores documents as Valkey hashes. When embedding_field and text_fields are
    provided, generates vector embeddings via the configured provider (Bedrock,
    OpenAI, or Ollama), binary-packs them, and stores alongside document data.
    Auto-creates the index if it doesn't exist and embeddings are generated.

    Args:
        index_name: Name of the Valkey Search index
        documents: List of dicts, each must contain a field matching id_field
        id_field: Field to use as document ID (default: "id")
        prefix: Key prefix (e.g., "docs:"). Defaults to "{index_name}:"
        embedding_field: Vector field name. None = no embeddings generated.
        text_fields: Fields to concatenate for embedding. Required with embedding_field.
        embedding_dimensions: Vector dimensions. Auto-detected if omitted.

    Returns:
        Dict with "status", "added" count, "errors" count, and provider info.
        Dimension mismatches include per-document expected and actual dimensions.
    """
    if embedding_field and not text_fields:
        return {
            'status': 'error',
            'added': 0,
            'reason': "'text_fields' required when 'embedding_field' is set",
        }

    if prefix is None:
        prefix = f'{index_name}:'

    client = await get_client()
    added = 0
    errors = 0
    dimension_errors: list[dict[str, Any]] = []
    actual_dims = embedding_dimensions
    index_checked = False
    provider = _get_provider() if embedding_field and text_fields else None

    for doc in documents:
        doc_id = doc.get(id_field)
        if doc_id is None:
            logger.warning("Document missing '%s', skipping", id_field)
            errors += 1
            continue

        try:
            mapping: dict[
                str | bytes | bytearray | memoryview, str | bytes | bytearray | memoryview
            ] = {}
            for k, v in doc.items():
                if k == id_field:
                    continue
                mapping[k] = json.dumps(v) if isinstance(v, (dict, list)) else str(v)

            if embedding_field and text_fields:
                text = ' '.join(str(doc.get(f, '')) for f in text_fields)
                if provider is None:
                    raise ValueError('Embedding provider not configured')
                embedding = await provider.generate_embedding(text)

                if actual_dims is not None and len(embedding) != actual_dims:
                    dimension_errors.append(
                        {'id': doc_id, 'expected': actual_dims, 'actual': len(embedding)}
                    )
                    raise ValueError(
                        f'Embedding dimensions mismatch: expected {actual_dims}, got {len(embedding)}'
                    )
                if not embedding:
                    raise ValueError('Embedding is empty')
                packed_embedding = pack_embedding(embedding)
                if actual_dims is None:
                    actual_dims = len(embedding)
                if not index_checked:
                    if not await index_exists(client, index_name):
                        await _auto_create_index(
                            client, index_name, prefix, embedding_field, actual_dims
                        )
                    index_checked = True

                mapping[embedding_field] = packed_embedding

            await client.hset(f'{prefix}{doc_id}', mapping)
            added += 1
        except Exception as e:
            logger.warning('Failed to process document %s: %s', doc_id, e)
            errors += 1

    status = 'success' if added > 0 else 'error'
    result: dict[str, Any] = {
        'status': status,
        'added': added,
        'errors': errors,
        'index_name': index_name,
    }
    if embedding_field and provider:
        result['embedding_dimensions'] = actual_dims
        result['embeddings_provider'] = provider.get_provider_name()
    if dimension_errors:
        result['dimension_errors'] = dimension_errors
    return result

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

"""AWS S3 Tables MCP Server file processing utilities.

This module provides utility functions for file processing operations,
particularly focusing on column name conversion and schema transformation.
"""

import os
import pyarrow as pa
import pyarrow.compute as pc
from ..utils import get_s3_client, pyiceberg_load_catalog
from io import BytesIO
from pydantic.alias_generators import to_snake
from pyiceberg.exceptions import NoSuchTableError
from typing import Any, Callable, Dict
from urllib.parse import urlparse


def convert_column_names_to_snake_case(schema: pa.Schema) -> pa.Schema:
    """Convert column names in PyArrow schema to snake_case.

    Args:
        schema: PyArrow schema with original column names

    Returns:
        PyArrow schema with converted column names

    Raises:
        ValueError: If duplicate column names exist after conversion
    """
    # Extract original column names
    original_names = schema.names

    # Convert each column name to snake_case
    converted_names = [to_snake(name) for name in original_names]

    # Check for duplicates after conversion using set and len
    if len(set(converted_names)) != len(converted_names):
        raise ValueError(
            f'Duplicate column names after case conversion. '
            f'Original names: {original_names}. Converted names: {converted_names}'
        )

    # Create new schema with converted column names
    new_fields = []
    for i, field in enumerate(schema):
        new_field = pa.field(
            converted_names[i], field.type, nullable=field.nullable, metadata=field.metadata
        )
        new_fields.append(new_field)

    return pa.schema(new_fields, metadata=schema.metadata)


def convert_temporal_fields_in_table(
    pyarrow_table: pa.Table, target_schema: pa.Schema
) -> pa.Table:
    """Match a PyArrow table to an existing table's schema, converting column types.

    Columns are matched by name, so the file's column order does not matter, and a
    nullable column the file leaves out is filled with nulls. String values such as
    ISO 8601 dates and timestamps are parsed into the target temporal types.

    Conversions must not change values: a value that does not fit the target type,
    such as 1.9 for an integer column or 3000000000 for an int32 column, raises
    ValueError naming the column instead of being truncated or wrapped around.
    Temporal values may still lose sub-microsecond precision, since Iceberg
    timestamps have microsecond precision.

    Args:
        pyarrow_table: PyArrow table read from the source file
        target_schema: Arrow schema of the existing table

    Returns:
        PyArrow table with the target schema's columns, order and types

    Raises:
        ValueError: If the file has columns the table does not have, leaves out a
            non-nullable column, or has values that cannot be converted unchanged
    """
    source_names = pyarrow_table.schema.names
    unknown = [name for name in source_names if name not in target_schema.names]
    if unknown:
        raise ValueError(
            f'Columns not in the table schema: {unknown}. Table columns: {target_schema.names}'
        )

    arrays = []
    for field in target_schema:
        if field.name not in source_names:
            if not field.nullable:
                raise ValueError(f'Required column {field.name!r} is missing from the file')
            arrays.append(pa.chunked_array([pa.nulls(pyarrow_table.num_rows, field.type)]))
            continue

        column = pyarrow_table.column(field.name)
        temporal = pa.types.is_temporal(column.type) and pa.types.is_temporal(field.type)
        try:
            arrays.append(pc.cast(column, field.type, safe=not temporal))
        except (pa.ArrowInvalid, pa.ArrowNotImplementedError) as e:
            raise ValueError(
                f'Cannot convert column {field.name!r} from {column.type} to {field.type}: {e}'
            ) from e

    return pa.Table.from_arrays(arrays, schema=target_schema)


async def import_file_to_table(
    warehouse: str,
    region: str,
    namespace: str,
    table_name: str,
    s3_url: str,
    create_pyarrow_table: Callable[[Any], pa.Table],
    catalog_name: str = 's3tablescatalog',
    preserve_case: bool = False,
) -> Dict:
    """Import data from a file (CSV, Parquet, etc.) into an S3 table using a provided PyArrow table creation function."""
    # Parse S3 URL
    parsed = urlparse(s3_url)
    bucket = parsed.netloc
    key = parsed.path.lstrip('/')

    try:
        # Load Iceberg catalog
        catalog = pyiceberg_load_catalog(
            catalog_name,
            warehouse,
            region,
        )

        # Get S3 client and read the file
        s3_client = get_s3_client()
        response = s3_client.get_object(Bucket=bucket, Key=key)
        file_bytes = response['Body'].read()

        # Create PyArrow Table and Schema (file-like interface)
        file_like = BytesIO(file_bytes)
        pyarrow_table = create_pyarrow_table(file_like)
        pyarrow_schema = pyarrow_table.schema

        # Convert column names to snake_case unless preserve_case is True
        columns_converted = False
        if not preserve_case:
            try:
                pyarrow_schema = convert_column_names_to_snake_case(pyarrow_schema)
                pyarrow_table = pyarrow_table.rename_columns(pyarrow_schema.names)
                columns_converted = True
            except Exception as conv_err:
                return {
                    'status': 'error',
                    'error': f'Column name conversion failed: {str(conv_err)}',
                }

        try:
            # Try to load existing table
            table = catalog.load_table(f'{namespace}.{table_name}')
            # Convert temporal fields to match existing table schema
            target_schema = table.schema().as_arrow()
            pyarrow_table = convert_temporal_fields_in_table(pyarrow_table, target_schema)
        except NoSuchTableError:
            # Table doesn't exist - return error with schema information
            # Build column information from the source file schema
            columns_info = []
            for field in pyarrow_schema:
                columns_info.append({'name': field.name, 'type': str(field.type)})

            return {
                'status': 'error',
                'error': f'Table {namespace}.{table_name} does not exist. Please create the table first before importing data.',
                'columns': columns_info,
            }

        # Append data to Iceberg table
        table.append(pyarrow_table)

        # Build message with warnings if applicable
        message = f'Successfully imported {pyarrow_table.num_rows} rows'
        if columns_converted:
            message += '. WARNING: Column names were converted to snake_case format. To preserve the original case, set preserve_case to True.'

        return {
            'status': 'success',
            'message': message,
            'rows_processed': pyarrow_table.num_rows,
            'file_processed': os.path.basename(key),
            'table_uuid': table.metadata.table_uuid,
            'columns': pyarrow_schema.names,
        }

    except Exception as e:
        return {'status': 'error', 'error': str(e)}

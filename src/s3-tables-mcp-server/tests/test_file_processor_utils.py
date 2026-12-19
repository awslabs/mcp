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

"""Tests for file processor utility functions."""

import pyarrow as pa
import pytest
from awslabs.s3_tables_mcp_server.file_processor.utils import (
    convert_column_names_to_snake_case,
    import_file_to_table,
)
from datetime import datetime
from unittest.mock import MagicMock, patch


class TestConvertColumnNamesToSnakeCase:
    """Test cases for convert_column_names_to_snake_case function."""

    def test_basic_schema_conversion(self):
        """Test basic schema conversion."""
        original_schema = pa.schema(
            [
                pa.field('firstName', pa.string()),
                pa.field('lastName', pa.string()),
                pa.field('customerID', pa.int64()),
            ]
        )

        converted_schema = convert_column_names_to_snake_case(original_schema)

        expected_names = ['first_name', 'last_name', 'customer_id']
        assert converted_schema.names == expected_names

        # Verify field types are preserved
        assert converted_schema.field('first_name').type == pa.string()
        assert converted_schema.field('last_name').type == pa.string()
        assert converted_schema.field('customer_id').type == pa.int64()

    def test_duplicate_detection(self):
        """Test duplicate column name detection after conversion."""
        # These will both convert to 'first_name'
        schema_with_duplicates = pa.schema(
            [
                pa.field('firstName', pa.string()),
                pa.field('first_name', pa.string()),
                pa.field('First Name', pa.string()),
            ]
        )

        with pytest.raises(ValueError) as exc_info:
            convert_column_names_to_snake_case(schema_with_duplicates)

        error_message = str(exc_info.value)
        assert 'Duplicate column names after case conversion' in error_message
        assert str(schema_with_duplicates.names) in error_message
        assert "['first_name', 'first_name', 'first name']" in error_message

    def test_complex_schema_conversion(self):
        """Test conversion with complex column names."""
        original_schema = pa.schema(
            [
                pa.field('Product Price-USD', pa.float64()),
                pa.field('Customer@Email', pa.string()),
                pa.field('XMLHttpRequestID', pa.int64()),
                pa.field('1stColumn', pa.string()),
            ]
        )

        converted_schema = convert_column_names_to_snake_case(original_schema)

        expected_names = [
            'product price_usd',
            'customer@email',
            'xml_http_request_id',
            '1st_column',
        ]
        assert converted_schema.names == expected_names

    def test_metadata_preservation(self):
        """Test that field and schema metadata is preserved."""
        field_metadata = {'description': 'Customer first name'}
        schema_metadata = {'version': '1.0'}

        original_schema = pa.schema(
            [
                pa.field('firstName', pa.string(), metadata=field_metadata),
            ],
            metadata=schema_metadata,
        )

        converted_schema = convert_column_names_to_snake_case(original_schema)

        # PyArrow stores metadata as bytes, so we need to compare appropriately
        assert converted_schema.metadata == original_schema.metadata
        assert (
            converted_schema.field('first_name').metadata
            == original_schema.field('firstName').metadata
        )

    def test_nullable_preservation(self):
        """Test that nullable property is preserved."""
        original_schema = pa.schema(
            [
                pa.field('firstName', pa.string(), nullable=True),
                pa.field('lastName', pa.string(), nullable=False),
            ]
        )

        converted_schema = convert_column_names_to_snake_case(original_schema)

        assert converted_schema.field('first_name').nullable is True
        assert converted_schema.field('last_name').nullable is False

    def test_duplicate_detection_detailed_error_messages(self):
        """Test detailed error messages for duplicate column names."""
        # Test case 1: CamelCase and snake_case collision
        schema1 = pa.schema(
            [
                pa.field('firstName', pa.string()),
                pa.field('first_name', pa.string()),
            ]
        )

        with pytest.raises(ValueError) as exc_info:
            convert_column_names_to_snake_case(schema1)

        error_message = str(exc_info.value)
        assert 'Duplicate column names after case conversion' in error_message
        assert str(schema1.names) in error_message
        assert "['first_name', 'first_name']" in error_message

        # Test case 2: Multiple variations converting to same name
        schema2 = pa.schema(
            [
                pa.field('CustomerID', pa.string()),
                pa.field('customer_id', pa.string()),
                pa.field('Customer ID', pa.string()),
            ]
        )

        with pytest.raises(ValueError) as exc_info:
            convert_column_names_to_snake_case(schema2)

        error_message = str(exc_info.value)
        assert 'Duplicate column names after case conversion' in error_message
        assert str(schema2.names) in error_message
        assert "['customer_id', 'customer_id', 'customer id']" in error_message

        # Test case 3: Multiple duplicate groups
        schema3 = pa.schema(
            [
                pa.field('firstName', pa.string()),
                pa.field('first_name', pa.string()),
                pa.field('lastName', pa.string()),
                pa.field('last_name', pa.string()),
            ]
        )

        with pytest.raises(ValueError) as exc_info:
            convert_column_names_to_snake_case(schema3)

        error_message = str(exc_info.value)
        assert 'Duplicate column names after case conversion' in error_message
        assert str(schema3.names) in error_message
        assert "['first_name', 'first_name', 'last_name', 'last_name']" in error_message

    def test_empty_schema(self):
        """Test handling of empty schema."""
        empty_schema = pa.schema([])
        converted_schema = convert_column_names_to_snake_case(empty_schema)
        assert converted_schema.names == []
        assert len(converted_schema) == 0

    def test_single_column_schema(self):
        """Test handling of single column schema."""
        single_schema = pa.schema([pa.field('FirstName', pa.string())])
        converted_schema = convert_column_names_to_snake_case(single_schema)
        assert converted_schema.names == ['first_name']

    def test_all_data_types_preservation(self):
        """Test that all PyArrow data types are preserved during conversion."""
        original_schema = pa.schema(
            [
                pa.field('StringField', pa.string()),
                pa.field('IntField', pa.int64()),
                pa.field('FloatField', pa.float64()),
                pa.field('BoolField', pa.bool_()),
                pa.field('DateField', pa.date32()),
                pa.field('TimestampField', pa.timestamp('us')),
                pa.field('ListField', pa.list_(pa.int32())),
                pa.field('StructField', pa.struct([('subfield', pa.string())])),
            ]
        )

        converted_schema = convert_column_names_to_snake_case(original_schema)

        expected_names = [
            'string_field',
            'int_field',
            'float_field',
            'bool_field',
            'date_field',
            'timestamp_field',
            'list_field',
            'struct_field',
        ]
        assert converted_schema.names == expected_names

        # Verify all types are preserved
        assert converted_schema.field('string_field').type == pa.string()
        assert converted_schema.field('int_field').type == pa.int64()
        assert converted_schema.field('float_field').type == pa.float64()
        assert converted_schema.field('bool_field').type == pa.bool_()
        assert converted_schema.field('date_field').type == pa.date32()
        assert converted_schema.field('timestamp_field').type == pa.timestamp('us')
        assert converted_schema.field('list_field').type == pa.list_(pa.int32())
        assert converted_schema.field('struct_field').type == pa.struct(
            [('subfield', pa.string())]
        )

    def test_edge_case_column_names(self):
        """Test edge case column names that might cause issues."""
        # Test individual edge cases that don't create duplicates
        individual_cases = [
            ('', ''),
            ('_', '_'),
            ('___', '___'),
            ('123', '123'),
            ('!@#$%', '!@#$%'),
        ]

        for original, expected in individual_cases:
            schema = pa.schema([pa.field(original, pa.string())])
            converted_schema = convert_column_names_to_snake_case(schema)
            assert converted_schema.names == [expected], (
                f"Failed for '{original}' -> expected '{expected}', got '{converted_schema.names[0]}'"
            )

    def test_edge_case_column_names_with_duplicates(self):
        """Test that edge case column names properly trigger duplicate detection."""
        # These edge cases will all convert to '_column', which should trigger duplicate detection
        edge_case_schema = pa.schema(
            [
                pa.field('_', pa.string()),
                pa.field('_', pa.string()),
                pa.field('!@#$%', pa.string()),
                pa.field('!@#$%', pa.string()),
            ]
        )

        with pytest.raises(ValueError) as exc_info:
            convert_column_names_to_snake_case(edge_case_schema)

        error_message = str(exc_info.value)
        assert 'Duplicate column names after case conversion' in error_message
        assert str(edge_case_schema.names) in error_message
        assert "['_', '_', '!@#$%', '!@#$%']" in error_message


@pytest.mark.asyncio
async def test_import_file_to_table_success():
    """Test successful import_file_to_table when table exists."""
    import pyarrow as pa

    warehouse = 'test-warehouse'
    region = 'us-west-2'
    namespace = 'testns'
    table_name = 'testtable'
    s3_url = 's3://bucket/test.csv'
    catalog_name = 's3tablescatalog'
    preserve_case = False

    # Mock S3 client and response
    mock_s3_client = MagicMock()
    mock_body = MagicMock()
    mock_body.read.return_value = b'dummy-bytes'
    mock_s3_client.get_object.return_value = {'Body': mock_body}

    # Use a real pyarrow schema for the dummy table
    initial_schema = pa.schema(
        [
            pa.field('col1', pa.string()),
            pa.field('col2', pa.string()),
        ]
    )

    # Mock pyiceberg catalog and table
    mock_table = MagicMock()
    mock_table.metadata.table_uuid = 'fake-uuid'
    mock_table.append = MagicMock()

    # Mock the schema method to return a proper Arrow schema
    mock_iceberg_schema = MagicMock()
    target_schema = pa.schema([pa.field('col_1', pa.string()), pa.field('col_2', pa.string())])
    mock_iceberg_schema.as_arrow.return_value = target_schema
    mock_table.schema.return_value = mock_iceberg_schema

    mock_catalog = MagicMock()
    mock_catalog.load_table.side_effect = [mock_table]
    mock_catalog.create_table.side_effect = Exception('Should not be called')  # Should not create

    class DummyPyArrowTable:
        def __init__(self, schema, num_rows=2):
            self.schema = schema
            self.num_rows = num_rows

        def rename_columns(self, names):
            # Return a new DummyPyArrowTable with updated schema
            new_schema = pa.schema([pa.field(name, pa.string()) for name in names])
            return DummyPyArrowTable(new_schema, self.num_rows)

        def column(self, name):
            # Return a mock column with string data
            return pa.array(['val1', 'val2'], type=pa.string())

        def cast(self, target_schema, safe=True):
            # Return self with the target schema
            return DummyPyArrowTable(target_schema, self.num_rows)

    dummy_pyarrow_table = DummyPyArrowTable(initial_schema)

    def mock_create_pyarrow_table(file_like):
        return dummy_pyarrow_table

    with (
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.pyiceberg_load_catalog',
            return_value=mock_catalog,
        ) as mock_load_catalog,
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.get_s3_client',
            return_value=mock_s3_client,
        ),
    ):
        result = await import_file_to_table(
            warehouse=warehouse,
            region=region,
            namespace=namespace,
            table_name=table_name,
            s3_url=s3_url,
            create_pyarrow_table=mock_create_pyarrow_table,
            catalog_name=catalog_name,
            preserve_case=preserve_case,
        )

    if result['status'] != 'success':
        print(f'Error: {result.get("error", "Unknown error")}')
    assert result['status'] == 'success'
    assert result['rows_processed'] == 2
    assert result['file_processed'] == 'test.csv'
    assert result['table_uuid'] == 'fake-uuid'
    assert result['columns'] == ['col_1', 'col_2']
    mock_load_catalog.assert_called_once_with(catalog_name, warehouse, region)


@pytest.mark.asyncio
async def test_import_file_to_table_column_conversion_error():
    """Test import_file_to_table handles column name conversion error."""
    import pyarrow as pa

    warehouse = 'test-warehouse'
    region = 'us-west-2'
    namespace = 'testns'
    table_name = 'testtable'
    s3_url = 's3://bucket/test.csv'
    catalog_name = 's3tablescatalog'
    preserve_case = False

    # Mock S3 client and response
    mock_s3_client = MagicMock()
    mock_body = MagicMock()
    mock_body.read.return_value = b'dummy-bytes'
    mock_s3_client.get_object.return_value = {'Body': mock_body}

    # Mock pyiceberg catalog and table
    mock_table = MagicMock()
    mock_table.metadata.table_uuid = 'fake-uuid'
    mock_table.append = MagicMock()
    mock_catalog = MagicMock()
    mock_catalog.load_table.side_effect = [mock_table]
    mock_catalog.create_table.side_effect = Exception('Should not be called')

    # Use a real pyarrow schema for the dummy table
    initial_schema = pa.schema(
        [
            pa.field('col1', pa.string()),
            pa.field('col2', pa.string()),
        ]
    )

    class DummyPyArrowTable:
        def __init__(self, schema, num_rows=2):
            self.schema = schema
            self.num_rows = num_rows

        def rename_columns(self, names):
            new_schema = pa.schema([pa.field(name, pa.string()) for name in names])
            return DummyPyArrowTable(new_schema, self.num_rows)

    dummy_pyarrow_table = DummyPyArrowTable(initial_schema)

    def mock_create_pyarrow_table(file_like):
        return dummy_pyarrow_table

    # Patch convert_column_names_to_snake_case to raise an exception
    with (
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.pyiceberg_load_catalog',
            return_value=mock_catalog,
        ),
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.get_s3_client',
            return_value=mock_s3_client,
        ),
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.convert_column_names_to_snake_case',
            side_effect=Exception('bad columns'),
        ),
    ):
        result = await import_file_to_table(
            warehouse=warehouse,
            region=region,
            namespace=namespace,
            table_name=table_name,
            s3_url=s3_url,
            create_pyarrow_table=mock_create_pyarrow_table,
            catalog_name=catalog_name,
            preserve_case=preserve_case,
        )

    assert result['status'] == 'error'
    assert 'Column name conversion failed' in result['error']
    assert 'bad columns' in result['error']


@pytest.mark.asyncio
async def test_import_file_to_table_create_table_success():
    """Test import_file_to_table creates a new table successfully."""
    import pyarrow as pa
    from pyiceberg.exceptions import NoSuchTableError

    warehouse = 'test-warehouse'
    region = 'us-west-2'
    namespace = 'testns'
    table_name = 'testtable'
    s3_url = 's3://bucket/test.csv'
    catalog_name = 's3tablescatalog'
    preserve_case = False

    # Mock S3 client and response
    mock_s3_client = MagicMock()
    mock_body = MagicMock()
    mock_body.read.return_value = b'dummy-bytes'
    mock_s3_client.get_object.return_value = {'Body': mock_body}

    # Use a real pyarrow schema for the dummy table
    initial_schema = pa.schema(
        [
            pa.field('col1', pa.string()),
            pa.field('col2', pa.string()),
        ]
    )

    class DummyPyArrowTable:
        def __init__(self, schema, num_rows=2):
            self.schema = schema
            self.num_rows = num_rows

        def rename_columns(self, names):
            new_schema = pa.schema([pa.field(name, pa.string()) for name in names])
            return DummyPyArrowTable(new_schema, self.num_rows)

    dummy_pyarrow_table = DummyPyArrowTable(initial_schema)

    def mock_create_pyarrow_table(file_like):
        return dummy_pyarrow_table

    # Mock pyiceberg catalog and table
    mock_table = MagicMock()
    mock_table.metadata.table_uuid = 'fake-uuid'
    mock_table.append = MagicMock()
    mock_catalog = MagicMock()
    # First call to load_table raises NoSuchTableError, then create_table returns mock_table
    mock_catalog.load_table.side_effect = NoSuchTableError('not found')
    mock_catalog.create_table.return_value = mock_table

    with (
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.pyiceberg_load_catalog',
            return_value=mock_catalog,
        ),
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.get_s3_client',
            return_value=mock_s3_client,
        ),
    ):
        result = await import_file_to_table(
            warehouse=warehouse,
            region=region,
            namespace=namespace,
            table_name=table_name,
            s3_url=s3_url,
            create_pyarrow_table=mock_create_pyarrow_table,
            catalog_name=catalog_name,
            preserve_case=preserve_case,
        )

    # Now expects error since table doesn't exist and we don't auto-create
    assert result['status'] == 'error'
    assert 'does not exist' in result['error']
    assert 'Please create the table first' in result['error']
    # Verify columns information is provided
    assert 'columns' in result
    assert len(result['columns']) == 2
    assert result['columns'][0]['name'] == 'col_1'
    assert result['columns'][1]['name'] == 'col_2'


@pytest.mark.asyncio
async def test_import_file_to_table_create_table_failure():
    """Test import_file_to_table handles failure to create a new table."""
    import pyarrow as pa
    from pyiceberg.exceptions import NoSuchTableError

    warehouse = 'test-warehouse'
    region = 'us-west-2'
    namespace = 'testns'
    table_name = 'testtable'
    s3_url = 's3://bucket/test.csv'
    catalog_name = 's3tablescatalog'
    preserve_case = False

    # Mock S3 client and response
    mock_s3_client = MagicMock()
    mock_body = MagicMock()
    mock_body.read.return_value = b'dummy-bytes'
    mock_s3_client.get_object.return_value = {'Body': mock_body}

    # Use a real pyarrow schema for the dummy table
    initial_schema = pa.schema(
        [
            pa.field('col1', pa.string()),
            pa.field('col2', pa.string()),
        ]
    )

    class DummyPyArrowTable:
        def __init__(self, schema, num_rows=2):
            self.schema = schema
            self.num_rows = num_rows

        def rename_columns(self, names):
            new_schema = pa.schema([pa.field(name, pa.string()) for name in names])
            return DummyPyArrowTable(new_schema, self.num_rows)

    dummy_pyarrow_table = DummyPyArrowTable(initial_schema)

    def mock_create_pyarrow_table(file_like):
        return dummy_pyarrow_table

    # Mock pyiceberg catalog and table
    mock_catalog = MagicMock()
    # First call to load_table raises NoSuchTableError, then create_table raises Exception
    mock_catalog.load_table.side_effect = NoSuchTableError('not found')
    mock_catalog.create_table.side_effect = Exception('create failed')

    with (
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.pyiceberg_load_catalog',
            return_value=mock_catalog,
        ),
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.get_s3_client',
            return_value=mock_s3_client,
        ),
    ):
        result = await import_file_to_table(
            warehouse=warehouse,
            region=region,
            namespace=namespace,
            table_name=table_name,
            s3_url=s3_url,
            create_pyarrow_table=mock_create_pyarrow_table,
            catalog_name=catalog_name,
            preserve_case=preserve_case,
        )

    # Now expects error since table doesn't exist (we don't try to create it)
    assert result['status'] == 'error'
    assert 'does not exist' in result['error']
    # Verify columns information is provided
    assert 'columns' in result
    assert len(result['columns']) == 2


@pytest.mark.asyncio
async def test_import_file_to_table_general_exception():
    """Test import_file_to_table handles a general exception."""
    warehouse = 'test-warehouse'
    region = 'us-west-2'
    namespace = 'testns'
    table_name = 'testtable'
    s3_url = 's3://bucket/test.csv'
    catalog_name = 's3tablescatalog'
    preserve_case = False

    # Patch pyiceberg_load_catalog to raise a general exception
    with patch(
        'awslabs.s3_tables_mcp_server.file_processor.utils.pyiceberg_load_catalog',
        side_effect=Exception('general failure'),
    ):
        # create_pyarrow_table is not called, but must be provided
        def dummy_create_pyarrow_table(file_like):
            raise AssertionError('Should not be called')

        result = await import_file_to_table(
            warehouse=warehouse,
            region=region,
            namespace=namespace,
            table_name=table_name,
            s3_url=s3_url,
            create_pyarrow_table=dummy_create_pyarrow_table,
            catalog_name=catalog_name,
            preserve_case=preserve_case,
        )

    assert result['status'] == 'error'
    assert 'general failure' in result['error']


@pytest.mark.asyncio
async def test_convert_temporal_fields_in_table_date():
    """Test convert_temporal_fields_in_table converts date columns correctly."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    # Source table with string dates
    source_table = pa.table({'id': [1, 2], 'birth_date': ['2025-03-14', '1990-01-01']})

    # Target schema with date32 type
    target_schema = pa.schema([pa.field('id', pa.int64()), pa.field('birth_date', pa.date32())])

    converted_table = convert_temporal_fields_in_table(source_table, target_schema)

    assert converted_table.schema == target_schema
    assert converted_table.num_rows == 2
    # Verify the dates were converted
    dates = converted_table.column('birth_date').to_pylist()
    assert str(dates[0]) == '2025-03-14'
    assert str(dates[1]) == '1990-01-01'


@pytest.mark.asyncio
async def test_convert_temporal_fields_in_table_timestamp():
    """Test convert_temporal_fields_in_table converts timestamp columns correctly."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    # Source table with string timestamps
    source_table = pa.table(
        {
            'id': [1, 2],
            'created_at': ['2025-03-14 17:10:34.123456', '2025-03-14T17:10:34'],
        }
    )

    # Target schema with timestamp type
    target_schema = pa.schema(
        [pa.field('id', pa.int64()), pa.field('created_at', pa.timestamp('us'))]
    )

    converted_table = convert_temporal_fields_in_table(source_table, target_schema)

    assert converted_table.schema == target_schema
    assert converted_table.num_rows == 2


@pytest.mark.asyncio
async def test_convert_temporal_fields_in_table_non_string_passthrough():
    """Test convert_temporal_fields_in_table passes through non-string columns."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    # Source table with already correct types
    source_table = pa.table(
        {
            'id': pa.array([1, 2], type=pa.int64()),
            'score': pa.array([95.5, 87.3], type=pa.float64()),
        }
    )

    # Target schema matches source
    target_schema = pa.schema([pa.field('id', pa.int64()), pa.field('score', pa.float64())])

    converted_table = convert_temporal_fields_in_table(source_table, target_schema)

    assert converted_table.schema == target_schema
    assert converted_table.num_rows == 2
    assert converted_table.column('id').to_pylist() == [1, 2]
    assert converted_table.column('score').to_pylist() == [95.5, 87.3]


@pytest.mark.asyncio
async def test_convert_temporal_fields_in_table_mixed_columns():
    """Test convert_temporal_fields_in_table handles mixed column types."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    # Source table with mixed types
    source_table = pa.table(
        {
            'id': [1, 2],
            'name': ['Alice', 'Bob'],
            'birth_date': ['2025-03-14', '1990-01-01'],
            'score': [95.5, 87.3],
        }
    )

    # Target schema with date conversion needed
    target_schema = pa.schema(
        [
            pa.field('id', pa.int64()),
            pa.field('name', pa.string()),
            pa.field('birth_date', pa.date32()),
            pa.field('score', pa.float64()),
        ]
    )

    converted_table = convert_temporal_fields_in_table(source_table, target_schema)

    assert converted_table.schema == target_schema
    assert converted_table.num_rows == 2
    assert converted_table.column('name').to_pylist() == ['Alice', 'Bob']
    assert converted_table.column('score').to_pylist() == [95.5, 87.3]


@pytest.mark.asyncio
async def test_import_file_to_table_with_temporal_conversion():
    """Test import_file_to_table converts temporal fields when appending to existing table."""
    warehouse = 'test-warehouse'
    region = 'us-west-2'
    namespace = 'testns'
    table_name = 'testtable'
    s3_url = 's3://bucket/test.csv'

    # Mock S3 client
    mock_s3_client = MagicMock()
    mock_body = MagicMock()
    mock_body.read.return_value = b'dummy-bytes'
    mock_s3_client.get_object.return_value = {'Body': mock_body}

    # Mock existing table with date schema
    mock_table = MagicMock()
    mock_table.metadata.table_uuid = 'fake-uuid'
    mock_table.append = MagicMock()

    # Mock Iceberg schema with date type
    mock_iceberg_schema = MagicMock()
    mock_iceberg_schema.as_arrow.return_value = pa.schema(
        [pa.field('id', pa.int64()), pa.field('birth_date', pa.date32())]
    )
    mock_table.schema.return_value = mock_iceberg_schema

    mock_catalog = MagicMock()
    mock_catalog.load_table.return_value = mock_table

    # Source table with string dates
    source_table = pa.table({'id': [1, 2], 'birth_date': ['2025-03-14', '1990-01-01']})

    def mock_create_pyarrow_table(file_like):
        return source_table

    with (
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.pyiceberg_load_catalog',
            return_value=mock_catalog,
        ),
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.get_s3_client',
            return_value=mock_s3_client,
        ),
    ):
        result = await import_file_to_table(
            warehouse=warehouse,
            region=region,
            namespace=namespace,
            table_name=table_name,
            s3_url=s3_url,
            create_pyarrow_table=mock_create_pyarrow_table,
            preserve_case=True,
        )

    assert result['status'] == 'success'
    # Verify append was called
    mock_table.append.assert_called_once()
    # Verify the appended table has the correct schema
    appended_table = mock_table.append.call_args[0][0]
    assert appended_table.schema.field('birth_date').type == pa.date32()


@pytest.mark.asyncio
async def test_convert_temporal_fields_fallback_column_by_column():
    """Test convert_temporal_fields_in_table converts column by column, without a whole-table cast."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    # Create a real PyArrow table with string dates
    real_table = pa.table(
        {
            'id': [1, 2, 3],
            'birth_date': ['2025-03-14', '1990-01-01', '2000-12-31'],
            'name': ['Alice', 'Bob', 'Charlie'],
        }
    )

    # Target schema with date32 type
    target_schema = pa.schema(
        [
            pa.field('id', pa.int64()),
            pa.field('birth_date', pa.date32()),
            pa.field('name', pa.string()),
        ]
    )

    # Create a mock table that wraps the real table but fails on cast
    class MockTableWithFailingCast:
        def __init__(self, table):
            self._table = table

        def cast(self, schema, safe=True):
            # Always raise ArrowInvalid to trigger fallback
            raise pa.ArrowInvalid('Direct cast failed - triggering fallback')

        def column(self, name):
            return self._table.column(name)

        @property
        def schema(self):
            return self._table.schema

        @property
        def num_rows(self):
            return self._table.num_rows

    mock_table = MockTableWithFailingCast(real_table)

    converted_table = convert_temporal_fields_in_table(mock_table, target_schema)

    # Verify the conversion succeeded via fallback path
    assert converted_table.schema == target_schema
    assert converted_table.num_rows == 3
    assert converted_table.column('id').to_pylist() == [1, 2, 3]
    assert converted_table.column('name').to_pylist() == ['Alice', 'Bob', 'Charlie']
    # Verify dates were converted
    dates = converted_table.column('birth_date').to_pylist()
    assert str(dates[0]) == '2025-03-14'
    assert str(dates[1]) == '1990-01-01'
    assert str(dates[2]) == '2000-12-31'


@pytest.mark.asyncio
async def test_convert_temporal_fields_fallback_with_individual_column_cast():
    """Test convert_temporal_fields_in_table uses column-by-column casting in fallback path."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    # Create a real PyArrow table with mixed types
    real_table = pa.table(
        {
            'id': [1, 2, 3],
            'score': [100.5, 200.5, 300.5],  # float that needs no conversion
            'name': ['Alice', 'Bob', 'Charlie'],
        }
    )

    # Target schema - same types, so casts should succeed
    target_schema = pa.schema(
        [
            pa.field('id', pa.int64()),
            pa.field('score', pa.float64()),
            pa.field('name', pa.string()),
        ]
    )

    # Create a mock table that wraps the real table but fails on direct cast
    class MockTableWithFailingCast:
        def __init__(self, table):
            self._table = table

        def cast(self, schema, safe=True):
            # Always fail to force fallback to column-by-column
            raise pa.ArrowInvalid('Direct cast failed - forcing fallback')

        def column(self, name):
            return self._table.column(name)

        @property
        def schema(self):
            return self._table.schema

        @property
        def num_rows(self):
            return self._table.num_rows

    mock_table = MockTableWithFailingCast(real_table)

    # The function should fall back to column-by-column conversion
    converted_table = convert_temporal_fields_in_table(mock_table, target_schema)

    # Verify the conversion succeeded via fallback path
    assert converted_table.num_rows == 3
    assert converted_table.schema == target_schema
    assert converted_table.column('id').to_pylist() == [1, 2, 3]
    assert converted_table.column('score').to_pylist() == [100.5, 200.5, 300.5]
    assert converted_table.column('name').to_pylist() == ['Alice', 'Bob', 'Charlie']


def test_convert_temporal_fields_matches_columns_by_name():
    """Columns in a different order than the table are matched by name."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    source_table = pa.table({'name': ['a', 'b'], 'id': [1, 2]})
    target_schema = pa.schema([pa.field('id', pa.int64()), pa.field('name', pa.string())])

    converted_table = convert_temporal_fields_in_table(source_table, target_schema)

    assert converted_table.schema == target_schema
    assert converted_table.to_pylist() == [{'id': 1, 'name': 'a'}, {'id': 2, 'name': 'b'}]


def test_convert_temporal_fields_fills_missing_nullable_column():
    """A nullable column the file leaves out is filled with nulls."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    source_table = pa.table({'id': [1, 2]})
    target_schema = pa.schema([pa.field('id', pa.int64()), pa.field('name', pa.string())])

    converted_table = convert_temporal_fields_in_table(source_table, target_schema)

    assert converted_table.schema == target_schema
    assert converted_table.column('name').to_pylist() == [None, None]


def test_convert_temporal_fields_rejects_missing_required_column():
    """A non-nullable column the file leaves out is an error."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    source_table = pa.table({'name': ['a']})
    target_schema = pa.schema(
        [pa.field('id', pa.int64(), nullable=False), pa.field('name', pa.string())]
    )

    with pytest.raises(ValueError, match="Required column 'id' is missing"):
        convert_temporal_fields_in_table(source_table, target_schema)


def test_convert_temporal_fields_rejects_unknown_column():
    """A column the table does not have is an error."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    source_table = pa.table({'id': [1], 'extra': ['x']})
    target_schema = pa.schema([pa.field('id', pa.int64())])

    with pytest.raises(ValueError, match=r"Columns not in the table schema: \['extra'\]"):
        convert_temporal_fields_in_table(source_table, target_schema)


@pytest.mark.parametrize(
    'values, source_type, target_type',
    [
        ([1.9], pa.float64(), pa.int64()),
        ([3_000_000_000], pa.int64(), pa.int32()),
        ([3_000_000_000.0], pa.float64(), pa.int32()),
    ],
)
def test_convert_temporal_fields_rejects_lossy_numeric_values(values, source_type, target_type):
    """A value that does not fit the target type is an error, not truncated or wrapped."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    source_table = pa.table({'qty': pa.array(values, type=source_type)})
    target_schema = pa.schema([pa.field('qty', target_type)])

    with pytest.raises(ValueError, match="Cannot convert column 'qty'"):
        convert_temporal_fields_in_table(source_table, target_schema)


def test_convert_temporal_fields_keeps_exact_numeric_conversions():
    """Numeric values that fit the target type are converted."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    source_table = pa.table({'qty': pa.array([2.0]), 'n': pa.array([7], type=pa.int64())})
    target_schema = pa.schema([pa.field('qty', pa.int64()), pa.field('n', pa.int32())])

    converted_table = convert_temporal_fields_in_table(source_table, target_schema)

    assert converted_table.to_pylist() == [{'qty': 2, 'n': 7}]


def test_convert_temporal_fields_truncates_sub_microsecond_timestamps():
    """Nanosecond timestamps are converted to the table's microsecond precision."""
    from awslabs.s3_tables_mcp_server.file_processor.utils import (
        convert_temporal_fields_in_table,
    )

    source_table = pa.table({'ts': pa.array([1_000_000_123], type=pa.timestamp('ns'))})
    target_schema = pa.schema([pa.field('ts', pa.timestamp('us'))])

    converted_table = convert_temporal_fields_in_table(source_table, target_schema)

    assert converted_table.column('ts').to_pylist() == [datetime(1970, 1, 1, 0, 0, 1)]


@pytest.mark.asyncio
async def test_import_file_to_table_does_not_append_lossy_values():
    """A lossy value makes the import fail without appending any rows."""
    mock_s3_client = MagicMock()
    mock_s3_client.get_object.return_value = {'Body': MagicMock(read=lambda: b'bytes')}
    mock_table = MagicMock()
    mock_table.schema.return_value.as_arrow.return_value = pa.schema(
        [pa.field('id', pa.int64()), pa.field('qty', pa.int32())]
    )
    mock_catalog = MagicMock()
    mock_catalog.load_table.return_value = mock_table
    source_table = pa.table({'id': [1, 2], 'qty': [1.9, 2.0]})

    with (
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.pyiceberg_load_catalog',
            return_value=mock_catalog,
        ),
        patch(
            'awslabs.s3_tables_mcp_server.file_processor.utils.get_s3_client',
            return_value=mock_s3_client,
        ),
    ):
        result = await import_file_to_table(
            warehouse='test-warehouse',
            region='us-west-2',
            namespace='testns',
            table_name='testtable',
            s3_url='s3://bucket/test.csv',
            create_pyarrow_table=lambda file_like: source_table,
            preserve_case=True,
        )

    assert result['status'] == 'error'
    assert "Cannot convert column 'qty' from double to int32" in result['error']
    mock_table.append.assert_not_called()

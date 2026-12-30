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


"""Tests for catalog discovery."""

import pytest
import sqlglot
from awslabs.redshift_mcp_server import catalog
from awslabs.redshift_mcp_server.catalog import (
    _CATALOG_DATABASES_SQL,
    _DATABASES_SQL,
    _sql_identifier,
    discover_catalogs,
    discover_columns,
    discover_databases,
    discover_schemas,
    discover_tables,
)
from awslabs.redshift_mcp_server.consts import CLUSTER_TYPE_EXPRESS, EXPRESS_IDENTIFIER
from awslabs.redshift_mcp_server.models import RedshiftCatalog, RedshiftDatabase, RedshiftDataModel
from awslabs.redshift_mcp_server.redshift import _APP_NAME_SQL
from helpers import _fake_batch
from sqlglot import exp
from typing import Any, Callable


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('function', 'kwargs'),
    [
        ('discover_catalogs', {'database_name': 'analytics'}),
        ('discover_databases', {'database_name': 'analytics'}),
        (
            'discover_databases',
            {'database_name': 'analytics', 'database_catalog_name': 'my_catalog'},
        ),
        ('discover_schemas', {'schema_database_name': 'analytics'}),
        ('discover_tables', {'table_database_name': 'analytics', 'table_schema_name': 'public'}),
        (
            'discover_columns',
            {
                'column_database_name': 'analytics',
                'column_schema_name': 'public',
                'column_table_name': 't',
            },
        ),
    ],
)
async def test_a_listing_runs_on_the_cluster_and_database_it_names(mocker, function, kwargs):
    """The tools document the named database as the one connected to.

    Connected to 'dev' instead, a listing answered for whatever 'dev' could see, and run on
    another cluster, for a warehouse the caller did not name. The type goes too, since a
    cluster and a workgroup can share a name.
    """
    run = mocker.patch(
        'awslabs.redshift_mcp_server.catalog.redshift.execute_standalone_statement',
        return_value=({'ColumnMetadata': [], 'Records': []}, 'q'),
    )

    await getattr(catalog, function)(cluster_identifier='c1', cluster_type='serverless', **kwargs)

    assert run.call_args.kwargs['cluster_identifier'] == 'c1'
    assert run.call_args.kwargs['cluster_type'] == 'serverless'
    assert run.call_args.kwargs['database_name'] == 'analytics'


class TestDiscoverCatalog:
    """Tests for the SHOW-based discovery of what a warehouse contains."""

    @pytest.mark.asyncio
    async def test_discover_catalogs(self, mocker):
        """Test discover_catalogs function."""
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        # Shuffled column order, so a mapping reading position rather than name lands the
        # id on the name field. Both rows are measured shapes: a Redshift datashare catalog, and
        # an S3 Tables catalog whose name carries the `@`.
        mock_execute_protected.return_value = (
            {
                'ColumnMetadata': [
                    {'name': 'catalog_id'},
                    {'name': 'catalog_name'},
                    {'name': 'catalog_type'},
                ],
                'Records': [
                    [
                        {'stringValue': '123456789012:my_catalog'},
                        {'stringValue': 'my_catalog'},
                        {'stringValue': 'aws:redshift'},
                    ],
                    [
                        {'stringValue': '123456789012:mybucket@s3tablescatalog'},
                        {'stringValue': 'mybucket@s3tablescatalog'},
                        {'stringValue': 's3tables_conn'},
                    ],
                ],
            },
            'query-catalogs-1',
        )

        result = await discover_catalogs('test-cluster', 'provisioned', 'dev')

        assert [catalog.catalog_name for catalog in result] == [
            'my_catalog',
            'mybucket@s3tablescatalog',
        ]
        assert result[0].catalog_type == 'aws:redshift'
        assert result[0].catalog_id == '123456789012:my_catalog'
        # As returned, not normalized: the type column can echo the catalog's Glue connection
        # name rather than its connection type.
        assert result[1].catalog_type == 's3tables_conn'

        # SHOW CATALOGS interpolates nothing and takes no bind parameters.
        mock_execute_protected.assert_called_once()
        assert mock_execute_protected.call_args[1]['sql'] == 'SHOW CATALOGS;'
        assert mock_execute_protected.call_args[1].get('parameters') is None
        # This server's own SQL, so it runs without the read-only wrapper while the guard
        # still applies.
        assert mock_execute_protected.call_args[1]['enforce_read_only'] is False

    @pytest.mark.asyncio
    async def test_discover_catalogs_error(self, mocker):
        """A failed SHOW CATALOGS propagates, service text intact.

        The message is the one a build predating the command answers with, which nothing
        classifies: it reaches the caller as the failure it is rather than as zero catalogs.
        """
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        mock_execute_protected.side_effect = Exception(
            'Statement failed on test-cluster (provisioned): ERROR: unrecognized configuration '
            'parameter "catalogs"'
        )

        with pytest.raises(Exception, match='unrecognized configuration parameter "catalogs"'):
            await discover_catalogs('test-cluster', 'provisioned')

    @pytest.mark.asyncio
    async def test_discover_catalogs_empty(self, mocker):
        """Zero records gives an empty list."""
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        mock_execute_protected.return_value = (
            {
                'ColumnMetadata': [
                    {'name': 'catalog_name'},
                    {'name': 'catalog_type'},
                    {'name': 'catalog_id'},
                ],
                'Records': [],
            },
            'query-catalogs-2',
        )

        assert await discover_catalogs('test-cluster', 'provisioned') == []

    @pytest.mark.asyncio
    async def test_discover_catalogs_optional_fields(self, mocker):
        """Only catalog_name is required: a null cell and an absent column both parse."""
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        mock_execute_protected.return_value = (
            {
                'ColumnMetadata': [
                    {'name': 'catalog_name'},
                    {'name': 'catalog_type'},
                    {'name': 'catalog_id'},
                ],
                'Records': [
                    [
                        {'stringValue': 'my_catalog'},
                        {'isNull': True},
                        {'isNull': True},
                    ]
                ],
            },
            'query-catalogs-3',
        )

        result = await discover_catalogs('test-cluster', 'provisioned')

        assert len(result) == 1
        assert result[0].catalog_name == 'my_catalog'
        assert result[0].catalog_type is None
        assert result[0].catalog_id is None

        # A result set carrying the name column alone parses too: the other two fields are
        # optional, so a narrower column set is not a validation failure.
        mock_execute_protected.return_value = (
            {
                'ColumnMetadata': [{'name': 'catalog_name'}],
                'Records': [[{'stringValue': 'my_catalog'}]],
            },
            'query-catalogs-4',
        )

        result = await discover_catalogs('test-cluster', 'provisioned')

        assert len(result) == 1
        assert result[0].catalog_name == 'my_catalog'
        assert result[0].catalog_type is None
        assert result[0].catalog_id is None

    @pytest.mark.asyncio
    async def test_discover_databases(self, mocker):
        """Test discover_databases function."""
        # Mock execute_standalone_statement
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        # Verify column order is handled correctly.
        mock_execute_protected.return_value = (
            {
                'ColumnMetadata': [
                    {'name': 'database_type'},
                    {'name': 'database_name'},
                    {'name': 'database_isolation_level'},
                    {'name': 'database_owner'},
                    {'name': 'parameters'},
                    {'name': 'database_acl'},
                ],
                'Records': [
                    [
                        {'stringValue': 'local'},
                        {'stringValue': 'dev'},
                        {'stringValue': 'Snapshot Isolation'},
                        {'longValue': 100},
                        {'stringValue': 'encoding=utf8'},
                        {'stringValue': 'user=admin'},
                    ]
                ],
            },
            'query-123',
        )

        result = await discover_databases('test-cluster', 'provisioned', 'dev')

        assert len(result) == 1
        assert result[0].database_name == 'dev'
        assert result[0].database_owner == 100
        assert result[0].database_type == 'local'
        assert result[0].parameters == 'encoding=utf8'
        assert result[0].database_isolation_level == 'Snapshot Isolation'

        # SHOW DATABASES takes no bind parameters.
        sql = mock_execute_protected.call_args[1]['sql']
        assert 'SHOW DATABASES' in sql
        assert mock_execute_protected.call_args[1].get('parameters') is None

        # This server's own SQL, so it runs without the read-only wrapper while the guard
        # still applies.
        assert mock_execute_protected.call_args[1]['enforce_read_only'] is False

    @pytest.mark.asyncio
    async def test_discover_databases_error(self, mocker):
        """Test error handling in discover_databases."""
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        mock_execute_protected.side_effect = Exception('Database discovery failed')

        with pytest.raises(Exception, match='Database discovery failed'):
            await discover_databases('test-cluster', 'provisioned')

    @pytest.mark.asyncio
    async def test_discover_databases_from_catalog(self, mocker):
        """The catalog argument selects the catalog-scoped statement and its column set."""
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        # The four columns the catalog-scoped form returns, the name arriving suffixed
        # `@<parent catalog>`.
        mock_execute_protected.return_value = (
            {
                'ColumnMetadata': [
                    {'name': 'database_name'},
                    {'name': 'database_type'},
                    {'name': 'id'},
                    {'name': 'catalog_name'},
                ],
                'Records': [
                    [
                        {'stringValue': 'dev@my_catalog'},
                        {'stringValue': 'shared'},
                        {'stringValue': 'db-1'},
                        {'stringValue': 'my_catalog'},
                    ]
                ],
            },
            'query-catalog-databases-1',
        )

        result = await discover_databases(
            'test-cluster', 'provisioned', 'dev', database_catalog_name='my_catalog'
        )

        assert len(result) == 1
        assert result[0].database_name == 'dev@my_catalog'
        assert result[0].database_type == 'shared'
        # The `id` column lands on database_id, not on a field named `id`.
        assert result[0].database_id == 'db-1'
        assert result[0].catalog_name == 'my_catalog'

        # The catalog is embedded as a quoted identifier (no bind params).
        mock_execute_protected.assert_called_once()
        call_args = mock_execute_protected.call_args
        assert call_args[1]['sql'] == 'SHOW DATABASES FROM CATALOG "my_catalog";'
        assert call_args[1].get('parameters') is None
        assert call_args[1]['enforce_read_only'] is False

        # A double quote in the catalog name is doubled so the value cannot break out of
        # the identifier (injection-safe).
        mock_execute_protected.return_value = ({'Records': []}, 'query-catalog-databases-2')
        await discover_databases('test-cluster', 'provisioned', 'dev', database_catalog_name='d"b')
        assert mock_execute_protected.call_args[1]['sql'] == 'SHOW DATABASES FROM CATALOG "d""b";'

    @pytest.mark.asyncio
    async def test_discover_databases_from_catalog_error(self, mocker):
        """A failed SHOW DATABASES FROM CATALOG propagates, service text intact."""
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        mock_execute_protected.side_effect = Exception(
            'Statement failed on test-cluster (provisioned): ERROR: syntax error at or near '
            '"CATALOG"'
        )

        with pytest.raises(Exception, match='syntax error at or near "CATALOG"'):
            await discover_databases(
                'test-cluster', 'provisioned', 'dev', database_catalog_name='my_catalog'
            )

    @pytest.mark.asyncio
    async def test_discover_schemas(self, mocker):
        """Test discover_schemas function."""
        # Mock execute_standalone_statement
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        mock_execute_protected.return_value = (
            {
                'ColumnMetadata': [
                    {'name': 'database_name'},
                    {'name': 'schema_name'},
                    {'name': 'schema_owner'},
                    {'name': 'schema_type'},
                    {'name': 'schema_acl'},
                    {'name': 'source_database'},
                    {'name': 'schema_option'},
                ],
                'Records': [
                    [
                        {'stringValue': 'dev'},
                        {'stringValue': 'public'},
                        {'longValue': 100},
                        {'stringValue': 'local'},
                        {'stringValue': 'user=admin'},
                        {'stringValue': None},
                        {'stringValue': None},
                    ]
                ],
            },
            'query-456',
        )

        result = await discover_schemas('test-cluster', 'provisioned', 'dev')

        assert len(result) == 1
        assert result[0].database_name == 'dev'
        assert result[0].schema_name == 'public'
        assert result[0].schema_owner == 100

        # The database is embedded as a quoted identifier (no bind params).
        mock_execute_protected.assert_called_once()
        call_args = mock_execute_protected.call_args
        sql = call_args[1]['sql']
        assert 'SHOW SCHEMAS FROM DATABASE' in sql
        assert '"dev"' in sql
        assert call_args[1].get('parameters') is None

        # A double quote in the database name is doubled so the value cannot
        # break out of the identifier (injection-safe).
        mock_execute_protected.return_value = ({'Records': []}, 'query-457')
        await discover_schemas('test-cluster', 'provisioned', 'd"b')
        assert '"d""b"' in mock_execute_protected.call_args[1]['sql']

    @pytest.mark.asyncio
    async def test_discover_schemas_error(self, mocker):
        """Test error handling in discover_schemas."""
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        mock_execute_protected.side_effect = Exception('Schema discovery failed')

        with pytest.raises(Exception, match='Schema discovery failed'):
            await discover_schemas('test-cluster', 'provisioned', 'dev')

    @pytest.mark.asyncio
    async def test_discover_tables(self, mocker):
        """Test discover_tables function."""
        # Mock execute_standalone_statement
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        mock_execute_protected.return_value = (
            {
                'ColumnMetadata': [
                    {'name': 'database_name'},
                    {'name': 'schema_name'},
                    {'name': 'table_name'},
                    {'name': 'table_type'},
                    {'name': 'table_acl'},
                    {'name': 'remarks'},
                ],
                'Records': [
                    [
                        {'stringValue': 'dev'},
                        {'stringValue': 'public'},
                        {'stringValue': 'users'},
                        {'stringValue': 'TABLE'},
                        {'stringValue': 'user=admin'},
                        {'stringValue': 'User data table'},
                    ]
                ],
            },
            'query-789',
        )

        result = await discover_tables('test-cluster', 'provisioned', 'dev', 'public')

        assert len(result) == 1
        assert result[0].database_name == 'dev'
        assert result[0].schema_name == 'public'
        assert result[0].table_name == 'users'
        # type and acl are mapped by column name, not swapped by position.
        assert result[0].table_type == 'TABLE'
        assert result[0].table_acl == 'user=admin'
        assert result[0].remarks == 'User data table'

        # db.schema is embedded as quoted identifiers (no bind params).
        mock_execute_protected.assert_called_once()
        call_args = mock_execute_protected.call_args
        sql = call_args[1]['sql']
        assert 'SHOW TABLES FROM SCHEMA' in sql
        assert '"dev"."public"' in sql
        assert call_args[1].get('parameters') is None

        # Double quotes in the identifiers are doubled so the values cannot
        # break out of them (injection-safe).
        mock_execute_protected.return_value = ({'Records': []}, 'query-790')
        await discover_tables('test-cluster', 'provisioned', 'd"b', 's"c')
        assert '"d""b"."s""c"' in mock_execute_protected.call_args[1]['sql']

    @pytest.mark.asyncio
    async def test_discover_tables_error(self, mocker):
        """Test error handling in discover_tables."""
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        mock_execute_protected.side_effect = Exception('Table discovery failed')

        with pytest.raises(Exception, match='Table discovery failed'):
            await discover_tables('test-cluster', 'provisioned', 'dev', 'public')

    @pytest.mark.asyncio
    async def test_discover_tables_subtype(self, mocker):
        """`table_subtype` is populated from the full SHOW TABLES column set."""
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        # All eleven columns the service returns, in its own order: `table_subtype` is last,
        # behind four columns the model does not declare. Both measured values - a catalog table
        # and a local one.
        mock_execute_protected.return_value = (
            {
                'ColumnMetadata': [
                    {'name': 'database_name'},
                    {'name': 'schema_name'},
                    {'name': 'table_name'},
                    {'name': 'table_type'},
                    {'name': 'table_acl'},
                    {'name': 'remarks'},
                    {'name': 'owner'},
                    {'name': 'last_altered_time'},
                    {'name': 'last_modified_time'},
                    {'name': 'dist_style'},
                    {'name': 'table_subtype'},
                ],
                'Records': [
                    [
                        {'stringValue': 'awsdatacatalog'},
                        {'stringValue': 'expressdemo'},
                        {'stringValue': 'orders'},
                        {'stringValue': 'EXTERNAL TABLE'},
                        {'stringValue': ''},
                        {'isNull': True},
                        {'isNull': True},
                        {'isNull': True},
                        {'isNull': True},
                        {'stringValue': ''},
                        {'stringValue': 'DATA CATALOG TABLE'},
                    ],
                    [
                        {'stringValue': 'dev'},
                        {'stringValue': 'public'},
                        {'stringValue': 'users'},
                        {'stringValue': 'TABLE'},
                        {'stringValue': 'user=admin'},
                        {'isNull': True},
                        {'longValue': 100},
                        {'stringValue': '2026-08-17 00:00:00'},
                        {'stringValue': '2026-08-17 00:00:00'},
                        {'stringValue': 'AUTO(ALL)'},
                        {'stringValue': 'REGULAR TABLE'},
                    ],
                ],
            },
            'query-791',
        )

        result = await discover_tables('test-cluster', 'provisioned', 'dev', 'public')

        assert [table.table_subtype for table in result] == [
            'DATA CATALOG TABLE',
            'REGULAR TABLE',
        ]
        # The four undeclared columns between `remarks` and `table_subtype` shift nothing:
        # mapping is by name, so the declared fields still carry their own values.
        assert [table.table_type for table in result] == ['EXTERNAL TABLE', 'TABLE']
        assert [table.table_name for table in result] == ['orders', 'users']
        assert [table.table_acl for table in result] == ['', 'user=admin']
        # And they stay dropped rather than surfacing on the model.
        assert not hasattr(result[0], 'owner')
        assert not hasattr(result[0], 'dist_style')

    @pytest.mark.asyncio
    async def test_discover_columns(self, mocker):
        """Test discover_columns function."""
        # Mock execute_standalone_statement
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        mock_execute_protected.return_value = (
            {
                'ColumnMetadata': [
                    {'name': 'database_name'},
                    {'name': 'schema_name'},
                    {'name': 'table_name'},
                    {'name': 'column_name'},
                    {'name': 'ordinal_position'},
                    {'name': 'column_default'},
                    {'name': 'is_nullable'},
                    {'name': 'data_type'},
                    {'name': 'character_maximum_length'},
                    {'name': 'numeric_precision'},
                    {'name': 'numeric_scale'},
                    {'name': 'remarks'},
                ],
                'Records': [
                    [
                        {'stringValue': 'dev'},
                        {'stringValue': 'public'},
                        {'stringValue': 'users'},
                        {'stringValue': 'id'},
                        {'longValue': 1},
                        {'stringValue': None},
                        {'stringValue': 'NO'},
                        {'stringValue': 'integer'},
                        {'longValue': None},
                        {'longValue': 32},
                        {'longValue': 0},
                        {'stringValue': 'Primary key'},
                    ]
                ],
            },
            'query-101',
        )

        result = await discover_columns('test-cluster', 'provisioned', 'dev', 'public', 'users')

        assert len(result) == 1
        assert result[0].database_name == 'dev'
        assert result[0].schema_name == 'public'
        assert result[0].table_name == 'users'
        assert result[0].column_name == 'id'
        assert result[0].ordinal_position == 1
        assert result[0].data_type == 'integer'

        # db.schema.table is embedded as quoted identifiers (no bind params).
        mock_execute_protected.assert_called_once()
        call_args = mock_execute_protected.call_args
        sql = call_args[1]['sql']
        assert 'SHOW COLUMNS FROM TABLE' in sql
        assert '"dev"."public"."users"' in sql
        assert call_args[1].get('parameters') is None

        # Double quotes in the identifiers are doubled so the values cannot
        # break out of them (injection-safe).
        mock_execute_protected.return_value = ({'Records': []}, 'query-102')
        await discover_columns('test-cluster', 'provisioned', 'd"b', 's"c', 't"l')
        assert '"d""b"."s""c"."t""l"' in mock_execute_protected.call_args[1]['sql']

    @pytest.mark.asyncio
    async def test_discover_columns_error(self, mocker):
        """Test error handling in discover_columns."""
        mock_execute_protected = mocker.patch(
            'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
        )
        mock_execute_protected.side_effect = Exception('Column discovery failed')

        with pytest.raises(Exception, match='Column discovery failed'):
            await discover_columns('test-cluster', 'provisioned', 'dev', 'public', 'users')


# Cells of each statement's result set, one value per column, in the order the service declares
# them. The reorderings below move these pairs whole, so a mapping that read column position
# rather than column name lands a value on the wrong field.
_CATALOGS_CELLS = (
    ('catalog_name', 'my_catalog'),
    ('catalog_type', 'aws:redshift'),
    ('catalog_id', '123456789012:my_catalog'),
)
_CATALOGS_FIELDS = {
    'catalog_name': 'my_catalog',
    'catalog_type': 'aws:redshift',
    'catalog_id': '123456789012:my_catalog',
}

_DATABASES_CELLS = (
    ('database_name', 'dev'),
    ('database_owner', 100),
    ('database_type', 'local'),
    ('database_acl', 'user=admin'),
    ('parameters', 'encoding=utf8'),
    ('database_isolation_level', 'Snapshot Isolation'),
)
_DATABASES_FIELDS = {
    'database_name': 'dev',
    'database_owner': 100,
    'database_type': 'local',
    'database_acl': 'user=admin',
    'parameters': 'encoding=utf8',
    'database_isolation_level': 'Snapshot Isolation',
}

# The `id` column is expected on `database_id`, the field name being what a caller reads back.
_CATALOG_DATABASES_CELLS = (
    ('database_name', 'dev@my_catalog'),
    ('database_type', 'shared'),
    ('id', 'db-1'),
    ('catalog_name', 'my_catalog'),
)
_CATALOG_DATABASES_FIELDS = {
    'database_name': 'dev@my_catalog',
    'database_type': 'shared',
    'database_id': 'db-1',
    'catalog_name': 'my_catalog',
}


def _result_set(cells: tuple[tuple[str, Any], ...]) -> dict:
    """Build a one-record Data API result set from ordered (column name, value) pairs."""
    return {
        'ColumnMetadata': [{'name': name} for name, _ in cells],
        'Records': [
            [
                {'longValue': value} if isinstance(value, int) else {'stringValue': value}
                for _, value in cells
            ]
        ],
    }


def _interleaved(cells: tuple[tuple[str, Any], ...]) -> tuple[tuple[str, Any], ...]:
    """Reorder by taking from both ends alternately, giving neither declared nor reversed order."""
    remaining = list(cells)
    reordered = []
    while remaining:
        reordered.append(remaining.pop(0))
        if remaining:
            reordered.append(remaining.pop())
    return tuple(reordered)


def _with_unclaimed(cells: tuple[tuple[str, Any], ...]) -> tuple[tuple[str, Any], ...]:
    """Append one column no field claims, which the mapping must ignore."""
    return tuple(cells) + (('unclaimed_column', 'ignored'),)


def _mapped(
    model_cls: type[RedshiftDataModel], cells: tuple[tuple[str, Any], ...]
) -> Callable[[], list[Any]]:
    """Defer mapping a result set of these cells, so a table row stays a value."""
    return lambda: model_cls.from_redshift_response(_result_set(cells))


# With `database_catalog_name` set, discover_databases sends exactly one statement, the catalog-
# scoped form, with the name rendered as one quoted identifier that parses back equal to the
# input; without it, the plain form, carrying no FROM CATALOG. Neither passes bind parameters.
#
# "Exactly one statement" is asserted by parsing what was sent rather than by counting calls: a
# call count of one says nothing about a value that closed the identifier and appended a second
# statement, which is what the injection case is. The affixes come from the constant, so the
# rendered identifier is recovered without restating the statement text here.
@pytest.mark.parametrize(
    'catalog_name',
    [
        pytest.param(None, id='no-catalog-selects-the-plain-form'),
        pytest.param('awsdatacatalog', id='glue-data-catalog'),
        pytest.param('s3tablescatalog', id='s3-tables-catalog'),
        pytest.param('MixedCase', id='case-preserved-by-quoting'),
        pytest.param('weird name', id='spaces-require-quoting'),
        pytest.param('d"b', id='embedded-quote-doubled'),
        pytest.param('"; DROP TABLE users; --', id='injection-attempt-via-a-quote'),
    ],
)
@pytest.mark.asyncio
async def test_property_statement_selection_and_catalog_rendering(
    catalog_name: str | None, mocker
):
    """The argument selects the statement, and the catalog goes in quoted."""
    mock_execute_protected = mocker.patch(
        'awslabs.redshift_mcp_server.redshift.execute_standalone_statement'
    )
    mock_execute_protected.return_value = ({'Records': []}, 'query-1')

    await discover_databases(
        'test-cluster', 'provisioned', 'dev', database_catalog_name=catalog_name
    )

    mock_execute_protected.assert_called_once()
    sql = mock_execute_protected.call_args[1]['sql']
    assert mock_execute_protected.call_args[1].get('parameters') is None

    # One statement, whatever the value: nothing the catalog carries can add a second.
    assert len(sqlglot.parse(sql, read='redshift')) == 1

    if catalog_name is None:
        assert sql == _DATABASES_SQL
        assert 'FROM CATALOG' not in sql
        return

    head, tail = _CATALOG_DATABASES_SQL.split('{catalog}')
    assert sql.startswith(head) and sql.endswith(tail)

    # The rendered catalog parses back to the value the caller passed, as TestSqlIdentifier
    # asserts of `_sql_identifier` itself. Parsed inside a SELECT because the SHOW form falls
    # back to a bare Command, whose tail sqlglot keeps as text rather than as an identifier.
    rendered = sql[len(head) : len(sql) - len(tail)]
    identifier = sqlglot.parse_one(f'SELECT * FROM {rendered}', read='redshift').find(
        exp.Identifier
    )
    assert identifier is not None
    assert identifier.name == catalog_name


# For any order of a statement's result columns, and any extra column no field claims,
# from_redshift_response produces the same field values, the `id` column landing on
# `database_id`. The comparison excludes unset fields: which fields a statement leaves unset is
# the subject of the test after this one.
#
# The last row is not a permutation case. It fills `database_id` by its field name rather than
# from the `id` column, which the `AliasChoices` on that field keeps working. It goes through
# model_validate rather than the constructor because pyright reads the positional None defaults
# of the six older fields as required.
@pytest.mark.parametrize(
    ('build', 'expected'),
    [
        pytest.param(
            _mapped(RedshiftCatalog, _CATALOGS_CELLS), _CATALOGS_FIELDS, id='catalogs-declared'
        ),
        pytest.param(
            _mapped(RedshiftCatalog, tuple(reversed(_CATALOGS_CELLS))),
            _CATALOGS_FIELDS,
            id='catalogs-reversed',
        ),
        pytest.param(
            _mapped(RedshiftCatalog, _interleaved(_CATALOGS_CELLS)),
            _CATALOGS_FIELDS,
            id='catalogs-interleaved',
        ),
        pytest.param(
            _mapped(RedshiftCatalog, _with_unclaimed(_CATALOGS_CELLS)),
            _CATALOGS_FIELDS,
            id='catalogs-declared-plus-unclaimed',
        ),
        pytest.param(
            _mapped(RedshiftCatalog, _with_unclaimed(tuple(reversed(_CATALOGS_CELLS)))),
            _CATALOGS_FIELDS,
            id='catalogs-reversed-plus-unclaimed',
        ),
        pytest.param(
            _mapped(RedshiftCatalog, _with_unclaimed(_interleaved(_CATALOGS_CELLS))),
            _CATALOGS_FIELDS,
            id='catalogs-interleaved-plus-unclaimed',
        ),
        pytest.param(
            _mapped(RedshiftDatabase, _DATABASES_CELLS), _DATABASES_FIELDS, id='databases-declared'
        ),
        pytest.param(
            _mapped(RedshiftDatabase, tuple(reversed(_DATABASES_CELLS))),
            _DATABASES_FIELDS,
            id='databases-reversed',
        ),
        pytest.param(
            _mapped(RedshiftDatabase, _interleaved(_DATABASES_CELLS)),
            _DATABASES_FIELDS,
            id='databases-interleaved',
        ),
        pytest.param(
            _mapped(RedshiftDatabase, _with_unclaimed(_DATABASES_CELLS)),
            _DATABASES_FIELDS,
            id='databases-declared-plus-unclaimed',
        ),
        pytest.param(
            _mapped(RedshiftDatabase, _with_unclaimed(tuple(reversed(_DATABASES_CELLS)))),
            _DATABASES_FIELDS,
            id='databases-reversed-plus-unclaimed',
        ),
        pytest.param(
            _mapped(RedshiftDatabase, _with_unclaimed(_interleaved(_DATABASES_CELLS))),
            _DATABASES_FIELDS,
            id='databases-interleaved-plus-unclaimed',
        ),
        pytest.param(
            _mapped(RedshiftDatabase, _CATALOG_DATABASES_CELLS),
            _CATALOG_DATABASES_FIELDS,
            id='catalog-databases-declared',
        ),
        pytest.param(
            _mapped(RedshiftDatabase, tuple(reversed(_CATALOG_DATABASES_CELLS))),
            _CATALOG_DATABASES_FIELDS,
            id='catalog-databases-reversed',
        ),
        pytest.param(
            _mapped(RedshiftDatabase, _interleaved(_CATALOG_DATABASES_CELLS)),
            _CATALOG_DATABASES_FIELDS,
            id='catalog-databases-interleaved',
        ),
        pytest.param(
            _mapped(RedshiftDatabase, _with_unclaimed(_CATALOG_DATABASES_CELLS)),
            _CATALOG_DATABASES_FIELDS,
            id='catalog-databases-declared-plus-unclaimed',
        ),
        pytest.param(
            _mapped(RedshiftDatabase, _with_unclaimed(tuple(reversed(_CATALOG_DATABASES_CELLS)))),
            _CATALOG_DATABASES_FIELDS,
            id='catalog-databases-reversed-plus-unclaimed',
        ),
        pytest.param(
            _mapped(RedshiftDatabase, _with_unclaimed(_interleaved(_CATALOG_DATABASES_CELLS))),
            _CATALOG_DATABASES_FIELDS,
            id='catalog-databases-interleaved-plus-unclaimed',
        ),
        pytest.param(
            lambda: [
                RedshiftDatabase.model_validate(
                    {'database_name': 'dev@my_catalog', 'database_id': 'db-1'}
                )
            ],
            {'database_name': 'dev@my_catalog', 'database_id': 'db-1'},
            id='catalog-databases-by-field-name',
        ),
    ],
)
def test_property_result_mapping_by_column_name(
    build: Callable[[], list[Any]], expected: dict[str, Any]
):
    """Mapping goes by column name, so column order and unclaimed columns do not matter."""
    models = build()

    assert len(models) == 1
    assert models[0].model_dump(exclude_none=True) == expected


# For a record of either database statement's shape, every RedshiftDatabase field outside that
# statement's column set is unset. This does not follow from the mapping test above: a model
# defaulting a column it was not sent to an empty string would map every column it was sent
# correctly and still break the reading an unset field carries, that it does not apply.
@pytest.mark.parametrize(
    ('cells', 'unset_fields'),
    [
        pytest.param(
            _DATABASES_CELLS,
            ('database_id', 'catalog_name'),
            id='databases-leaves-the-catalog-scoped-fields-unset',
        ),
        pytest.param(
            _CATALOG_DATABASES_CELLS,
            ('database_owner', 'database_acl', 'parameters', 'database_isolation_level'),
            id='catalog-databases-leaves-the-plain-only-fields-unset',
        ),
    ],
)
def test_property_each_statement_populates_only_its_own_fields(
    cells: tuple[tuple[str, Any], ...], unset_fields: tuple[str, ...]
):
    """A field the issued statement returns no column for stays None."""
    models = RedshiftDatabase.from_redshift_response(_result_set(cells))

    assert len(models) == 1
    for field in unset_fields:
        assert getattr(models[0], field) is None


class TestExpressMetadata:
    """Express discovery connects to `dev` on its workgroup; the SQL alone names the database."""

    def _data_client(self, mocker, records):
        """Wire a Data API client that runs one batch and returns `records` as its result."""
        client = mocker.Mock()
        # Each ends in a failure, because running out inside asyncio.to_thread hangs.
        client.batch_execute_statement.side_effect = [
            {'Id': 'batch-id', 'Status': 'FINISHED'},
            AssertionError('submitted more often than scripted'),
        ]
        client.describe_statement.side_effect = [
            _fake_batch(['FINISHED', {'has_result_set': True}]),
            AssertionError('described more often than scripted'),
        ]
        client.get_statement_result.side_effect = [
            records,
            AssertionError('read more often than scripted'),
        ]
        mocker.patch(
            'awslabs.redshift_mcp_server.redshift.client_manager.redshift_data_client',
            return_value=client,
        )
        return client

    @pytest.mark.asyncio
    async def test_catalogs_on_express_are_listed_unwrapped_against_dev(self, mocker):
        """The default `dev` reaches Express as the request's database, on its workgroup."""
        discover = mocker.patch(
            'awslabs.redshift_mcp_server.clusters.discover_clusters',
            side_effect=AssertionError('Express was looked up'),
        )
        client = self._data_client(mocker, _result_set(_CATALOGS_CELLS))

        catalogs = await discover_catalogs(EXPRESS_IDENTIFIER, CLUSTER_TYPE_EXPRESS)

        discover.assert_not_called()
        (request,) = [call.kwargs for call in client.batch_execute_statement.call_args_list]
        # This server's own SQL, so unwrapped, as discovery runs on every cluster.
        assert request['Sqls'] == [_APP_NAME_SQL, 'SHOW CATALOGS;']
        assert request['WorkgroupName'] == 'express-default'
        assert request['Database'] == 'dev'
        assert 'ClusterIdentifier' not in request
        assert [catalog.catalog_name for catalog in catalogs] == ['my_catalog']

    @pytest.mark.parametrize(
        'database_name',
        [
            pytest.param('awsdatacatalog', id='glue-data-catalog'),
            pytest.param('mybucket@s3tablescatalog', id='s3-tables-catalog'),
        ],
    )
    @pytest.mark.asyncio
    async def test_metadata_on_express_reaches_a_database_other_than_dev(
        self, mocker, database_name
    ):
        """The caller's database reaches the engine through the SQL, and the request names `dev`.

        Both halves are needed: the service refuses `awsdatacatalog` as a request's database,
        and a request without the database in its SQL describes the wrong one. The `@` form is
        one identifier only because `_sql_identifier` quotes it.
        """
        discover = mocker.patch(
            'awslabs.redshift_mcp_server.clusters.discover_clusters',
            side_effect=AssertionError('Express was looked up'),
        )
        # The shape an Express SHOW SCHEMAS answers with: EXTERNAL schemas, a NULL owner, and
        # empty strings in the trailing three columns.
        records = {
            'ColumnMetadata': [
                {'name': 'database_name'},
                {'name': 'schema_name'},
                {'name': 'schema_owner'},
                {'name': 'schema_type'},
                {'name': 'schema_acl'},
                {'name': 'source_database'},
                {'name': 'schema_option'},
            ],
            'Records': [
                [
                    {'stringValue': database_name},
                    {'stringValue': 'probe_ns'},
                    {'isNull': True},
                    {'stringValue': 'EXTERNAL'},
                    {'stringValue': ''},
                    {'stringValue': ''},
                    {'stringValue': ''},
                ]
            ],
        }
        client = self._data_client(mocker, records)

        schemas = await discover_schemas(EXPRESS_IDENTIFIER, CLUSTER_TYPE_EXPRESS, database_name)

        discover.assert_not_called()
        (request,) = [call.kwargs for call in client.batch_execute_statement.call_args_list]
        # Literal, quotes included: bare interpolation would split the `@` form into two names.
        assert request['Sqls'] == [
            _APP_NAME_SQL,
            f'SHOW SCHEMAS FROM DATABASE "{database_name}";',
        ]
        assert request['WorkgroupName'] == 'express-default'
        assert request['Database'] == 'dev'
        assert 'ClusterIdentifier' not in request
        assert [schema.schema_name for schema in schemas] == ['probe_ns']


class TestSqlIdentifier:
    """`_sql_identifier` renders a value as one safely-quoted identifier that round-trips unchanged."""

    @pytest.mark.parametrize(
        'value',
        [
            'dev',
            'sample_data_dev',
            'MixedCase',  # case is preserved because the identifier is quoted
            'weird name',  # spaces require quoting
            'd"b',  # embedded double quote must be doubled
            'a""b',  # an already-doubled sequence still round-trips
            'a\\',  # trailing backslash must not escape the closing quote
            '"; DROP TABLE users; --',  # injection attempt via a double quote
            "'; DROP TABLE users; --",  # single quotes are not special in an identifier
        ],
    )
    def test_value_round_trips_as_a_single_identifier(self, value):
        """Parsing the rendered identifier yields exactly one identifier equal to the input."""
        statement = 'SELECT * FROM ' + _sql_identifier(value)

        # Exactly one statement -- the value cannot introduce extra statements.
        statements = sqlglot.parse(statement, read='redshift')
        assert len(statements) == 1

        # The parsed identifier's name equals the original input.
        identifier = sqlglot.parse_one(statement, read='redshift').find(exp.Identifier)
        assert identifier is not None
        assert identifier.name == value

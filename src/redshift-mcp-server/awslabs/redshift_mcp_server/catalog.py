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

"""What a warehouse contains, asked of the warehouse itself with SHOW."""

from awslabs.redshift_mcp_server import redshift
from awslabs.redshift_mcp_server.models import (
    RedshiftCatalog,
    RedshiftColumn,
    RedshiftDatabase,
    RedshiftSchema,
    RedshiftTable,
)
from loguru import logger
from sqlglot import exp


# The SHOW statements discovery runs. Templated rather than parameterised, because the Data
# API's placeholders bind values and these positions are identifiers, which is why every one
# goes through _sql_identifier first. Their results are read by column name, so a column
# SHOW adds or reorders changes nothing, and one it renames fails loudly if the field is required
# and reads as null if it is optional.
_CATALOGS_SQL = 'SHOW CATALOGS;'
_DATABASES_SQL = 'SHOW DATABASES;'
_CATALOG_DATABASES_SQL = 'SHOW DATABASES FROM CATALOG {catalog};'
_SCHEMAS_SQL = 'SHOW SCHEMAS FROM DATABASE {database};'
_TABLES_SQL = 'SHOW TABLES FROM SCHEMA {database}.{schema};'
_COLUMNS_SQL = 'SHOW COLUMNS FROM TABLE {database}.{schema}.{table};'


def _sql_identifier(value: str) -> str:
    """Render a value as a Redshift SQL identifier, safely quoted and escaped."""
    return exp.to_identifier(value, quoted=True).sql(dialect='redshift')


async def discover_catalogs(
    cluster_identifier: str, cluster_type: str, database_name: str = 'dev'
) -> list[RedshiftCatalog]:
    """Discover the catalogs a Redshift target reaches.

    Args:
        cluster_identifier: The cluster identifier to query.
        cluster_type: `provisioned`, `serverless` or `express`.
        database_name: The database to connect to. A provisioned or serverless target cannot
            run a statement without one; an Express target ignores the value.

    Returns:
        List of RedshiftCatalog models.
    """
    try:
        logger.info(f'Discovering catalogs in cluster {cluster_identifier}')

        results_response, _ = await redshift.execute_standalone_statement(
            cluster_identifier=cluster_identifier,
            database_name=database_name,
            sql=_CATALOGS_SQL,
            enforce_read_only=False,
            cluster_type=cluster_type,
        )

        catalogs = RedshiftCatalog.from_redshift_response(results_response)
        logger.info(f'Found {len(catalogs)} catalogs in cluster {cluster_identifier}')
        return catalogs

    except Exception as e:
        logger.error(f'Error discovering catalogs in cluster {cluster_identifier}: {str(e)}')
        raise


async def discover_databases(
    cluster_identifier: str,
    cluster_type: str,
    database_name: str = 'dev',
    database_catalog_name: str | None = None,
) -> list[RedshiftDatabase]:
    """Discover the databases in a Redshift cluster, or in one catalog it reaches.

    Args:
        cluster_identifier: The cluster identifier to query.
        cluster_type: `provisioned`, `serverless` or `express`.
        database_name: The database to connect to.
        database_catalog_name: The catalog whose child databases to list. Omitted, the
            listing covers the target's own databases.

    Returns:
        List of RedshiftDatabase models.
    """
    # Same None test the statement selection below uses, so the log names a catalog exactly
    # when the catalog-scoped statement is the one sent.
    scope = '' if database_catalog_name is None else f' in catalog {database_catalog_name}'
    try:
        logger.info(f'Discovering databases{scope} in cluster {cluster_identifier}')

        sql = (
            _DATABASES_SQL
            if database_catalog_name is None
            else _CATALOG_DATABASES_SQL.format(catalog=_sql_identifier(database_catalog_name))
        )

        results_response, _ = await redshift.execute_standalone_statement(
            cluster_identifier=cluster_identifier,
            database_name=database_name,
            sql=sql,
            # This server's own SQL, so it does not police itself.
            enforce_read_only=False,
            cluster_type=cluster_type,
        )

        databases = RedshiftDatabase.from_redshift_response(results_response)
        logger.info(f'Found {len(databases)} databases{scope} in cluster {cluster_identifier}')
        return databases

    except Exception as e:
        logger.error(
            f'Error discovering databases{scope} in cluster {cluster_identifier}: {str(e)}'
        )
        raise


async def discover_schemas(
    cluster_identifier: str, cluster_type: str, schema_database_name: str
) -> list[RedshiftSchema]:
    """Discover the schemas in a Redshift database.

    Args:
        cluster_identifier: The cluster identifier to query.
        cluster_type: `provisioned`, `serverless` or `express`.
        schema_database_name: The database name to filter schemas for. Also the database connected to.

    Returns:
        List of RedshiftSchema models.
    """
    try:
        logger.info(
            f'Discovering schemas in database {schema_database_name} in cluster {cluster_identifier}'
        )

        results_response, _ = await redshift.execute_standalone_statement(
            cluster_identifier=cluster_identifier,
            database_name=schema_database_name,
            sql=_SCHEMAS_SQL.format(database=_sql_identifier(schema_database_name)),
            enforce_read_only=False,
            cluster_type=cluster_type,
        )

        schemas = RedshiftSchema.from_redshift_response(results_response)
        logger.info(
            f'Found {len(schemas)} schemas in database {schema_database_name} in cluster {cluster_identifier}'
        )
        return schemas

    except Exception as e:
        logger.error(
            f'Error discovering schemas in database {schema_database_name} in cluster {cluster_identifier}: {str(e)}'
        )
        raise


async def discover_tables(
    cluster_identifier: str,
    cluster_type: str,
    table_database_name: str,
    table_schema_name: str,
) -> list[RedshiftTable]:
    """Discover the tables in a Redshift schema.

    Args:
        cluster_identifier: The cluster identifier to query.
        cluster_type: `provisioned`, `serverless` or `express`.
        table_database_name: The database name to filter tables for. Also the database connected to.
        table_schema_name: The schema name to filter tables for.

    Returns:
        List of RedshiftTable models.
    """
    try:
        logger.info(
            f'Discovering tables in schema {table_schema_name} in database {table_database_name} in cluster {cluster_identifier}'
        )

        results_response, _ = await redshift.execute_standalone_statement(
            cluster_identifier=cluster_identifier,
            database_name=table_database_name,
            sql=_TABLES_SQL.format(
                database=_sql_identifier(table_database_name),
                schema=_sql_identifier(table_schema_name),
            ),
            enforce_read_only=False,
            cluster_type=cluster_type,
        )

        tables = RedshiftTable.from_redshift_response(results_response)
        logger.info(
            f'Found {len(tables)} tables in schema {table_schema_name} in database {table_database_name} in cluster {cluster_identifier}'
        )
        return tables

    except Exception as e:
        logger.error(
            f'Error discovering tables in schema {table_schema_name} in database {table_database_name} in cluster {cluster_identifier}: {str(e)}'
        )
        raise


async def discover_columns(
    cluster_identifier: str,
    cluster_type: str,
    column_database_name: str,
    column_schema_name: str,
    column_table_name: str,
) -> list[RedshiftColumn]:
    """Discover the columns in a Redshift table.

    Args:
        cluster_identifier: The cluster identifier to query.
        cluster_type: `provisioned`, `serverless` or `express`.
        column_database_name: The database name to filter columns for. Also the database connected to.
        column_schema_name: The schema name to filter columns for.
        column_table_name: The table name to filter columns for.

    Returns:
        List of RedshiftColumn models.
    """
    try:
        logger.info(
            f'Discovering columns in table {column_table_name} in schema {column_schema_name} in database {column_database_name} in cluster {cluster_identifier}'
        )

        results_response, _ = await redshift.execute_standalone_statement(
            cluster_identifier=cluster_identifier,
            database_name=column_database_name,
            sql=_COLUMNS_SQL.format(
                database=_sql_identifier(column_database_name),
                schema=_sql_identifier(column_schema_name),
                table=_sql_identifier(column_table_name),
            ),
            enforce_read_only=False,
            cluster_type=cluster_type,
        )

        columns = RedshiftColumn.from_redshift_response(results_response)
        logger.info(
            f'Found {len(columns)} columns in table {column_table_name} in schema {column_schema_name} in database {column_database_name} in cluster {cluster_identifier}'
        )
        return columns

    except Exception as e:
        logger.error(
            f'Error discovering columns in table {column_table_name} in schema {column_schema_name} in database {column_database_name} in cluster {cluster_identifier}: {str(e)}'
        )
        raise

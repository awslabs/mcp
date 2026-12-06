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

"""Redshift MCP Server Pydantic models."""

from datetime import datetime
from pydantic import AliasChoices, BaseModel, Field
from typing import Any, Dict, NamedTuple, Optional, TypeVar


RedshiftDataModelT = TypeVar('RedshiftDataModelT', bound='RedshiftDataModel')


class ClusterKey(NamedTuple):
    """A cluster's identifier and type: the key of everything this server holds per cluster.

    That is open transactions, the per-target cap and the batch-denial latch. The type is part of
    it because the two AWS namespaces are separate, so a provisioned cluster and a workgroup can
    share a name.

    A tuple rather than a joined string, like `Target` and the transaction key: joined with a
    separator, a database or transaction name containing it made two keys equal.
    """

    identifier: str
    type: str

    def __str__(self) -> str:
        """Show it in errors and the log as `<identifier> (<type>)`.

        Not as `<type>:<identifier>`, which looks like an identifier to pass back.
        """
        return f'{self.identifier} ({self.type})'


class Target(NamedTuple):
    """A cluster and a database: where a statement runs, and what the transaction cap counts."""

    cluster: ClusterKey
    database: str

    def __str__(self) -> str:
        """Show it as `<cluster>:<database>`."""
        return f'{self.cluster}:{self.database}'


class RedshiftDataModel(BaseModel):
    """Base for models built from a Redshift Data API result set.

    Subclasses declare their fields named to match the SHOW result columns.
    `from_redshift_response` maps result columns to those fields by name, so
    parsing is independent of column order; unknown columns are ignored.
    """

    @staticmethod
    def cell_value(cell: dict) -> Any:
        """Unwrap a single Redshift Data API result cell to a Python scalar.

        Every member is read to a scalar, because a value that is not one does not survive the
        trip out: this server's models declare scalar fields, and the MCP layer serializes
        `bytes` by decoding it as UTF-8 - which silently turns a blob into a string that cannot
        be told from a real one, and raises UnicodeDecodeError past this server's error handling
        when it is not decodable.
        """
        if cell.get('isNull'):
            return None
        blob = cell.get('blobValue')
        if blob is not None:
            # Hex, to keep it a scalar. A member the API defines, though Redshift sends VARBYTE,
            # GEOMETRY and GEOGRAPHY as base64 in `stringValue`, which arrives unchanged.
            return blob.hex()
        for key in ('stringValue', 'longValue', 'doubleValue', 'booleanValue'):
            if key in cell:
                return cell[key]
        # A member this does not know, which botocore hands over as
        # `{'SDK_UNKNOWN_MEMBER': {'name': ...}}` and whose value it has already discarded. The
        # name of it is all there is to report, and it is reported as the string every other
        # unrecognized value is.
        return str(cell)

    @classmethod
    def from_redshift_response(
        cls: type[RedshiftDataModelT], results_response: dict
    ) -> list[RedshiftDataModelT]:
        """Build a list of model instances from a Data API result set."""
        names = [col.get('name') for col in results_response.get('ColumnMetadata', [])]
        return [
            cls.model_validate({name: cls.cell_value(cell) for name, cell in zip(names, record)})
            for record in results_response.get('Records', [])
        ]


class RedshiftCluster(BaseModel):
    """Information about a Redshift cluster or serverless workgroup."""

    identifier: str = Field(..., description='Unique identifier for the cluster/workgroup')
    type: str = Field(..., description='Type of cluster (provisioned or serverless)')
    status: str = Field(..., description='Current status of the cluster')
    database_name: str = Field(..., description='Default database name')
    endpoint: Optional[str] = Field(None, description='Connection endpoint')
    port: Optional[int] = Field(None, description='Connection port')
    vpc_id: Optional[str] = Field(None, description='VPC ID where the cluster resides')
    node_type: Optional[str] = Field(None, description='Node type (provisioned only)')
    number_of_nodes: Optional[int] = Field(None, description='Number of nodes (provisioned only)')
    creation_time: Optional[datetime] = Field(None, description='When the cluster was created')
    master_username: Optional[str] = Field(None, description='Master username for the cluster')
    publicly_accessible: Optional[bool] = Field(None, description='Whether publicly accessible')
    encrypted: Optional[bool] = Field(None, description='Whether the cluster is encrypted')
    tags: Optional[Dict[str, str]] = Field(
        default_factory=dict, description='Tags associated with the cluster'
    )

    @property
    def key(self) -> ClusterKey:
        """This cluster as everything keyed per cluster names it."""
        return ClusterKey(self.identifier, self.type)


class RedshiftCatalog(RedshiftDataModel):
    """Information about a catalog a Redshift target reaches."""

    catalog_name: str = Field(..., description='The name of the catalog')
    catalog_type: Optional[str] = Field(
        None,
        description=(
            "The type of the catalog as the service reports it, which can echo the catalog's "
            'Glue connection name rather than its connection type'
        ),
    )
    catalog_id: Optional[str] = Field(
        None, description='The catalog id, of the form <account id>:<catalog name>'
    )


class RedshiftDatabase(RedshiftDataModel):
    """Information about a database in a Redshift cluster."""

    database_name: str = Field(..., description='The name of the database')
    database_owner: Optional[int] = Field(None, description='The database owner user ID')
    database_type: Optional[str] = Field(
        None,
        description="The type of database: 'local' on the cluster itself, 'shared' from a "
        "datashare, or 'auto mounted catalog' mounted from an external catalog such as AWS Glue",
    )
    database_acl: Optional[str] = Field(
        None, description='Access control information (for internal use)'
    )
    parameters: Optional[str] = Field(None, description='The properties of the database')
    database_isolation_level: Optional[str] = Field(
        None,
        description='The isolation level of the database (Snapshot Isolation or Serializable)',
    )
    # Both defaults are keyword `default=`, not a positional None as the six fields above use:
    # pyright reads a default only from the keyword form, so the positional one would make these
    # two required at type-check time and break every existing RedshiftDatabase(...) call site.
    database_id: Optional[str] = Field(
        default=None,
        # Filled from the `id` column, or from `database_id`, so the constructor takes the field
        # name. A validation alias only: tool results are serialized by alias, so `alias='id'`
        # reached the caller as `id`.
        validation_alias=AliasChoices('database_id', 'id'),
        description='The database id (catalog-scoped listing only)',
    )
    catalog_name: Optional[str] = Field(
        default=None, description='The parent catalog name (catalog-scoped listing only)'
    )


class RedshiftSchema(RedshiftDataModel):
    """Information about a schema in a Redshift database."""

    database_name: str = Field(..., description='The name of the database where the schema exists')
    schema_name: str = Field(..., description='The name of the schema')
    schema_owner: Optional[int] = Field(None, description='The user ID of the schema owner')
    schema_type: Optional[str] = Field(
        None, description='The type of the schema (external, local, or shared)'
    )
    schema_acl: Optional[str] = Field(
        None, description='The permissions for the specified user or user group for the schema'
    )
    source_database: Optional[str] = Field(
        None, description='The name of the source database for external schema'
    )
    schema_option: Optional[str] = Field(
        None, description='The options of the schema (external schema attribute)'
    )


class RedshiftTable(RedshiftDataModel):
    """Information about a table in a Redshift database."""

    database_name: str = Field(..., description='The name of the database where the table exists')
    schema_name: str = Field(..., description='The schema name for the table')
    table_name: str = Field(..., description='The name of the table')
    table_acl: Optional[str] = Field(
        None, description='The permissions for the specified user or user group for the table'
    )
    table_type: Optional[str] = Field(
        None,
        description='The type of the table (TABLE, VIEW, or EXTERNAL TABLE)',
    )
    table_subtype: Optional[str] = Field(
        None,
        description='The table subtype (DATA CATALOG TABLE or REGULAR TABLE)',
    )
    remarks: Optional[str] = Field(None, description='Remarks about the table')


class RedshiftColumn(RedshiftDataModel):
    """Information about a column in a Redshift table."""

    database_name: str = Field(..., description='The name of the database')
    schema_name: str = Field(..., description='The name of the schema')
    table_name: str = Field(..., description='The name of the table')
    column_name: str = Field(..., description='The name of the column')
    ordinal_position: Optional[int] = Field(
        None, description='The position of the column in the table'
    )
    column_default: Optional[str] = Field(None, description='The default value of the column')
    is_nullable: Optional[str] = Field(
        None, description='Whether the column is nullable (yes or no)'
    )
    data_type: Optional[str] = Field(None, description='The data type of the column')
    character_maximum_length: Optional[int] = Field(
        None, description='The maximum number of characters in the column'
    )
    numeric_precision: Optional[int] = Field(None, description='The numeric precision')
    numeric_scale: Optional[int] = Field(None, description='The numeric scale')
    remarks: Optional[str] = Field(None, description='Remarks about the column')


class QueryResult(BaseModel):
    """Result of a SQL query execution."""

    columns: list[str] = Field(..., description='List of column names in the result set')
    rows: list[list] = Field(..., description='List of rows, where each row is a list of values')
    row_count: int = Field(..., description='Number of rows returned')
    query_id: str = Field(..., description='Unique identifier for the query execution')

# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License"). You may not use this file except in compliance
# with the License. A copy of the License is located at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# or in the 'license' file accompanying this file. This file is distributed on an 'AS IS' BASIS, WITHOUT WARRANTIES
# OR CONDITIONS OF ANY KIND, express or implied. See the License for the specific language governing permissions
# and limitations under the License.
"""Integration tests for the primary key metadata exposed by describe_table."""

import unittest
from awslabs.amazon_keyspaces_mcp_server.client import UnifiedCassandraClient
from awslabs.amazon_keyspaces_mcp_server.config import DatabaseConfig
from awslabs.amazon_keyspaces_mcp_server.server import KeyspacesMcpStdioServer
from awslabs.amazon_keyspaces_mcp_server.services import (
    DataService,
    QueryAnalysisService,
    SchemaService,
)
from unittest.mock import Mock, patch


def _row(**attributes):
    """Build a driver row mock with the given attributes."""
    row = Mock()
    for name, value in attributes.items():
        setattr(row, name, value)
    return row


class TestPrimaryKeyMetadata(unittest.TestCase):
    """End-to-end tests for primary key metadata in schema tools."""

    def setUp(self):
        """Wire a real client, services, and server to a mocked driver session."""
        self.table_row = _row(table_name='users', keyspace_name='mykeyspace')
        # Rows come back out of primary key order; system_schema.columns.position
        # defines the order within the partition key and clustering key.
        self.column_rows = [
            _row(column_name='user_id', type='uuid', kind='partition_key', position=1),
            _row(column_name='created_at', type='timestamp', kind='clustering', position=0),
            _row(column_name='tenant_id', type='text', kind='partition_key', position=0),
            _row(column_name='name', type='text', kind='regular', position=None),
        ]
        self.session = Mock()
        self.session.execute.side_effect = self._execute
        self.config = DatabaseConfig(
            use_keyspaces=False,
            cassandra_contact_points='127.0.0.1',
            cassandra_port=9042,
            cassandra_username='',
            cassandra_password='',
            cassandra_local_datacenter='datacenter1',
            keyspaces_endpoint='',
            keyspaces_region='',
        )
        with patch('awslabs.amazon_keyspaces_mcp_server.client.Cluster') as mock_cluster:
            mock_cluster.return_value.connect.return_value = self.session
            self.client = UnifiedCassandraClient(self.config)
        self.schema_service = SchemaService(self.client)
        self.query_analysis_service = QueryAnalysisService(self.client, self.schema_service)
        self.server = KeyspacesMcpStdioServer(
            DataService(self.client), self.query_analysis_service, self.schema_service
        )

    def _execute(self, query, params=None):
        if 'system_schema.tables' in query and 'table_name = %s' in query:
            result = Mock()
            result.one.return_value = self.table_row
            return result
        if 'system_schema.tables' in query:
            return [_row(table_name='users')]
        if 'system_schema.columns' in query:
            return self.column_rows
        if 'system_schema.indexes' in query:
            return []
        raise AssertionError(f'Unexpected query: {query}')

    def test_describe_table_exposes_ordered_primary_key_metadata(self):
        """describe_table should expose the primary key columns and their roles."""
        details = self.client.describe_table('mykeyspace', 'users')

        self.assertEqual(details['partition_key'], ['tenant_id', 'user_id'])
        self.assertEqual(details['clustering_columns'], ['created_at'])
        by_name = {column['name']: column for column in details['columns']}
        self.assertTrue(by_name['tenant_id']['is_partition_key'])
        self.assertTrue(by_name['user_id']['is_partition_key'])
        self.assertTrue(by_name['created_at']['is_clustering_column'])
        self.assertFalse(by_name['name']['is_partition_key'])
        self.assertFalse(by_name['name']['is_clustering_column'])

    def test_describe_table_tool_lists_primary_key_columns(self):
        """DescribeTable output should name the partition and clustering keys."""
        result = self.server._handle_describe_table('mykeyspace', 'users')

        self.assertIn('**Partition Key**:', result)
        self.assertIn('- `tenant_id`', result)
        self.assertIn('- `user_id`', result)
        self.assertIn('**Clustering Columns**:', result)
        self.assertIn('- `created_at`', result)
        self.assertNotIn('None defined', result)

    def test_analyze_query_detects_missing_partition_key(self):
        """A query that filters on no key columns should be flagged as a full scan."""
        result = self.server._handle_analyze_query_performance(
            'mykeyspace', "SELECT * FROM users WHERE name = 'test'"
        )

        self.assertIn('HIGH COST QUERY', result)
        self.assertIn('FULL TABLE SCAN', result)
        self.assertIn('Include all partition key columns in your WHERE clause: ', result)
        self.assertIn('tenant_id', result)
        self.assertIn('user_id', result)

    def test_analyze_query_recognizes_partition_and_clustering_keys(self):
        """Filters on every partition key and a clustering key should be called efficient."""
        analysis = self.query_analysis_service.analyze_query(
            'mykeyspace',
            "SELECT * FROM users WHERE tenant_id = 't' AND user_id = 1 "
            "AND created_at > '2026-01-01'",
        )

        self.assertTrue(analysis.uses_partition_key)
        self.assertTrue(analysis.uses_clustering_columns)
        self.assertFalse(analysis.is_full_table_scan)
        self.assertIn('EFFICIENT PARTITION KEY USAGE', analysis.performance_assessment)
        self.assertIn('EFFICIENT CLUSTERING COLUMN USAGE', analysis.performance_assessment)


if __name__ == '__main__':
    unittest.main()

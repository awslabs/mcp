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
"""Tests for primary key metadata extraction in describe_table and query analysis."""

import unittest
from awslabs.amazon_keyspaces_mcp_server.client import UnifiedCassandraClient
from awslabs.amazon_keyspaces_mcp_server.config import DatabaseConfig
from awslabs.amazon_keyspaces_mcp_server.models import TableInfo
from awslabs.amazon_keyspaces_mcp_server.server import KeyspacesMcpStdioServer
from awslabs.amazon_keyspaces_mcp_server.services import (
    DataService,
    QueryAnalysisService,
    SchemaService,
)
from cassandra.cluster import Session
from unittest.mock import Mock, patch


def _make_column_row(name: str, col_type: str, kind: str, position: int) -> Mock:
    """Build a mock system_schema.columns row."""
    row = Mock()
    row.column_name = name
    row.type = col_type
    row.kind = kind
    row.position = position
    return row


class TestPrimaryKeyMetadata(unittest.TestCase):
    """Integration tests covering client, schema/query services, and server formatting."""

    def setUp(self):
        """Set up a UnifiedCassandraClient backed by a mocked Cassandra session."""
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
        self.mock_session = Mock(spec=Session)
        self.mock_table_row = Mock()
        self.mock_table_row.table_name = 'events'
        self.mock_table_row.keyspace_name = 'app'

        # Return columns intentionally out of primary-key position order.
        self.column_rows = [
            _make_column_row('payload', 'text', 'regular', -1),
            _make_column_row('created_at', 'timestamp', 'clustering', 1),
            _make_column_row('tenant_id', 'uuid', 'partition_key', 1),
            _make_column_row('event_type', 'text', 'clustering', 0),
            _make_column_row('user_id', 'uuid', 'partition_key', 0),
            _make_column_row('static_note', 'text', 'static', -1),
        ]

        def mock_execute(query, params=None):
            if 'system_schema.tables' in query:
                result = Mock()
                result.one.return_value = self.mock_table_row
                return result
            if 'system_schema.columns' in query:
                return self.column_rows
            if 'system_schema.indexes' in query:
                return []
            return []

        self.mock_session.execute.side_effect = mock_execute

    def _build_client(self) -> UnifiedCassandraClient:
        """Create a UnifiedCassandraClient wired to self.mock_session."""
        with patch('awslabs.amazon_keyspaces_mcp_server.client.Cluster') as mock_cluster_cls:
            mock_cluster_cls.return_value.connect.return_value = self.mock_session
            return UnifiedCassandraClient(self.config)

    def test_describe_table_exposes_primary_key_metadata_in_position_order(self):
        """describe_table populates key flags and position-ordered key lists."""
        client = self._build_client()

        details = client.describe_table('app', 'events')

        self.assertEqual(details['partition_key'], ['user_id', 'tenant_id'])
        self.assertEqual(details['clustering_columns'], ['event_type', 'created_at'])

        by_name = {col['name']: col for col in details['columns']}
        self.assertTrue(by_name['user_id']['is_partition_key'])
        self.assertFalse(by_name['user_id']['is_clustering_column'])
        self.assertTrue(by_name['tenant_id']['is_partition_key'])
        self.assertFalse(by_name['tenant_id']['is_clustering_column'])
        self.assertFalse(by_name['event_type']['is_partition_key'])
        self.assertTrue(by_name['event_type']['is_clustering_column'])
        self.assertTrue(by_name['created_at']['is_clustering_column'])
        self.assertFalse(by_name['payload']['is_partition_key'])
        self.assertFalse(by_name['payload']['is_clustering_column'])
        self.assertFalse(by_name['static_note']['is_partition_key'])
        self.assertFalse(by_name['static_note']['is_clustering_column'])

    def test_handle_describe_table_renders_primary_keys_in_order(self):
        """KeyspacesMcpStdioServer._handle_describe_table prints real partition and clustering keys."""
        client = self._build_client()
        data_service = DataService(client)
        schema_service = SchemaService(client)
        analyzer = QueryAnalysisService(client, schema_service)
        server = KeyspacesMcpStdioServer(data_service, analyzer, schema_service)

        output = server._handle_describe_table('app', 'events')

        self.assertIn('**Partition Key**:\n- `user_id`\n- `tenant_id`\n', output)
        self.assertIn('**Clustering Columns**:\n- `event_type`\n- `created_at`\n', output)
        self.assertNotIn('None defined', output)

    def test_analyze_query_flags_full_table_scan_and_partial_partition_key(self):
        """QueryAnalysisService flags full scans when partition key is not fully constrained."""
        client = self._build_client()
        schema_service = SchemaService(client)
        # Bypass list_tables query with a direct stub returning the table info.
        schema_service.list_tables = Mock(  # type: ignore[method-assign]
            return_value=[TableInfo(name='events', keyspace='app')]
        )
        analyzer = QueryAnalysisService(client, schema_service)

        full_scan = analyzer.analyze_query(
            'app', 'SELECT * FROM events WHERE payload = %s ALLOW FILTERING'
        )
        self.assertFalse(full_scan.uses_partition_key)
        self.assertTrue(full_scan.is_full_table_scan)
        self.assertIn('HIGH COST QUERY', full_scan.performance_assessment)
        self.assertIn('user_id, tenant_id', ' '.join(full_scan.recommendations))

        partial_pk = analyzer.analyze_query(
            'app', 'SELECT * FROM events WHERE user_id = %s ALLOW FILTERING'
        )
        self.assertFalse(partial_pk.uses_partition_key)
        self.assertTrue(partial_pk.is_full_table_scan)

    def test_analyze_query_recognizes_full_partition_and_clustering_key_usage(self):
        """QueryAnalysisService reports efficient usage when all key columns are filtered."""
        client = self._build_client()
        schema_service = SchemaService(client)
        schema_service.list_tables = Mock(  # type: ignore[method-assign]
            return_value=[TableInfo(name='events', keyspace='app')]
        )
        analyzer = QueryAnalysisService(client, schema_service)

        result = analyzer.analyze_query(
            'app',
            'SELECT * FROM events WHERE user_id = %s AND tenant_id = %s AND event_type = %s',
        )
        self.assertTrue(result.uses_partition_key)
        self.assertTrue(result.uses_clustering_columns)
        self.assertFalse(result.is_full_table_scan)
        self.assertIn('EFFICIENT PARTITION KEY USAGE', result.performance_assessment)
        self.assertIn('EFFICIENT CLUSTERING COLUMN USAGE', result.performance_assessment)


if __name__ == '__main__':
    unittest.main()

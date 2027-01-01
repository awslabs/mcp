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

"""Regression tests for PERSIST/PERSIST_ONLY scopes and long SET lists."""

import pytest
from awslabs.mysql_mcp_server.mutable_sql_detector import check_sql_injection_risk


class TestPersistAndLongSetSecuritySensitiveVars:
    """Ensure PERSIST/PERSIST_ONLY scopes and >500-char SET lists are blocked."""

    @pytest.mark.parametrize(
        'query',
        [
            'SET PERSIST foreign_key_checks = 0',
            'SET PERSIST_ONLY unique_checks = 0',
            'SET @@persist.sql_log_bin = 0',
            'SET @@persist_only.foreign_key_checks = 0',
            "SET @padding = '" + ('a' * 600) + "', sql_log_bin = 0",
            "SET @a = '" + ('x' * 550) + "', GLOBAL foreign_key_checks = 0",
        ],
    )
    def test_persist_and_long_set_lists_are_blocked(self, query):
        """PERSIST/PERSIST_ONLY and >500-char multi-variable SET must be blocked."""
        issues = check_sql_injection_risk(query)
        assert len(issues) > 0
        assert any('Security-sensitive SET rejected' in i['message'] for i in issues)

    def test_benign_long_set_statement_is_allowed(self):
        """Benign multi-variable SET with long string literal stays allowed."""
        query = "SET @padding = '" + ('a' * 600) + "', @other = 'ok'"
        assert check_sql_injection_risk(query) == []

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
"""Read-only validator coverage for national alternative quoting and inline PL/SQL."""

import pytest
from awslabs.oracle_mcp_server.mutable_sql_detector import (
    _strip_sql_comments,
    check_sql_injection_risk,
    detect_mutating_keywords,
    detect_transaction_bypass_attempt,
)


_INLINE_FUNCTION = (
    'WITH FUNCTION f RETURN NUMBER IS v NVARCHAR2(9) := {literal}; '
    'PRAGMA AUTONOMOUS_TRANSACTION; BEGIN '
    "INSERT INTO audit_log VALUES ('row written in read-only mode'); "
    "COMMIT; RETURN 1; END; SELECT f FROM dual --'"
)


def _is_rejected_in_readonly(sql: str) -> bool:
    return bool(
        detect_mutating_keywords(sql)
        or check_sql_injection_risk(sql, readonly=True)
        or detect_transaction_bypass_attempt(sql)
    )


@pytest.mark.parametrize(
    'literal',
    [
        "nq'# ' #'",
        "NQ'# ' #'",
        "Nq'# ' #'",
        "nq'@ ' @'",
        "nq'% ' %'",
        "nq'~ ' ~'",
        "nq'[ ' ]'",
        "q'# ' #'",
        "q'@ ' @'",
    ],
)
def test_alternative_quoted_literal_does_not_hide_inline_function(literal):
    """An alternative-quoted literal of any prefix or delimiter does not hide the code after it."""
    assert _is_rejected_in_readonly(_INLINE_FUNCTION.format(literal=literal))


@pytest.mark.parametrize('literal', ["nq'# ' #'", "NQ'@ ' @'"])
def test_national_quote_keeps_stripper_in_step(literal):
    """The stripper treats nq'...' as one literal, so keywords after it stay visible."""
    stripped = _strip_sql_comments(_INLINE_FUNCTION.format(literal=literal))
    assert 'AUTONOMOUS_TRANSACTION' in stripped
    assert 'INSERT' in stripped
    assert 'COMMIT' in stripped


def test_national_quote_content_is_stripped():
    """The content of an nq'...' literal is blanked like any other literal."""
    assert _strip_sql_comments("SELECT nq'#DROP TABLE t#' FROM dual") == "SELECT '' FROM dual"


def test_identifier_ending_in_nq_is_not_a_national_quote():
    """An identifier ending in 'nq' followed by a quote is not read as alternative quoting."""
    assert _strip_sql_comments("SELECT xnq'a' FROM dual") == "SELECT xnq'' FROM dual"


@pytest.mark.parametrize(
    'sql',
    [
        'WITH FUNCTION f RETURN NUMBER IS BEGIN RETURN 1; END; SELECT f FROM dual',
        'with function f return number is begin return 1; end; select f from dual',
        'WITH PROCEDURE p IS BEGIN NULL; END; SELECT 1 FROM dual',
        'WITH\n  FUNCTION f RETURN NUMBER IS BEGIN RETURN 1; END;\nSELECT f FROM dual',
    ],
)
def test_inline_plsql_is_rejected_in_readonly(sql):
    """A WITH FUNCTION or WITH PROCEDURE declaration is rejected in read-only mode."""
    assert check_sql_injection_risk(sql, readonly=True)


@pytest.mark.parametrize(
    'sql',
    [
        'WITH t AS (SELECT 1 AS x FROM dual) SELECT x FROM t',
        "SELECT name FROM employees WHERE name = 'O''Brien'",
        'SELECT function_name FROM my_functions',
        "SELECT 'with function' FROM dual",
    ],
)
def test_ordinary_readonly_queries_still_pass(sql):
    """Plain SELECTs, common table expressions and look-alike text are not rejected."""
    assert not _is_rejected_in_readonly(sql)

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

"""Tests for the oracle MCP server tools."""

import pytest
from awslabs.oracle_mcp_server.connection.db_connection_map import (
    ConnectionMethod,
)
from awslabs.oracle_mcp_server.connection.oracledb_pool_connection import OracledbPoolConnection
from awslabs.oracle_mcp_server.mutable_sql_detector import (
    _strip_sql_comments,
    check_sql_injection_risk,
    detect_mutating_keywords,
    detect_transaction_bypass_attempt,
)
from awslabs.oracle_mcp_server.server import (
    ServerConfig,
    _catalog_form,
    _identifier_to_catalog_form,
    _parse_instance_identifier,
    db_connection_map,
    internal_create_connection,
    is_database_connected,
    server_config,
    validate_table_name,
)
from awslabs.oracle_mcp_server.server import (
    mcp as server_mcp,
)
from botocore.exceptions import ClientError
from mcp.server.mcpserver import Context
from mcp.shared.exceptions import MCPError
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock


# ─── security invariant: secret_arn not exposed to LLM ──────────────────────


def test_connect_to_database_tool_schema_does_not_expose_secret_arn():
    """The LLM-facing connect_to_database tool must never expose secret_arn."""
    tool = server_mcp._tool_manager.get_tool('connect_to_database')
    assert tool is not None
    schema = tool.parameters
    assert 'secret_arn' not in schema.get('properties', {}), (
        'secret_arn must not be exposed as a tool parameter — '
        'secrets are configured exclusively via CLI --secret_arn flags'
    )


class DummyCtx(Context):
    """Minimal context stub for testing server tools."""

    def __init__(self) -> None:
        """Initialize with no request context; nothing here needs one."""
        super().__init__()

    async def error(self, data: Any, *, logger_name: Optional[str] = None):
        """Record an error message (no-op for tests)."""
        pass


@pytest.fixture(autouse=True)
def _reset_server_config():
    """Reset server_config to defaults after each test."""
    defaults = ServerConfig()
    yield
    server_config.readonly_query = defaults.readonly_query
    server_config.configured_secret_arns = defaults.configured_secret_arns
    server_config.configured_default_secret_arn = defaults.configured_default_secret_arn
    server_config.ssl_encryption_mode = defaults.ssl_encryption_mode
    server_config.configured_port = defaults.configured_port
    server_config.max_rows = defaults.max_rows
    server_config.configured_connection_method = defaults.configured_connection_method
    server_config.configured_instance_identifier = defaults.configured_instance_identifier
    server_config.configured_db_endpoint = defaults.configured_db_endpoint
    server_config.configured_database = defaults.configured_database
    server_config.configured_service_name = defaults.configured_service_name
    server_config.configured_sid = defaults.configured_sid
    server_config.configured_tenant_database_name = defaults.configured_tenant_database_name
    server_config.configured_region = defaults.configured_region


# --- validate_table_name ---


def test_validate_simple_table():
    """Simple unqualified table name is accepted."""
    assert validate_table_name('USERS') is True


def test_validate_schema_qualified():
    """Schema-qualified table name is accepted."""
    assert validate_table_name('HR.EMPLOYEES') is True


def test_validate_double_quoted():
    """Double-quoted identifiers are accepted."""
    assert validate_table_name('"HR"."EMPLOYEES"') is True


def test_validate_three_part():
    """Three-part name (db.schema.table) is accepted."""
    assert validate_table_name('MYDB.HR.EMPLOYEES') is True


def test_validate_four_parts_rejected():
    """Four-part name is rejected."""
    assert validate_table_name('a.b.c.d') is False


def test_validate_empty_rejected():
    """Empty string is rejected."""
    assert validate_table_name('') is False


def test_validate_none_rejected():
    """None is rejected."""
    assert validate_table_name(None) is False


def test_validate_injection_rejected():
    """SQL injection attempt in table name is rejected."""
    assert validate_table_name("USERS'; DROP TABLE foo--") is False


def test_validate_leading_digit_rejected():
    """Table name starting with a digit is rejected."""
    assert validate_table_name('123TABLE') is False


# --- _catalog_form ---


def test_catalog_form_unquoted():
    """Unquoted identifiers are uppercased for catalog lookup."""
    assert _catalog_form('employees', False) == 'EMPLOYEES'


def test_catalog_form_quoted():
    """Quoted identifiers preserve their original case."""
    assert _catalog_form('myTable', True) == 'myTable'


def test_catalog_form_quoted_uppercase():
    """Quoted uppercase identifiers stay uppercase."""
    assert _catalog_form('EMPLOYEES', True) == 'EMPLOYEES'


# --- _identifier_to_catalog_form ---


def test_identifier_to_catalog_form_unquoted():
    """Raw unquoted identifier is uppercased."""
    assert _identifier_to_catalog_form('employees') == 'EMPLOYEES'


def test_identifier_to_catalog_form_quoted():
    """Raw quoted identifier preserves case."""
    assert _identifier_to_catalog_form('"myTable"') == 'myTable'


def test_identifier_to_catalog_form_unquoted_mixed_case():
    """Raw unquoted mixed-case identifier is uppercased."""
    assert _identifier_to_catalog_form('MyTable') == 'MYTABLE'


# --- is_database_connected ---


def test_is_database_connected_true(mocker):
    """Returns True when a connection exists."""
    mock_conn = MagicMock()
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    result = is_database_connected(
        db_endpoint='endpoint1', instance_identifier='inst1', database='ORCL'
    )
    assert result is True


def test_is_database_connected_false(mocker):
    """Returns False when no connection exists."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    result = is_database_connected(
        db_endpoint='ep_nope', instance_identifier='inst_nope', database='ORCL'
    )
    assert result is False


def test_is_database_connected_explicit_method(mocker):
    """Passes the explicit connection_method to the connection map."""
    mock_get = mocker.patch.object(db_connection_map, 'get', return_value=MagicMock())
    is_database_connected(
        db_endpoint='ep1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        database='ORCL',
    )
    call_args = mock_get.call_args
    assert call_args[1].get('method', call_args[0][0]) == ConnectionMethod.ORACLE_PASSWORD


def test_is_database_connected_honors_port(mocker):
    """The lookup uses the supplied port, not only configured_port."""
    mock_get = mocker.patch.object(db_connection_map, 'get', return_value=MagicMock())
    is_database_connected(
        db_endpoint='ep1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        database='ORCL',
        port=1522,
    )
    assert mock_get.call_args.kwargs['port'] == 1522


# --- mutating keyword blocking ---


@pytest.mark.asyncio
async def test_run_query_blocks_drop(mocker):
    """DROP is blocked in read-only mode."""
    from awslabs.oracle_mcp_server.server import run_query

    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    with pytest.raises(MCPError):
        await run_query(
            sql='DROP TABLE HR.EMPLOYEES',
            ctx=ctx,
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='endpoint1',
            database='ORCL',
        )


@pytest.mark.asyncio
async def test_run_query_blocks_audit(mocker):
    """AUDIT is blocked in read-only mode."""
    from awslabs.oracle_mcp_server.server import run_query

    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    with pytest.raises(MCPError):
        await run_query(
            sql='AUDIT SELECT TABLE BY ACCESS',
            ctx=ctx,
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='endpoint1',
            database='ORCL',
        )


@pytest.mark.asyncio
async def test_run_query_no_connection(mocker):
    """Returns error when no database connection is available."""
    from awslabs.oracle_mcp_server.server import run_query

    mocker.patch.object(db_connection_map, 'get', return_value=None)
    ctx = DummyCtx()
    result = await run_query(
        sql='SELECT 1 FROM DUAL',
        ctx=ctx,
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='noexist',
        db_endpoint='nowhere',
        database='ORCL',
    )
    assert isinstance(result, dict)
    assert 'error' in result


# --- get_table_schema ---


@pytest.mark.asyncio
async def test_get_table_schema_uppercases_table_name(mocker):
    """Unquoted table name is uppercased before querying ALL_TAB_COLUMNS."""
    from awslabs.oracle_mcp_server.server import get_table_schema

    run_query_mock = AsyncMock(return_value=[{'COLUMN_NAME': 'ID'}])
    mocker.patch('awslabs.oracle_mcp_server.server.run_query', run_query_mock)
    ctx = DummyCtx()
    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)

    await get_table_schema(
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        database='ORCL',
        table_name='employees',
        ctx=ctx,
    )

    call_args = run_query_mock.call_args
    params = call_args.kwargs.get('query_parameters', [])
    table_param = next(p for p in params if p['name'] == 'table_name')
    assert table_param['value']['stringValue'] == 'EMPLOYEES'


@pytest.mark.asyncio
async def test_get_table_schema_preserves_quoted_case(mocker):
    """Quoted table name preserves case for catalog lookup."""
    from awslabs.oracle_mcp_server.server import get_table_schema

    run_query_mock = AsyncMock(return_value=[{'COLUMN_NAME': 'ID'}])
    mocker.patch('awslabs.oracle_mcp_server.server.run_query', run_query_mock)
    ctx = DummyCtx()
    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)

    await get_table_schema(
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        database='ORCL',
        table_name='"myTable"',
        ctx=ctx,
    )

    call_args = run_query_mock.call_args
    params = call_args.kwargs.get('query_parameters', [])
    table_param = next(p for p in params if p['name'] == 'table_name')
    assert table_param['value']['stringValue'] == 'myTable'


@pytest.mark.asyncio
async def test_get_table_schema_extracts_schema_from_qualified_name(mocker):
    """Schema-qualified table name extracts both schema and table for catalog lookup."""
    from awslabs.oracle_mcp_server.server import get_table_schema

    run_query_mock = AsyncMock(return_value=[{'COLUMN_NAME': 'ID'}])
    mocker.patch('awslabs.oracle_mcp_server.server.run_query', run_query_mock)
    ctx = DummyCtx()
    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)

    await get_table_schema(
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        database='ORCL',
        table_name='"hr"."myTable"',
        ctx=ctx,
    )

    call_args = run_query_mock.call_args
    params = call_args.kwargs.get('query_parameters', [])
    table_param = next(p for p in params if p['name'] == 'table_name')
    schema_param = next(p for p in params if p['name'] == 'schema_name')
    assert table_param['value']['stringValue'] == 'myTable'
    assert schema_param['value']['stringValue'] == 'hr'


@pytest.mark.asyncio
async def test_get_table_schema_with_port(mocker):
    """Port parameter is forwarded to run_query."""
    from awslabs.oracle_mcp_server.server import get_table_schema

    run_query_mock = AsyncMock(return_value='ok')
    mocker.patch('awslabs.oracle_mcp_server.server.run_query', run_query_mock)
    ctx = DummyCtx()

    await get_table_schema(
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        database='ORCL',
        table_name='EMPLOYEES',
        ctx=ctx,
        port=2484,
    )

    call_args = run_query_mock.call_args
    assert call_args.kwargs.get('port') == 2484


# --- comment stripping ---


def test_strip_line_comments():
    """Line comments are removed from SQL text."""
    sql = 'SELECT * FROM t -- this is a CREATE comment'
    assert 'CREATE' not in _strip_sql_comments(sql).upper().split()


def test_strip_block_comments():
    """Block comments are removed from SQL text."""
    sql = 'SELECT /* DROP TABLE evil */ * FROM t'
    assert 'DROP' not in _strip_sql_comments(sql)


def test_strip_multiline_block_comment():
    """Multiline block comments are removed from SQL text."""
    sql = 'SELECT /*\nDROP TABLE evil\n*/ * FROM t'
    assert 'DROP' not in _strip_sql_comments(sql)


# --- string-literal-aware comment stripping ---


def test_dash_inside_string_literal_not_stripped():
    """Double-dash inside a single-quoted string is not treated as a comment."""
    sql = "SELECT 'safe--',dbms_scheduler.create_job('evil') FROM DUAL"
    stripped = _strip_sql_comments(sql)
    assert 'dbms_scheduler' in stripped


def test_block_comment_inside_string_literal_not_stripped():
    """Block comment markers inside a string literal are preserved."""
    sql = "SELECT '/* not a comment */', DROP TABLE t FROM DUAL"
    stripped = _strip_sql_comments(sql)
    assert 'DROP' in stripped


def test_escaped_quote_inside_string():
    """Escaped single quotes ('') inside a string don't end the literal early."""
    sql = "SELECT 'it''s--fine', dbms_output.put_line('x') FROM DUAL"
    stripped = _strip_sql_comments(sql)
    assert 'dbms_output' in stripped


def test_real_comment_after_string_still_stripped():
    """A real line comment after a string literal is still stripped."""
    sql = "SELECT 'hello' -- DROP TABLE evil\nFROM DUAL"
    stripped = _strip_sql_comments(sql)
    assert 'DROP' not in stripped


def test_real_block_comment_after_string_still_stripped():
    """A real block comment after a string literal is still stripped."""
    sql = "SELECT 'hello' /* DROP TABLE evil */ FROM DUAL"
    stripped = _strip_sql_comments(sql)
    assert 'DROP' not in stripped


def test_alt_quoting_preserves_content():
    """Oracle alternative quoting q'[...]' preserves content inside."""
    sql = "SELECT q'[it's -- tricky]', dbms_pipe.send('x') FROM DUAL"
    stripped = _strip_sql_comments(sql)
    assert 'dbms_pipe' in stripped


def test_injection_detected_through_string_with_dashes():
    """The bypass SELECT 'x--',dbms_scheduler... is caught by injection detector."""
    sql = "SELECT 'safe--',dbms_scheduler.create_job('evil') FROM DUAL"
    assert len(check_sql_injection_risk(sql)) > 0


def test_double_quoted_identifier_with_block_comment_chars():
    """Block comment markers inside double-quoted identifiers are not comments."""
    sql = """SELECT "/*",dbms_scheduler.create_job('evil'),"*/" FROM DUAL"""
    stripped = _strip_sql_comments(sql)
    assert 'dbms_scheduler' in stripped


def test_multiline_double_quoted_identifier_bypass():
    """Multi-line payload hidden between double-quoted identifier comment markers."""
    sql = 'SELECT "/*",\nutl_http.request(\'http://evil.com\'),\n"*/" FROM employees'
    stripped = _strip_sql_comments(sql)
    assert 'utl_http' in stripped


def test_injection_detected_through_double_quoted_identifier():
    """The bypass SELECT "/*",dbms_scheduler...,"*/" is caught by injection detector."""
    sql = """SELECT "/*",dbms_scheduler.create_job('evil'),"*/" FROM DUAL"""
    assert len(check_sql_injection_risk(sql)) > 0


def test_real_comment_after_double_quoted_identifier():
    """A real comment after a double-quoted identifier is still stripped."""
    sql = 'SELECT "col" -- DROP TABLE evil\nFROM t'
    stripped = _strip_sql_comments(sql)
    assert 'DROP' not in stripped


def test_double_quoted_identifier_with_escaped_quotes():
    """Double-quoted identifier containing escaped "" does not end prematurely."""
    sql = 'SELECT "col""name" -- DROP TABLE evil\nFROM t'
    stripped = _strip_sql_comments(sql)
    assert 'DROP' not in stripped
    assert '"col""name"' in stripped


def test_double_quoted_identifier_escaped_quotes_preserves_following_code():
    """Content after a double-quoted identifier with "" is preserved, not swallowed."""
    sql = 'SELECT "a""b", utl_http.request(\'http://x\') FROM DUAL'
    stripped = _strip_sql_comments(sql)
    assert 'utl_http' in stripped


def test_alt_quoting_strips_literal_content():
    """Oracle q'[...]' literal content is stripped for security analysis."""
    sql = "SELECT q'[hello]' FROM DUAL"
    stripped = _strip_sql_comments(sql)
    assert 'hello' not in stripped
    assert 'SELECT' in stripped
    assert 'FROM DUAL' in stripped


def test_string_literal_keywords_not_flagged():
    """Keywords inside string literals do not trigger false positives."""
    sql = "SELECT * FROM logs WHERE message = 'How to CREATE a table'"
    assert detect_mutating_keywords(sql) == []

    sql2 = "SELECT * FROM notes WHERE body = 'Please DROP this off at reception'"
    assert detect_mutating_keywords(sql2) == []


def test_standard_string_content_stripped():
    """Standard single-quoted string contents are stripped for security analysis."""
    sql = "SELECT * FROM t WHERE col = 'INSERT INTO evil'"
    stripped = _strip_sql_comments(sql)
    assert 'INSERT' not in stripped
    assert 'evil' not in stripped


def test_comment_precedence_line_then_block():
    """Line comment on same line as /* prevents block comment from opening."""
    sql = '--/*\nDROP TABLE FOOBAR;\n--*/'
    stripped = _strip_sql_comments(sql)
    assert 'DROP' in stripped
    assert 'DROP' in detect_mutating_keywords(sql)


# --- mutating keyword detection with comments ---


def test_keyword_inside_line_comment_not_detected():
    """Mutating keywords inside line comments are ignored."""
    sql = 'SELECT 1 FROM DUAL -- DROP TABLE users'
    assert detect_mutating_keywords(sql) == []


def test_keyword_inside_block_comment_not_detected():
    """Mutating keywords inside block comments are ignored."""
    sql = 'SELECT /* INSERT INTO evil */ * FROM t'
    assert detect_mutating_keywords(sql) == []


def test_keyword_outside_comment_detected():
    """Mutating keywords outside comments are detected."""
    sql = 'INSERT INTO t VALUES (1)'
    assert 'INSERT' in detect_mutating_keywords(sql)


# --- new mutating keywords ---


def test_detect_flashback():
    """FLASHBACK is detected as a mutating keyword."""
    assert 'FLASHBACK' in detect_mutating_keywords(
        'FLASHBACK TABLE hr.employees TO TIMESTAMP sysdate - 1'
    )


def test_detect_analyze():
    """ANALYZE is detected as a mutating keyword."""
    assert 'ANALYZE' in detect_mutating_keywords('ANALYZE TABLE hr.employees COMPUTE STATISTICS')


def test_detect_lock_table():
    """LOCK TABLE is detected as a mutating keyword."""
    assert 'LOCK TABLE' in detect_mutating_keywords('LOCK TABLE hr.employees IN EXCLUSIVE MODE')


def test_detect_call():
    """CALL is detected as a mutating keyword."""
    assert 'CALL' in detect_mutating_keywords('CALL my_procedure()')


def test_detect_comment_on():
    """COMMENT ON is detected as a mutating keyword."""
    assert 'COMMENT ON' in detect_mutating_keywords(
        "COMMENT ON TABLE hr.employees IS 'Employee data'"
    )


def test_detect_begin():
    """BEGIN is detected as a mutating keyword."""
    assert 'BEGIN' in detect_mutating_keywords('BEGIN my_pkg.wipe_data; END;')


def test_detect_declare():
    """DECLARE is detected as a mutating keyword."""
    assert 'DECLARE' in detect_mutating_keywords('DECLARE v_x NUMBER; BEGIN NULL; END;')


def test_detect_set_role():
    """SET ROLE is detected as a mutating keyword."""
    assert 'SET ROLE' in detect_mutating_keywords('SET ROLE DBA')


def test_detect_administer():
    """ADMINISTER is detected as a mutating keyword."""
    assert 'ADMINISTER' in detect_mutating_keywords('ADMINISTER KEY MANAGEMENT')


def test_detect_associate_statistics():
    """ASSOCIATE STATISTICS is detected as a mutating keyword."""
    assert 'ASSOCIATE STATISTICS' in detect_mutating_keywords(
        'ASSOCIATE STATISTICS WITH COLUMNS hr.employees.salary'
    )


def test_detect_disassociate_statistics():
    """DISASSOCIATE STATISTICS is detected as a mutating keyword."""
    assert 'DISASSOCIATE STATISTICS' in detect_mutating_keywords(
        'DISASSOCIATE STATISTICS FROM COLUMNS hr.employees.salary'
    )


def test_detect_explain_plan():
    """EXPLAIN PLAN is detected as a mutating keyword (writes to PLAN_TABLE)."""
    assert 'EXPLAIN PLAN' in detect_mutating_keywords(
        'EXPLAIN PLAN FOR SELECT * FROM hr.employees'
    )


def test_detect_explain_plan_with_into():
    """EXPLAIN PLAN with INTO clause is detected."""
    assert 'EXPLAIN PLAN' in detect_mutating_keywords(
        "EXPLAIN PLAN SET STATEMENT_ID = 'test' INTO my_plan_table FOR SELECT 1 FROM DUAL"
    )


def test_select_not_flagged():
    """Plain SELECT is not flagged as mutating."""
    assert detect_mutating_keywords('SELECT * FROM employees') == []


def test_select_from_dual_not_flagged():
    """SELECT FROM DUAL is not flagged as mutating."""
    assert detect_mutating_keywords('SELECT 1 FROM DUAL') == []


# --- suspicious patterns: Oracle-specific injection vectors ---


def test_injection_execute_immediate():
    """EXECUTE IMMEDIATE is flagged as injection risk."""
    issues = check_sql_injection_risk("BEGIN EXECUTE IMMEDIATE 'DROP TABLE users'; END;")
    assert len(issues) == 1
    assert issues[0]['severity'] == 'high'


def test_injection_alter_system():
    """ALTER SYSTEM is flagged as injection risk."""
    issues = check_sql_injection_risk('ALTER SYSTEM SET audit_trail=NONE')
    assert len(issues) == 1


def test_injection_alter_session():
    """ALTER SESSION is flagged as injection risk."""
    issues = check_sql_injection_risk('ALTER SESSION SET CURRENT_SCHEMA = SYS')
    assert len(issues) == 1


def test_injection_create_directory():
    """CREATE DIRECTORY is flagged as injection risk."""
    issues = check_sql_injection_risk("CREATE DIRECTORY evil_dir AS '/tmp'")
    assert len(issues) == 1


def test_injection_create_database_link():
    """CREATE DATABASE LINK is flagged as injection risk."""
    issues = check_sql_injection_risk(
        'CREATE DATABASE LINK remote_db CONNECT TO user IDENTIFIED BY pass'
    )
    assert len(issues) == 1


def test_injection_create_or_replace():
    """CREATE OR REPLACE is flagged as injection risk."""
    issues = check_sql_injection_risk(
        'CREATE OR REPLACE FUNCTION backdoor RETURN NUMBER IS BEGIN RETURN 1; END;'
    )
    assert len(issues) == 1


def test_injection_autonomous_transaction():
    """AUTONOMOUS_TRANSACTION pragma is flagged as injection risk."""
    issues = check_sql_injection_risk('PRAGMA AUTONOMOUS_TRANSACTION')
    assert len(issues) == 1


def test_injection_owa_util():
    """OWA_UTIL access is flagged as injection risk."""
    issues = check_sql_injection_risk("SELECT owa_util.get_cgi_env('REMOTE_ADDR') FROM DUAL")
    assert len(issues) == 1


def test_injection_htp():
    """HTP package usage is flagged as injection risk."""
    issues = check_sql_injection_risk("BEGIN htp.print('hello'); END;")
    assert len(issues) == 1


def test_injection_htf():
    """HTF package usage is flagged as injection risk."""
    issues = check_sql_injection_risk("SELECT htf.anchor('http://evil.com','click') FROM DUAL")
    assert len(issues) == 1


def test_injection_dbms_package():
    """DBMS_* package usage is flagged as injection risk."""
    issues = check_sql_injection_risk("BEGIN dbms_scheduler.create_job('evil'); END;")
    assert len(issues) == 1


def test_injection_utl_package():
    """UTL_* package usage is flagged as injection risk."""
    issues = check_sql_injection_risk("SELECT utl_http.request('http://evil.com') FROM DUAL")
    assert len(issues) == 1


def test_injection_create_java():
    """CREATE JAVA is flagged as injection risk."""
    issues = check_sql_injection_risk('CREATE JAVA SOURCE NAMED evil AS public class Evil {}')
    assert len(issues) == 1


def test_injection_xmltype():
    """XMLTYPE constructor is flagged as injection risk (XXE vector)."""
    issues = check_sql_injection_risk(
        'SELECT xmltype(\'<!DOCTYPE foo SYSTEM "http://evil.com">\') FROM DUAL'
    )
    assert len(issues) == 1


def test_injection_alternative_quoting():
    """Oracle alternative quoting syntax is flagged as injection risk."""
    issues = check_sql_injection_risk("SELECT q'[malicious'--payload]' FROM DUAL")
    assert len(issues) == 1


def test_injection_sys_internal_table():
    """Access to SYS internal tables is flagged as injection risk."""
    issues = check_sql_injection_risk('SELECT password FROM sys.user$')
    assert len(issues) == 1


def test_injection_v_dollar_view():
    """V$ dynamic performance view access is flagged as injection risk in readonly mode."""
    issues = check_sql_injection_risk('SELECT sql_text FROM v$sql', readonly=True)
    assert len(issues) == 1


def test_injection_v_dollar_view_allowed_in_write_mode():
    """V$ dynamic performance view access is allowed in write mode."""
    issues = check_sql_injection_risk('SELECT sql_text FROM v$sql', readonly=False)
    assert len(issues) == 0


def test_injection_gv_dollar_view():
    """GV$ global dynamic performance view access is flagged as injection risk in readonly mode."""
    issues = check_sql_injection_risk('SELECT * FROM gv$session', readonly=True)
    assert len(issues) == 1


def test_injection_dba_view():
    """DBA_ dictionary view access is flagged as injection risk in readonly mode."""
    issues = check_sql_injection_risk('SELECT username, password FROM dba_users', readonly=True)
    assert len(issues) == 1


def test_injection_httpuritype():
    """HTTPURITYPE usage is flagged as injection risk (SSRF vector)."""
    issues = check_sql_injection_risk("SELECT HTTPURITYPE('http://evil.com').getclob() FROM DUAL")
    assert len(issues) == 1


def test_injection_uritype():
    """URITYPE usage is flagged as injection risk."""
    issues = check_sql_injection_risk("SELECT URITYPE('/etc/passwd').getclob() FROM DUAL")
    assert len(issues) == 1


def test_injection_ctxsys():
    """CTXSYS schema access is flagged as injection risk."""
    issues = check_sql_injection_risk("SELECT CTXSYS.DRITHSX.SN(1, 'evil') FROM DUAL")
    assert len(issues) == 1


def test_injection_connect_by_tautology():
    """CONNECT BY tautology is flagged as injection risk (DoS vector)."""
    issues = check_sql_injection_risk('SELECT LEVEL FROM DUAL CONNECT BY 1=1')
    assert len(issues) == 1


def test_injection_connect_by_level():
    """CONNECT BY LEVEL is flagged as injection risk (DoS via row generation)."""
    issues = check_sql_injection_risk('SELECT LEVEL FROM dual CONNECT BY LEVEL <= 1000000')
    assert len(issues) == 1


def test_injection_connect_by_rownum():
    """CONNECT BY ROWNUM is flagged as injection risk (DoS via row generation)."""
    issues = check_sql_injection_risk('SELECT 1 FROM dual CONNECT BY ROWNUM <= 1000000')
    assert len(issues) == 1


# --- injection detection only checks stripped SQL ---


def test_injection_comment_hidden_not_detected():
    """Injection pattern inside a comment is not flagged after stripping."""
    issues = check_sql_injection_risk('SELECT 1 FROM DUAL -- ALTER SYSTEM SET x=1')
    assert issues == []


# --- comment-evasion detection ---


def test_injection_stacked_queries_comment_evasion():
    """Stacked query hidden behind a line comment is still detected."""
    issues = check_sql_injection_risk('SELECT 1;\n--\nCOMMIT')
    assert len(issues) == 1


# --- removed patterns: MySQL-only and redundant patterns should not cause false matches ---


def test_into_outfile_not_flagged():
    """INTO OUTFILE is MySQL syntax, not Oracle — should not be in suspicious patterns."""
    issues = check_sql_injection_risk("SELECT * INTO OUTFILE '/tmp/data.csv' FROM users")
    assert issues == []


# --- write-mode fix: DROP/TRUNCATE/GRANT/REVOKE no longer blocked by injection check ---


def test_drop_not_flagged_as_injection():
    """DROP should be caught by mutating keywords, not injection patterns."""
    issues = check_sql_injection_risk('DROP TABLE temp_data')
    assert issues == []


def test_truncate_not_flagged_as_injection():
    """TRUNCATE should be caught by mutating keywords, not injection patterns."""
    issues = check_sql_injection_risk('TRUNCATE TABLE temp_data')
    assert issues == []


def test_grant_not_flagged_as_injection():
    """GRANT should be caught by mutating keywords, not injection patterns."""
    issues = check_sql_injection_risk('GRANT SELECT ON hr.employees TO readonly_user')
    assert issues == []


def test_revoke_not_flagged_as_injection():
    """REVOKE should be caught by mutating keywords, not injection patterns."""
    issues = check_sql_injection_risk('REVOKE SELECT ON hr.employees FROM old_user')
    assert issues == []


# --- transaction bypass detection ---


def test_transaction_bypass_commit():
    """COMMIT is detected as transaction control."""
    matches = detect_transaction_bypass_attempt('COMMIT')
    assert 'COMMIT' in matches


def test_transaction_bypass_rollback():
    """ROLLBACK is detected as transaction control."""
    matches = detect_transaction_bypass_attempt('ROLLBACK')
    assert 'ROLLBACK' in matches


def test_transaction_bypass_savepoint():
    """SAVEPOINT is detected as transaction control."""
    matches = detect_transaction_bypass_attempt('SAVEPOINT sp1')
    assert 'SAVEPOINT' in matches


def test_transaction_bypass_set_transaction():
    """SET TRANSACTION is detected as transaction control."""
    matches = detect_transaction_bypass_attempt('SET TRANSACTION READ WRITE')
    assert 'SET TRANSACTION' in matches


def test_transaction_bypass_in_comment_not_detected():
    """Transaction control keywords inside comments are ignored."""
    matches = detect_transaction_bypass_attempt('SELECT 1 FROM DUAL -- COMMIT')
    assert matches == []


def test_no_transaction_bypass_in_select():
    """Plain SELECT has no transaction control keywords."""
    matches = detect_transaction_bypass_attempt('SELECT * FROM employees')
    assert matches == []


# --- transaction bypass blocks in read-only mode via run_query ---


@pytest.mark.asyncio
async def test_run_query_blocks_commit_in_readonly(mocker):
    """COMMIT is blocked via run_query in read-only mode."""
    from awslabs.oracle_mcp_server.server import run_query

    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    with pytest.raises(MCPError):
        await run_query(
            sql='COMMIT',
            ctx=ctx,
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='endpoint1',
            database='ORCL',
        )


@pytest.mark.asyncio
async def test_run_query_blocks_plsql_begin_in_readonly(mocker):
    """PL/SQL BEGIN block is blocked via run_query in read-only mode."""
    from awslabs.oracle_mcp_server.server import run_query

    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    with pytest.raises(MCPError):
        await run_query(
            sql='BEGIN my_pkg.delete_all; END;',
            ctx=ctx,
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='endpoint1',
            database='ORCL',
        )


@pytest.mark.asyncio
async def test_run_query_blocks_plsql_declare_in_readonly(mocker):
    """PL/SQL DECLARE block is blocked via run_query in read-only mode."""
    from awslabs.oracle_mcp_server.server import run_query

    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    with pytest.raises(MCPError):
        await run_query(
            sql='DECLARE v_x NUMBER; BEGIN NULL; END;',
            ctx=ctx,
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='endpoint1',
            database='ORCL',
        )


@pytest.mark.asyncio
async def test_run_query_blocks_set_role_in_readonly(mocker):
    """SET ROLE is blocked via run_query in read-only mode."""
    from awslabs.oracle_mcp_server.server import run_query

    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    with pytest.raises(MCPError):
        await run_query(
            sql='SET ROLE DBA',
            ctx=ctx,
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='endpoint1',
            database='ORCL',
        )


@pytest.mark.asyncio
async def test_run_query_blocks_explain_plan_in_readonly(mocker):
    """EXPLAIN PLAN is blocked via run_query in read-only mode."""
    from awslabs.oracle_mcp_server.server import run_query

    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    with pytest.raises(MCPError):
        await run_query(
            sql='EXPLAIN PLAN FOR SELECT * FROM HR.EMPLOYEES',
            ctx=ctx,
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='endpoint1',
            database='ORCL',
        )


@pytest.mark.asyncio
async def test_run_query_blocks_set_transaction_in_readonly(mocker):
    """SET TRANSACTION is blocked via run_query in read-only mode."""
    from awslabs.oracle_mcp_server.server import run_query

    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    with pytest.raises(MCPError):
        await run_query(
            sql='SET TRANSACTION READ WRITE',
            ctx=ctx,
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='endpoint1',
            database='ORCL',
        )


# --- read-only mode message in successful queries ---


@pytest.mark.asyncio
async def test_run_query_readonly_appends_message(mocker):
    """Successful SELECT in read-only mode appends a note about uncommitted changes."""
    from awslabs.oracle_mcp_server.server import run_query

    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mock_conn.execute_query = AsyncMock(return_value=[{'ID': 1, 'NAME': 'Alice'}])
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    result = await run_query(
        sql='SELECT * FROM HR.EMPLOYEES',
        ctx=ctx,
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='endpoint1',
        database='ORCL',
    )
    assert 'MCP server is in read-only mode' in result
    assert 'automatically rolled back' in result


# --- max_rows truncation ---


@pytest.mark.asyncio
async def test_run_query_truncates_large_results(mocker):
    """Results exceeding max_rows are truncated with a note."""
    from awslabs.oracle_mcp_server.server import run_query

    server_config.max_rows = 5

    mock_conn = MagicMock()
    mock_conn.readonly_query = False
    # execute_query returns max_rows + 1 rows (6 > 5)
    mock_conn.execute_query = AsyncMock(return_value=[{'ID': i} for i in range(6)])
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    result = await run_query(
        sql='SELECT * FROM big_table',
        ctx=ctx,
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='endpoint1',
        database='ORCL',
    )
    assert 'truncated to 5 rows' in result


@pytest.mark.asyncio
async def test_run_query_no_truncation_within_limit(mocker):
    """Results within max_rows are not truncated."""
    from awslabs.oracle_mcp_server.server import run_query

    server_config.max_rows = 10

    mock_conn = MagicMock()
    mock_conn.readonly_query = False
    mock_conn.execute_query = AsyncMock(return_value=[{'ID': i} for i in range(5)])
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    result = await run_query(
        sql='SELECT * FROM small_table',
        ctx=ctx,
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='endpoint1',
        database='ORCL',
    )
    assert 'truncated' not in result


# --- connect_to_database ---


def _pin_configured_target(service_name: Optional[str] = 'ORCL', sid: Optional[str] = None):
    """Pin server_config to a valid operator-configured target (test helper)."""
    server_config.configured_connection_method = ConnectionMethod.ORACLE_PASSWORD
    server_config.configured_instance_identifier = 'inst1'
    server_config.configured_db_endpoint = 'ep1'
    server_config.configured_port = 1521
    server_config.configured_database = 'ORCL'
    server_config.configured_service_name = service_name
    server_config.configured_sid = sid
    server_config.configured_tenant_database_name = None
    server_config.configured_region = 'us-east-1'


@pytest.mark.asyncio
async def test_connect_to_database_success(mocker):
    """Successful connection returns the LLM response dict; the tool takes no arguments."""
    from awslabs.oracle_mcp_server.server import connect_to_database

    _pin_configured_target()
    mock_pool_conn = MagicMock(spec=OracledbPoolConnection)
    mock_pool_conn.initialize_pool = AsyncMock()

    llm_response = {
        'connection_method': ConnectionMethod.ORACLE_PASSWORD,
        'instance_identifier': 'inst1',
        'db_endpoint': 'ep1',
        'database': 'ORCL',
        'port': 1521,
        'service_name': 'ORCL',
        'sid': None,
    }

    mocker.patch(
        'awslabs.oracle_mcp_server.server.internal_create_connection',
        return_value=(mock_pool_conn, llm_response, None),
    )

    result = await connect_to_database()

    assert result == llm_response
    mock_pool_conn.initialize_pool.assert_awaited_once()


@pytest.mark.asyncio
async def test_connect_to_database_uses_configured_target(mocker):
    """The tool connects only to the operator-configured target (no caller input)."""
    from awslabs.oracle_mcp_server.server import connect_to_database

    _pin_configured_target()  # instance_identifier='inst1', region='us-east-1', service='ORCL'
    mock_pool_conn = MagicMock(spec=OracledbPoolConnection)
    mock_pool_conn.initialize_pool = AsyncMock()
    spy = mocker.patch(
        'awslabs.oracle_mcp_server.server.internal_create_connection',
        return_value=(mock_pool_conn, {'db_endpoint': 'ep1', 'port': 1521}, None),
    )

    await connect_to_database()

    kwargs = spy.call_args.kwargs
    assert kwargs['region'] == 'us-east-1'
    assert kwargs['instance_identifier'] == 'inst1'
    assert kwargs['db_endpoint'] == 'ep1'
    assert kwargs['port'] == 1521
    assert kwargs['service_name'] == 'ORCL'


def test_connect_to_database_tool_takes_no_target_parameters():
    """The tool exposes no target parameters — the model cannot choose or redirect it."""
    tool = server_mcp._tool_manager.get_tool('connect_to_database')
    assert tool is not None
    props = tool.parameters.get('properties', {})
    for forbidden in (
        'instance_identifier',
        'db_endpoint',
        'port',
        'database',
        'service_name',
        'sid',
        'tenant_database_name',
        'region',
        'connection_method',
        'secret_arn',
        'ssl_encryption',
    ):
        assert forbidden not in props, f'{forbidden} must not be a connect_to_database parameter'


@pytest.mark.asyncio
async def test_connect_to_database_refuses_without_configured_target(mocker):
    """With no operator-configured target, the tool refuses to connect.

    Security: a server started with only credentials (e.g. a bare --secret_arn default)
    and no target must not let the model obtain a connection or the operator's credentials.
    """
    from awslabs.oracle_mcp_server.server import connect_to_database

    # No configured target (all None via the reset fixture defaults).
    spy = mocker.patch('awslabs.oracle_mcp_server.server.internal_create_connection')

    result = await connect_to_database()

    assert isinstance(result, dict)
    assert result['status'] == 'Failed'
    assert 'no operator-configured connection target' in result['error']
    # The connection path must never run for an unconfigured server.
    spy.assert_not_called()


def test_connect_to_database_tool_schema_does_not_expose_ssl_encryption():
    """The LLM-facing connect_to_database tool must not expose ssl_encryption.

    TLS mode is operator-only (--ssl_encryption), so an adversarial model cannot
    downgrade to noverify/off and exfiltrate credentials in cleartext.
    """
    tool = server_mcp._tool_manager.get_tool('connect_to_database')
    assert tool is not None
    assert 'ssl_encryption' not in tool.parameters.get('properties', {}), (
        'ssl_encryption must not be exposed as a tool parameter — TLS is operator-configured'
    )


def test_internal_create_connection_ssl_uses_configured_mode(mocker):
    """The connection uses the operator-configured TLS mode (not any caller input)."""
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    server_config.ssl_encryption_mode = 'off'
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')
    mock_rds = MagicMock()
    mock_rds.describe_db_instances.return_value = {
        'DBInstances': [{'MasterUsername': 'admin', 'MultiTenant': False}]
    }
    mocker.patch('boto3.client', return_value=mock_rds)

    conn, _, _ = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='ORCL',
    )
    assert conn.ssl_encryption == 'off'


def test_internal_create_connection_ssl_noverify_mode(mocker):
    """The configured 'noverify' TLS mode is applied to the connection (not caller input)."""
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    server_config.ssl_encryption_mode = 'noverify'
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')
    mock_rds = MagicMock()
    mock_rds.describe_db_instances.return_value = {
        'DBInstances': [{'MasterUsername': 'admin', 'MultiTenant': False}]
    }
    mocker.patch('boto3.client', return_value=mock_rds)

    conn, _, _ = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='ORCL',
    )
    assert conn.ssl_encryption == 'noverify'


@pytest.mark.asyncio
async def test_connect_to_database_pool_init_failure(mocker):
    """Pool initialization failure removes connection from map and returns error."""
    from awslabs.oracle_mcp_server.server import connect_to_database

    _pin_configured_target()
    mock_pool_conn = MagicMock(spec=OracledbPoolConnection)
    mock_pool_conn.initialize_pool = AsyncMock(side_effect=Exception('pool init failed'))

    mocker.patch(
        'awslabs.oracle_mcp_server.server.internal_create_connection',
        return_value=(mock_pool_conn, {}, None),
    )
    remove_mock = mocker.patch.object(db_connection_map, 'remove')

    result = await connect_to_database()

    assert isinstance(result, dict)
    assert result['status'] == 'Failed'
    assert 'pool init failed' in result['error']
    remove_mock.assert_called_once()


@pytest.mark.asyncio
async def test_connect_to_database_closes_replaced_connection(mocker):
    """Replaced connection is closed when secret_arn changes."""
    from awslabs.oracle_mcp_server.server import connect_to_database

    _pin_configured_target()
    replaced_conn = AsyncMock()
    mock_pool_conn = MagicMock(spec=OracledbPoolConnection)
    mock_pool_conn.initialize_pool = AsyncMock()

    mocker.patch(
        'awslabs.oracle_mcp_server.server.internal_create_connection',
        return_value=(mock_pool_conn, {}, replaced_conn),
    )

    await connect_to_database()

    replaced_conn.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_connect_to_database_replaced_close_failure_is_non_fatal(mocker):
    """If closing the replaced connection raises, the tool still succeeds."""
    from awslabs.oracle_mcp_server.server import connect_to_database

    _pin_configured_target()
    replaced_conn = AsyncMock()
    replaced_conn.close = AsyncMock(side_effect=RuntimeError('close failed'))
    mock_pool_conn = MagicMock(spec=OracledbPoolConnection)
    mock_pool_conn.initialize_pool = AsyncMock()

    mocker.patch(
        'awslabs.oracle_mcp_server.server.internal_create_connection',
        return_value=(mock_pool_conn, {'status': 'ok'}, replaced_conn),
    )

    result = await connect_to_database()

    # Close failure is swallowed; the connect still returns the success payload.
    assert result == {'status': 'ok'}
    replaced_conn.close.assert_awaited_once()


# --- internal_create_connection ---


def test_internal_create_connection_returns_existing(mocker):
    """Returns existing connection without creating a new one."""
    mock_conn = MagicMock()
    mock_conn.secret_arn = 'arn:test'  # pragma: allowlist secret
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    server_config.configured_default_secret_arn = 'arn:test'  # pragma: allowlist secret

    conn, response, replaced = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='ORCL',
    )

    assert conn is mock_conn
    assert replaced is None


def test_internal_create_connection_replaces_on_secret_change(mocker):
    """Replaces existing connection when configured secret_arn changes."""
    old_conn = MagicMock()
    old_conn.secret_arn = 'arn:old'  # pragma: allowlist secret
    mocker.patch.object(db_connection_map, 'get', return_value=old_conn)
    mock_remove = mocker.patch.object(db_connection_map, 'remove')
    mocker.patch.object(db_connection_map, 'set')
    server_config.configured_default_secret_arn = 'arn:new'  # pragma: allowlist secret
    mock_rds = MagicMock()
    mock_rds.describe_db_instances.return_value = {
        'DBInstances': [{'MasterUsername': 'admin', 'MultiTenant': False}]
    }
    mocker.patch('boto3.client', return_value=mock_rds)

    conn, response, replaced = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='ORCL',
    )

    assert replaced is old_conn
    assert isinstance(conn, OracledbPoolConnection)
    mock_remove.assert_called_once()


def test_internal_create_connection_uses_default_secret_arn(mocker):
    """Falls back to configured_default_secret_arn when no per-target ARN is configured."""
    server_config.configured_default_secret_arn = 'arn:default'  # pragma: allowlist secret
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')
    mock_rds = MagicMock()
    mock_rds.describe_db_instances.return_value = {
        'DBInstances': [{'MasterUsername': 'admin', 'MultiTenant': False}]
    }
    mocker.patch('boto3.client', return_value=mock_rds)

    conn, response, replaced = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='ORCL',
    )

    assert isinstance(conn, OracledbPoolConnection)
    assert conn.secret_arn == 'arn:default'  # pragma: allowlist secret


def test_internal_create_connection_missing_region():
    """Raises ValueError when region is empty."""
    with pytest.raises(ValueError, match='region'):
        internal_create_connection(
            region='',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='ep1',
            port=1521,
            database='ORCL',
            service_name='ORCL',
        )


def test_internal_create_connection_cache_hit_includes_service_name_and_sid(mocker):
    """Cache-hit response includes service_name and sid from the existing connection."""
    mock_conn = MagicMock()
    mock_conn.secret_arn = 'arn:test'  # pragma: allowlist secret
    mock_conn.service_name = 'ORCL'
    mock_conn.sid = None
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    server_config.configured_default_secret_arn = 'arn:test'  # pragma: allowlist secret

    conn, response, replaced = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='ORCL',
    )

    assert response['service_name'] == 'ORCL'
    assert response['sid'] is None


def test_internal_create_connection_empty_secret_arn_raises(mocker):
    """Raises ValueError when no secret_arn can be resolved, before any RDS call."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)

    mock_rds = MagicMock()
    mock_rds.describe_db_instances.return_value = {'DBInstances': [{'MasterUsername': 'admin'}]}
    mocker.patch('boto3.client', return_value=mock_rds)

    with pytest.raises(ValueError, match='No secret resolved for RDS instance'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='ep1',
            port=1521,
            database='ORCL',
            service_name='ORCL',
        )


def test_internal_create_connection_tenant_database(mocker):
    """With a configured secret, the tenant path validates existence and connects with it."""
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')

    mock_rds = MagicMock()
    mock_rds.describe_tenant_databases.return_value = {
        'TenantDatabases': [
            {
                'MasterUsername': 'tenant_admin',
                'MasterUserSecret': {
                    'SecretArn': 'arn:aws:secretsmanager:us-east-1:123:secret:tenant-secret'  # pragma: allowlist secret
                },
            }
        ]
    }
    mocker.patch('boto3.client', return_value=mock_rds)

    conn, response, replaced = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='ORCL',
        tenant_database_name='MY_TENANT_DB',
    )

    assert isinstance(conn, OracledbPoolConnection)
    assert (
        conn.secret_arn
        == 'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    assert response['target_name'] == 'MY_TENANT_DB'
    mock_rds.describe_tenant_databases.assert_called_once_with(
        DBInstanceIdentifier='inst1',
        TenantDBName='MY_TENANT_DB',
    )
    mock_rds.describe_db_instances.assert_not_called()


def test_internal_create_connection_tenant_database_no_secret_raises(mocker):
    """With no configured secret, refuse before describing the tenant."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)

    mock_rds = MagicMock()
    mock_rds.describe_tenant_databases.return_value = {
        'TenantDatabases': [{'MasterUsername': 'tenant_admin'}]
    }
    mocker.patch('boto3.client', return_value=mock_rds)

    with pytest.raises(ValueError, match='No secret resolved for RDS instance'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='ep1',
            port=1521,
            database='ORCL',
            service_name='ORCL',
            tenant_database_name='MY_TENANT_DB',
        )
    mock_rds.describe_tenant_databases.assert_not_called()


def test_internal_create_connection_tenant_database_not_found_raises(mocker):
    """Raises ValueError when no tenant database is found (with a configured secret)."""
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    mocker.patch.object(db_connection_map, 'get', return_value=None)

    mock_rds = MagicMock()
    mock_rds.describe_tenant_databases.return_value = {'TenantDatabases': []}
    mocker.patch('boto3.client', return_value=mock_rds)

    with pytest.raises(ValueError, match='No tenant database'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='ep1',
            port=1521,
            database='ORCL',
            service_name='ORCL',
            tenant_database_name='NONEXISTENT_DB',
        )


def test_internal_create_connection_target_name_differentiates_cache(mocker):
    """Same instance with different service_name values use different cache entries."""
    conn_a = MagicMock()
    conn_a.secret_arn = 'arn:a'  # pragma: allowlist secret
    conn_a.service_name = 'SVC_A'
    conn_a.sid = None

    conn_b = MagicMock()
    conn_b.secret_arn = 'arn:b'  # pragma: allowlist secret
    conn_b.service_name = 'SVC_B'
    conn_b.sid = None

    # First call returns conn_a, second returns conn_b
    mocker.patch.object(db_connection_map, 'get', side_effect=[conn_a, conn_b])

    result_a, resp_a, _ = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='SVC_A',
    )
    result_b, resp_b, _ = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='SVC_B',
    )

    assert result_a is conn_a
    assert result_b is conn_b
    assert resp_a['target_name'] == 'SVC_A'
    assert resp_b['target_name'] == 'SVC_B'


def test_internal_create_connection_rds_describe_best_effort_with_secret(mocker):
    """With a configured secret, a describe_db_instances failure is non-fatal (best-effort guard).

    Least-privilege operators (secretsmanager access but no rds:DescribeDBInstances) must
    still be able to connect; the multi-tenant guard is skipped when describe is denied.
    """
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')
    mock_rds = MagicMock()
    mock_rds.describe_db_instances.side_effect = ClientError(
        {'Error': {'Code': 'AccessDenied', 'Message': 'no rds:DescribeDBInstances'}},
        'DescribeDBInstances',
    )
    mocker.patch('boto3.client', return_value=mock_rds)

    conn, _, _ = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='ORCL',
    )

    assert isinstance(conn, OracledbPoolConnection)
    assert conn.host == 'ep1'


def test_internal_create_connection_rds_describe_required_without_secret(mocker):
    """With no configured secret, refuse before any describe_db_instances call."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mock_rds = MagicMock()
    mock_rds.describe_db_instances.side_effect = ClientError(
        {'Error': {'Code': 'AccessDenied', 'Message': 'no rds:DescribeDBInstances'}},
        'DescribeDBInstances',
    )
    mocker.patch('boto3.client', return_value=mock_rds)

    with pytest.raises(ValueError, match='No secret resolved for RDS instance'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='ep1',
            port=1521,
            database='ORCL',
            service_name='ORCL',
        )
    mock_rds.describe_db_instances.assert_not_called()


def test_internal_create_connection_multitenant_guard_best_effort_with_secret(mocker):
    """With a configured secret, a describe_db_instances failure is non-fatal (CDB guard best-effort)."""
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')
    mock_rds = MagicMock()
    mock_rds.describe_db_instances.side_effect = ClientError(
        {'Error': {'Code': 'AccessDenied', 'Message': 'no rds:DescribeDBInstances'}},
        'DescribeDBInstances',
    )
    mocker.patch('boto3.client', return_value=mock_rds)

    conn, _, _ = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='ORCL',
    )

    assert isinstance(conn, OracledbPoolConnection)
    assert conn.host == 'ep1'


def test_internal_create_connection_tenant_describe_best_effort_with_secret(mocker):
    """With a configured secret, a describe_tenant_databases failure is non-fatal (PDB path)."""
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')
    mock_rds = MagicMock()
    mock_rds.describe_tenant_databases.side_effect = ClientError(
        {'Error': {'Code': 'AccessDenied', 'Message': 'no rds:DescribeTenantDatabases'}},
        'DescribeTenantDatabases',
    )
    mocker.patch('boto3.client', return_value=mock_rds)

    conn, _, _ = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='mycdb',
        db_endpoint='cdb.rds.amazonaws.com',
        port=1521,
        database='ORCL',
        service_name='MYPDB',
        tenant_database_name='MYPDB',
    )

    assert isinstance(conn, OracledbPoolConnection)
    assert conn.host == 'cdb.rds.amazonaws.com'


def test_internal_create_connection_multitenant_without_tenant_db_name_raises(mocker):
    """Raises ValueError when instance is multi-tenant but no tenant_database_name provided."""
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    mocker.patch.object(db_connection_map, 'get', return_value=None)

    mock_rds = MagicMock()
    mock_rds.describe_db_instances.return_value = {
        'DBInstances': [
            {
                'MasterUsername': 'admin',
                'MultiTenant': True,
                'MasterUserSecret': {
                    'SecretArn': 'arn:aws:secretsmanager:us-east-1:123:secret:master'  # pragma: allowlist secret
                },
            }
        ]
    }
    mocker.patch('boto3.client', return_value=mock_rds)

    with pytest.raises(ValueError, match='multi-tenant.*tenant_database_name'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='ep1',
            port=1521,
            database='ORCL',
            service_name='ORCL',
        )


def test_internal_create_connection_non_multitenant_without_tenant_db_name_succeeds(mocker):
    """Non-multi-tenant instance connects fine without tenant_database_name."""
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')

    mock_rds = MagicMock()
    mock_rds.describe_db_instances.return_value = {
        'DBInstances': [
            {
                'MasterUsername': 'admin',
                'MultiTenant': False,
                'MasterUserSecret': {
                    'SecretArn': 'arn:aws:secretsmanager:us-east-1:123:secret:master'  # pragma: allowlist secret
                },
            }
        ]
    }
    mocker.patch('boto3.client', return_value=mock_rds)

    conn, response, replaced = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='ORCL',
    )

    assert isinstance(conn, OracledbPoolConnection)
    assert response['target_name'] == 'ORCL'
    assert replaced is None


# --- _parse_instance_identifier ---


def test_parse_instance_identifier_rds_plain_name():
    """Plain name without prefix is detected as RDS."""
    service_type, resolved_id = _parse_instance_identifier('my-rds-instance')
    assert service_type == 'rds'
    assert resolved_id == 'my-rds-instance'


def test_parse_instance_identifier_odb_short_id():
    """ID starting with adb_ is detected as ODB autonomous database."""
    service_type, resolved_id = _parse_instance_identifier('adb_zkt79n0iin')
    assert service_type == 'odb'
    assert resolved_id == 'adb_zkt79n0iin'


def test_parse_instance_identifier_odb_arn():
    """ODB ARN is detected and full ARN is returned as resolved_id."""
    arn = 'arn:aws:odb:us-east-1:361769571788:autonomous-database/adb_zkt79n0iin'
    service_type, resolved_id = _parse_instance_identifier(arn)
    assert service_type == 'odb'
    assert resolved_id == arn


def test_parse_instance_identifier_odb_arn_partition():
    """A partitioned ODB ARN (aws-us-gov) is recognized via the service field."""
    arn = 'arn:aws-us-gov:odb:us-gov-west-1:123456789012:autonomous-database/adb_gov'
    service_type, resolved_id = _parse_instance_identifier(arn)
    assert service_type == 'odb'
    assert resolved_id == arn


def test_parse_instance_identifier_odb_non_autonomous_arn_raises():
    """A non-Autonomous ODB ARN (e.g. cloud-vm-cluster) raises a clear error."""
    arn = 'arn:aws:odb:us-east-1:123456789012:cloud-vm-cluster/cvc_xxxxxxxx'
    with pytest.raises(ValueError, match='expected an Autonomous Database ARN'):
        _parse_instance_identifier(arn)


def test_parse_instance_identifier_rds_arn():
    """RDS ARN is detected and instance name is extracted."""
    arn = 'arn:aws:rds:us-east-1:123456789012:db:my-oracle-instance'
    service_type, resolved_id = _parse_instance_identifier(arn)
    assert service_type == 'rds'
    assert resolved_id == 'my-oracle-instance'


def test_parse_instance_identifier_empty_raises():
    """Empty identifier raises ValueError."""
    with pytest.raises(ValueError, match="can't be None or empty"):
        _parse_instance_identifier('')


def test_parse_instance_identifier_invalid_arn_raises():
    """ARN with too few parts raises ValueError."""
    with pytest.raises(ValueError, match='Invalid ARN format'):
        _parse_instance_identifier('arn:aws:odb:us-east-1')


def test_parse_instance_identifier_unsupported_service_raises():
    """ARN with unsupported service raises ValueError."""
    with pytest.raises(ValueError, match="Unsupported service 's3'"):
        _parse_instance_identifier('arn:aws:s3:us-east-1:123456789012:bucket:my-bucket')


# --- ODB Autonomous Database in internal_create_connection ---


def test_internal_create_connection_odb_autonomous_db(mocker):
    """ODB autonomous database path resolves endpoint from get_autonomous_database."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')

    mock_odb = MagicMock()
    mock_odb.get_autonomous_database.return_value = {
        'autonomousDatabase': {
            'privateEndpointIp': '10.0.1.50',
            'privateEndpoint': 'adb-private.us-east-1.example.com',
        }
    }
    mocker.patch('boto3.client', return_value=mock_odb)
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:adb-admin'  # pragma: allowlist secret
    )

    conn, response, replaced = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='adb_zkt79n0iin',
        db_endpoint=None,
        port=1522,
        database='ORCL',
        service_name='HIGH',
    )

    assert isinstance(conn, OracledbPoolConnection)
    # The private endpoint DNS name is used (not the IP) so TLS 'require' can validate
    # the server certificate.
    assert conn.host == 'adb-private.us-east-1.example.com'
    assert (
        conn.secret_arn
        == 'arn:aws:secretsmanager:us-east-1:123:secret:adb-admin'  # pragma: allowlist secret
    )
    assert response['db_endpoint'] == 'adb-private.us-east-1.example.com'
    assert response['instance_identifier'] == 'adb_zkt79n0iin'
    mock_odb.get_autonomous_database.assert_called_once_with(autonomousDatabaseId='adb_zkt79n0iin')


def test_internal_create_connection_odb_arn(mocker):
    """ODB ARN is correctly detected and used with get_autonomous_database."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')

    arn = 'arn:aws:odb:us-east-1:361769571788:autonomous-database/adb_zkt79n0iin'
    mock_odb = MagicMock()
    mock_odb.get_autonomous_database.return_value = {
        'autonomousDatabase': {
            'privateEndpoint': 'adb-arn.us-east-1.example.com',
            'privateEndpointIp': '10.0.1.100',
        }
    }
    mocker.patch('boto3.client', return_value=mock_odb)
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:odb-secret'  # pragma: allowlist secret
    )

    conn, response, replaced = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier=arn,
        db_endpoint=None,
        port=1522,
        database='ORCL',
        service_name='MEDIUM',
    )

    assert isinstance(conn, OracledbPoolConnection)
    assert response['db_endpoint'] == 'adb-arn.us-east-1.example.com'
    mock_odb.get_autonomous_database.assert_called_once_with(autonomousDatabaseId=arn)


def test_internal_create_connection_odb_no_endpoint_raises(mocker):
    """Raises ValueError when autonomous database has no private endpoint."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)

    mock_odb = MagicMock()
    mock_odb.get_autonomous_database.return_value = {'autonomousDatabase': {}}
    mocker.patch('boto3.client', return_value=mock_odb)
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:s'  # pragma: allowlist secret
    )

    with pytest.raises(ValueError, match='no private endpoint'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='adb_test123',
            db_endpoint=None,
            port=1522,
            database='ORCL',
            service_name='HIGH',
        )


def test_internal_create_connection_odb_no_secret_raises(mocker):
    """Raises ValueError when autonomous database is used without secret_arn."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)

    with pytest.raises(ValueError, match='secret_arn is required for ODB Autonomous Database'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='adb_test456',
            db_endpoint=None,
            port=1522,
            database='ORCL',
            service_name='HIGH',
        )


def test_internal_create_connection_odb_resolves_endpoint_before_cache_lookup(mocker):
    """ODB endpoint is resolved before the cache lookup so reconnects hit the cache.

    Regression guard for the pool leak: if the lookup ran with db_endpoint='' (before
    resolution), it would never match the entry stored under the resolved private IP,
    and every reconnect would build a new pool and orphan the old one.
    """
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:s'  # pragma: allowlist secret
    )
    mock_odb = MagicMock()
    mock_odb.get_autonomous_database.return_value = {
        'autonomousDatabase': {'privateEndpoint': 'adb-x.us-east-1.example.com'}
    }
    mocker.patch('boto3.client', return_value=mock_odb)
    get_spy = mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')

    internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='adb_test456',
        db_endpoint=None,
        port=1522,
        database='ORCL',
        service_name='HIGH',
    )

    # The cache lookup must use the resolved endpoint, not '' (db_endpoint arg is 3rd positional).
    assert get_spy.call_args.args[2] == 'adb-x.us-east-1.example.com'


def test_internal_create_connection_odb_with_explicit_endpoint(mocker):
    """When db_endpoint is explicitly provided for ODB, skips get_autonomous_database call."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')

    mock_boto = mocker.patch('boto3.client')
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:s'  # pragma: allowlist secret
    )

    conn, response, _ = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='adb_test789',
        db_endpoint='custom-endpoint.example.com',
        port=1522,
        database='ORCL',
        service_name='LOW',
    )

    assert conn.host == 'custom-endpoint.example.com'
    assert response['db_endpoint'] == 'custom-endpoint.example.com'
    # No API call needed since both endpoint and secret are provided
    mock_boto.assert_not_called()


def test_internal_create_connection_odb_with_explicit_secret(mocker):
    """When secret_arn is provided but no endpoint, calls get_autonomous_database to resolve endpoint."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')

    mock_odb = MagicMock()
    mock_odb.get_autonomous_database.return_value = {
        'autonomousDatabase': {
            'privateEndpoint': 'adb-secrettest.us-east-1.example.com',
        }
    }
    mocker.patch('boto3.client', return_value=mock_odb)
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:my-custom-secret'  # pragma: allowlist secret
    )

    conn, response, _ = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='adb_secrettest',
        db_endpoint=None,
        port=1522,
        database='ORCL',
        service_name='HIGH',
    )

    assert conn.host == 'adb-secrettest.us-east-1.example.com'
    assert (
        conn.secret_arn
        == 'arn:aws:secretsmanager:us-east-1:123:secret:my-custom-secret'  # pragma: allowlist secret
    )
    # Calls get_autonomous_database to resolve endpoint
    mock_odb.get_autonomous_database.assert_called_once()


def test_internal_create_connection_rds_no_endpoint_raises():
    """RDS instance without db_endpoint raises ValueError."""
    with pytest.raises(ValueError, match='db_endpoint is required for RDS'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='my-rds-instance',
            db_endpoint=None,
            port=1521,
            database='ORCL',
            service_name='ORCL',
        )


# --- main() ---


def test_main_sets_server_config(mocker):
    """main() parses args and configures server_config."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--allow_write_query',
            '--port',
            '2484',
            '--ssl_encryption',
            'noverify',
            '--max_rows',
            '500',
        ],
    )
    mock_mcp = mocker.patch.object(server_module, 'mcp')

    server_module.main()

    assert server_module.server_config.readonly_query is False
    assert server_module.server_config.configured_port == 2484
    assert server_module.server_config.ssl_encryption_mode == 'noverify'
    assert server_module.server_config.max_rows == 500
    mock_mcp.run.assert_called_once()


def test_main_startup_connection_validation(mocker):
    """main() validates connection at startup using validate_sync()."""
    from awslabs.oracle_mcp_server import server as server_module

    mock_pool_conn = MagicMock(spec=OracledbPoolConnection)
    mock_pool_conn.validate_sync = MagicMock()

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--connection_method',
            'ORACLE_PASSWORD',
            '--db_endpoint',
            'myhost.rds.amazonaws.com',
            '--region',
            'us-east-1',
            '--secret_arn',
            'arn:aws:secretsmanager:us-east-1:123:secret:test',
        ],
    )
    mocker.patch.object(server_module, 'mcp')
    mocker.patch(
        'awslabs.oracle_mcp_server.server.internal_create_connection',
        return_value=(mock_pool_conn, {}, None),
    )

    server_module.main()

    mock_pool_conn.validate_sync.assert_called_once()


def test_main_pins_resolved_startup_endpoint(mocker):
    """main() pins the endpoint resolved at startup (e.g. an auto-resolved ODB endpoint)."""
    from awslabs.oracle_mcp_server import server as server_module

    mock_pool_conn = MagicMock(spec=OracledbPoolConnection)
    mock_pool_conn.validate_sync = MagicMock()
    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--connection_method',
            'ORACLE_PASSWORD',
            '--instance_identifier',
            'adb_x',
            '--service_name',
            'HIGH',
            '--secret_arn',
            'arn:aws:secretsmanager:us-east-1:123:secret:s',
            '--region',
            'us-east-1',
            '--port',
            '1522',
        ],
    )
    mocker.patch.object(server_module, 'mcp')
    mocker.patch(
        'awslabs.oracle_mcp_server.server.internal_create_connection',
        return_value=(mock_pool_conn, {'db_endpoint': '10.0.9.9'}, None),
    )

    server_module.main()

    # Later connect_to_database calls reuse this resolved endpoint instead of re-resolving.
    assert server_config.configured_db_endpoint == '10.0.9.9'


def test_main_tenant_defaults_service_name_to_tenant(mocker):
    """A tenant connection with no --service_name uses the tenant DB name as the service."""
    from awslabs.oracle_mcp_server import server as server_module

    mock_pool_conn = MagicMock(spec=OracledbPoolConnection)
    mock_pool_conn.validate_sync = MagicMock()
    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--connection_method',
            'ORACLE_PASSWORD',
            '--instance_identifier',
            'mycdb',
            '--db_endpoint',
            'cdb.rds.amazonaws.com',
            '--tenant_database_name',
            'MYPDB',
            '--region',
            'us-east-1',
            '--secret_arn',
            'arn:aws:secretsmanager:us-east-1:123:secret:s',
        ],
    )
    mocker.patch.object(server_module, 'mcp')
    spy = mocker.patch(
        'awslabs.oracle_mcp_server.server.internal_create_connection',
        return_value=(mock_pool_conn, {'db_endpoint': 'cdb.rds.amazonaws.com'}, None),
    )

    server_module.main()

    assert server_config.configured_service_name == 'MYPDB'
    assert spy.call_args.kwargs['service_name'] == 'MYPDB'


def test_main_exits_cleanly_when_rds_instance_missing_endpoint(mocker):
    """RDS --instance_identifier without --db_endpoint exits(1) cleanly, no traceback."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--connection_method',
            'ORACLE_PASSWORD',
            '--instance_identifier',
            'mydb',
            '--region',
            'us-east-1',
        ],
    )
    mock_mcp = mocker.patch.object(server_module, 'mcp')

    with pytest.raises(SystemExit) as exc:
        server_module.main()

    assert exc.value.code == 1
    mock_mcp.run.assert_not_called()  # never reached the serving stage


def test_main_exits_cleanly_on_botocore_error(mocker):
    """A BotoCoreError (e.g. NoCredentialsError) at startup exits(1) cleanly, not a traceback."""
    from awslabs.oracle_mcp_server import server as server_module
    from botocore.exceptions import NoCredentialsError

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--connection_method',
            'ORACLE_PASSWORD',
            '--instance_identifier',
            'mydb',
            '--db_endpoint',
            'mydb.rds.amazonaws.com',
            '--region',
            'us-east-1',
            '--secret_arn',
            'arn:aws:secretsmanager:us-east-1:123:secret:s',
        ],
    )
    mock_mcp = mocker.patch.object(server_module, 'mcp')
    mocker.patch(
        'awslabs.oracle_mcp_server.server.internal_create_connection',
        side_effect=NoCredentialsError(),
    )

    with pytest.raises(SystemExit) as exc:
        server_module.main()

    assert exc.value.code == 1
    mock_mcp.run.assert_not_called()


# --- rollback in read-only mode for non-result queries ---


@pytest.mark.asyncio
async def test_execute_query_readonly_rollback_no_cursor_description():
    """In read-only mode, rollback is called even when cursor.description is None."""
    conn_obj = OracledbPoolConnection(
        host='localhost',
        port=1521,
        database='ORCL',
        readonly=True,
        secret_arn='arn:aws:secretsmanager:us-west-2:123456789:secret:test',  # pragma: allowlist secret
        region='us-west-2',
        service_name='ORCL',
        is_test=True,
    )

    mock_cursor = MagicMock()
    mock_cursor.description = None
    mock_cursor.execute = AsyncMock()
    mock_cursor.__aenter__ = AsyncMock(return_value=mock_cursor)
    mock_cursor.__aexit__ = AsyncMock(return_value=False)

    mock_conn = MagicMock()
    mock_conn.execute = AsyncMock()
    mock_conn.rollback = AsyncMock()
    mock_conn.commit = AsyncMock()
    mock_conn.cursor = MagicMock(return_value=mock_cursor)
    mock_conn.__aenter__ = AsyncMock(return_value=mock_conn)
    mock_conn.__aexit__ = AsyncMock(return_value=False)

    mock_pool = MagicMock()
    mock_pool.acquire = MagicMock(return_value=mock_conn)

    conn_obj.pool = mock_pool
    conn_obj.created_time = __import__('datetime').datetime.now()

    result = await conn_obj.execute_query('SELECT 1 FROM DUAL')

    mock_conn.rollback.assert_awaited_once()
    mock_conn.commit.assert_not_awaited()
    assert result == []


# --- _wrap_untrusted_data ---


def test_wrap_untrusted_data_contains_boundary_and_prefix():
    """_wrap_untrusted_data wraps data in randomized boundary tags with UNTRUSTED prefix."""
    from awslabs.oracle_mcp_server.server import _wrap_untrusted_data

    result = _wrap_untrusted_data([{'col': 'val'}])
    assert 'UNTRUSTED database content' in result
    assert 'DATA_' in result


def test_wrap_untrusted_data_boundary_is_randomized():
    """Each call to _wrap_untrusted_data generates a unique boundary tag."""
    from awslabs.oracle_mcp_server.server import _wrap_untrusted_data

    r1 = _wrap_untrusted_data({'a': 1})
    r2 = _wrap_untrusted_data({'a': 1})
    import re

    b1 = re.search(r'DATA_[0-9a-f]+', r1)
    b2 = re.search(r'DATA_[0-9a-f]+', r2)
    assert b1 and b2
    assert b1.group() != b2.group()


def test_wrap_untrusted_data_serializes_payload():
    """_wrap_untrusted_data serializes the data as JSON between boundary tags."""
    import json
    import re
    from awslabs.oracle_mcp_server.server import _wrap_untrusted_data

    data = [{'ID': 1, 'NAME': 'Alice'}]
    result = _wrap_untrusted_data(data)
    # Find the boundary tag name (the text inside angle brackets)
    m = re.search(r'<(DATA_[0-9a-f]+)>', result)
    assert m is not None
    boundary = m.group(1)
    # The tag appears twice: once in the prose and once as the actual block delimiter.
    # The content is between the last open-tag and the close-tag.
    open_tag = f'<{boundary}>'
    close_tag = f'</{boundary}>'
    inner = result.rsplit(open_tag, 1)[1].split(close_tag)[0].strip()
    assert json.loads(inner) == data


# --- readonly run_query end-to-end rejection ---


@pytest.mark.asyncio
async def test_run_query_readonly_rejects_v_dollar_view(mocker):
    """SELECT from v$sql is rejected in readonly mode (injection risk)."""
    from awslabs.oracle_mcp_server.server import run_query

    server_config.readonly_query = True
    mock_conn = MagicMock()
    mock_conn.readonly_query = True
    mocker.patch.object(db_connection_map, 'get', return_value=mock_conn)
    ctx = DummyCtx()
    with pytest.raises(MCPError):
        await run_query(
            sql='SELECT sql_text FROM v$sql',
            ctx=ctx,
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='endpoint1',
            database='ORCL',
        )
    mock_conn.execute_query.assert_not_called()


# --- --secret_arn CLI parsing ---


def test_main_secret_arn_per_target_parsing(mocker):
    """--secret_arn with key=arn syntax populates configured_secret_arns."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--secret_arn',
            'inst1=arn:aws:secretsmanager:us-east-1:123:secret:s1',
            '--secret_arn',
            'inst2=arn:aws:secretsmanager:us-east-1:123:secret:s2',
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    server_module.main()

    assert server_module.server_config.configured_secret_arns == {
        'inst1': 'arn:aws:secretsmanager:us-east-1:123:secret:s1',
        'inst2': 'arn:aws:secretsmanager:us-east-1:123:secret:s2',
    }
    assert server_module.server_config.configured_default_secret_arn is None


def test_main_secret_arn_bare_default(mocker):
    """A bare --secret_arn (no '=') sets configured_default_secret_arn."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--secret_arn',
            'arn:aws:secretsmanager:us-east-1:123:secret:default',
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    server_module.main()

    assert server_module.server_config.configured_default_secret_arn == (
        'arn:aws:secretsmanager:us-east-1:123:secret:default'
    )
    assert server_module.server_config.configured_secret_arns == {}


def test_main_secret_arn_invalid_key_arn_exits(mocker):
    """--secret_arn with empty key in key=arn syntax exits with code 2."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        ['prog', '--secret_arn', '=arn:bad'],
    )
    mocker.patch.object(server_module, 'mcp')

    with pytest.raises(SystemExit) as exc_info:
        server_module.main()
    assert exc_info.value.code == 2


def test_main_secret_arn_duplicate_key_exits(mocker):
    """Duplicate --secret_arn keys exit with code 2."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--secret_arn',
            'inst1=arn:aws:secretsmanager:us-east-1:123:secret:s1',
            '--secret_arn',
            'inst1=arn:aws:secretsmanager:us-east-1:123:secret:s2',
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    with pytest.raises(SystemExit) as exc_info:
        server_module.main()
    assert exc_info.value.code == 2


def test_main_secret_arn_two_bare_defaults_exits(mocker):
    """Two bare --secret_arn values (no '=') exits with code 2."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--secret_arn',
            'arn:aws:secretsmanager:us-east-1:123:secret:a',
            '--secret_arn',
            'arn:aws:secretsmanager:us-east-1:123:secret:b',
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    with pytest.raises(SystemExit) as exc_info:
        server_module.main()
    assert exc_info.value.code == 2


def test_main_secret_arn_mixed_per_target_and_default(mocker):
    """Mixing per-target and bare --secret_arn values works correctly."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--secret_arn',
            'inst1=arn:aws:secretsmanager:us-east-1:123:secret:specific',
            '--secret_arn',
            'arn:aws:secretsmanager:us-east-1:123:secret:fallback',
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    server_module.main()

    assert server_module.server_config.configured_secret_arns == {
        'inst1': 'arn:aws:secretsmanager:us-east-1:123:secret:specific',
    }
    assert server_module.server_config.configured_default_secret_arn == (
        'arn:aws:secretsmanager:us-east-1:123:secret:fallback'
    )


def test_internal_create_connection_uses_per_target_secret_arn(mocker):
    """Per-target --secret_arn overrides the bare default ARN."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mocker.patch.object(db_connection_map, 'set')

    per_target_arn = 'arn:aws:secretsmanager:us-east-1:123:secret:per-target'
    server_config.configured_secret_arns = {'inst1': per_target_arn}
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:default'
    )

    # describe_db_instances still runs for the multi-tenant guard; it must not
    # override the operator-configured per-target secret.
    mock_rds = MagicMock()
    mock_rds.describe_db_instances.return_value = {
        'DBInstances': [{'MasterUsername': 'admin', 'MultiTenant': False}]
    }
    mocker.patch('boto3.client', return_value=mock_rds)

    conn, response, replaced = internal_create_connection(
        region='us-east-1',
        connection_method=ConnectionMethod.ORACLE_PASSWORD,
        instance_identifier='inst1',
        db_endpoint='ep1',
        port=1521,
        database='ORCL',
        service_name='ORCL',
    )

    assert isinstance(conn, OracledbPoolConnection)
    assert conn.secret_arn == per_target_arn


def test_main_secret_arn_empty_value_exits(mocker):
    """An empty bare --secret_arn value exits with code 2."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--secret_arn',
            '',
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    with pytest.raises(SystemExit) as exc_info:
        server_module.main()
    assert exc_info.value.code == 2


# ─── whitespace stripping in --secret_arn parsing ────────────────────────────


def test_main_secret_arn_whitespace_stripped_per_target(mocker):
    """Whitespace around key and ARN in per-target --secret_arn is stripped."""
    from awslabs.oracle_mcp_server import server as server_module

    padded_value = '  inst1  =  arn:aws:secretsmanager:us-east-1:123:secret:x  '
    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--secret_arn',
            padded_value,
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    server_module.main()

    assert server_module.server_config.configured_secret_arns == {
        'inst1': 'arn:aws:secretsmanager:us-east-1:123:secret:x',
    }


def test_main_secret_arn_whitespace_stripped_bare_default(mocker):
    """Whitespace around a bare default --secret_arn is stripped."""
    from awslabs.oracle_mcp_server import server as server_module

    padded_value = '   arn:aws:secretsmanager:us-east-1:123:secret:default   '
    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--secret_arn',
            padded_value,
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    server_module.main()

    assert server_module.server_config.configured_default_secret_arn == (
        'arn:aws:secretsmanager:us-east-1:123:secret:default'
    )


def test_main_secret_arn_whitespace_only_key_exits(mocker):
    """A per-target value whose key is whitespace-only exits with code 2."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--secret_arn',
            '   =arn:aws:secretsmanager:us-east-1:123:secret:x',
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    with pytest.raises(SystemExit) as exc_info:
        server_module.main()
    assert exc_info.value.code == 2


def test_main_missing_connection_method_with_endpoint_exits(mocker):
    """--db_endpoint without --connection_method exits with code 1."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--db_endpoint',
            'myhost.rds.amazonaws.com',
            '--region',
            'us-east-1',
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    with pytest.raises(SystemExit) as exc_info:
        server_module.main()
    assert exc_info.value.code == 1


def test_main_missing_region_with_endpoint_exits(mocker):
    """--db_endpoint without --region exits with code 1."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--db_endpoint',
            'myhost.rds.amazonaws.com',
            '--connection_method',
            'ORACLE_PASSWORD',
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    with pytest.raises(SystemExit) as exc_info:
        server_module.main()
    assert exc_info.value.code == 1


def test_main_invalid_connection_method_exits(mocker):
    """Invalid --connection_method at startup exits with code 1."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        [
            'prog',
            '--connection_method',
            'INVALID_METHOD',
            '--db_endpoint',
            'myhost.rds.amazonaws.com',
            '--region',
            'us-east-1',
            '--service_name',
            'ORCL',
        ],
    )
    mocker.patch.object(server_module, 'mcp')

    with pytest.raises(SystemExit) as exc_info:
        server_module.main()
    assert exc_info.value.code == 1


def test_internal_create_connection_rds_not_found_error(mocker):
    """With no configured secret, refuse before any RDS describe (no NotFound mapping)."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)

    err = ClientError(
        error_response={'Error': {'Code': 'DBInstanceNotFound', 'Message': 'not found'}},
        operation_name='DescribeDBInstances',
    )
    mock_rds = MagicMock()
    mock_rds.describe_db_instances.side_effect = err
    mocker.patch('boto3.client', return_value=mock_rds)

    with pytest.raises(ValueError, match='No secret resolved for RDS instance'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='missing-inst',
            db_endpoint='ep1',
            port=1521,
            database='ORCL',
            service_name='ORCL',
        )
    mock_rds.describe_db_instances.assert_not_called()


def test_internal_create_connection_rds_other_client_error(mocker):
    """With no configured secret, refuse before any RDS describe (no error mapping)."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)

    err = ClientError(
        error_response={'Error': {'Code': 'AccessDenied', 'Message': 'no access'}},
        operation_name='DescribeDBInstances',
    )
    mock_rds = MagicMock()
    mock_rds.describe_db_instances.side_effect = err
    mocker.patch('boto3.client', return_value=mock_rds)

    with pytest.raises(ValueError, match='No secret resolved for RDS instance'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='ep1',
            port=1521,
            database='ORCL',
            service_name='ORCL',
        )


def test_internal_create_connection_empty_instances_raises(mocker):
    """Empty DBInstances list raises ValueError (with a configured secret)."""
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    mocker.patch.object(db_connection_map, 'get', return_value=None)

    mock_rds = MagicMock()
    mock_rds.describe_db_instances.return_value = {'DBInstances': []}
    mocker.patch('boto3.client', return_value=mock_rds)

    with pytest.raises(ValueError, match='returned no instances'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='ep1',
            port=1521,
            database='ORCL',
            service_name='ORCL',
        )


# --- regression coverage for review findings (multi-tenant guard, ssl reconnect, ARN) ---


def test_internal_create_connection_multitenant_with_secret_still_validates(mocker):
    """Multi-tenant guard runs even when a secret_arn is configured (not bypassed)."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    mock_rds = MagicMock()
    mock_rds.describe_db_instances.return_value = {
        'DBInstances': [{'MasterUsername': 'admin', 'MultiTenant': True}]
    }
    mocker.patch('boto3.client', return_value=mock_rds)

    with pytest.raises(ValueError, match='multi-tenant.*tenant_database_name'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='ep1',
            port=1521,
            database='ORCL',
            service_name='ORCL',
        )


def test_parse_instance_identifier_rds_cluster_arn_raises():
    """RDS cluster ARN (resource type != 'db') is rejected with a clear error."""
    with pytest.raises(ValueError, match='Unsupported RDS ARN'):
        _parse_instance_identifier('arn:aws:rds:us-east-1:123456789012:cluster:my-cluster')


def test_resolve_odb_private_endpoint_uses_dns_name(mocker):
    """The private endpoint DNS name (privateEndpoint) is used, not the IP."""
    from awslabs.oracle_mcp_server.server import _resolve_odb_private_endpoint

    mock_odb = MagicMock()
    mock_odb.get_autonomous_database.return_value = {
        'autonomousDatabase': {
            'privateEndpointIp': '10.0.1.50',
            'privateEndpoint': 'adb-private.us-east-1.example.com',
        }
    }
    mocker.patch('boto3.client', return_value=mock_odb)

    assert (
        _resolve_odb_private_endpoint('us-east-1', 'adb_x') == 'adb-private.us-east-1.example.com'
    )


def test_resolve_odb_private_endpoint_missing_dns_name_raises(mocker):
    """When privateEndpoint (the DNS name) is absent, resolution raises — no IP fallback."""
    from awslabs.oracle_mcp_server.server import _resolve_odb_private_endpoint

    mock_odb = MagicMock()
    mock_odb.get_autonomous_database.return_value = {
        'autonomousDatabase': {'privateEndpointIp': '10.0.1.50'}
    }
    mocker.patch('boto3.client', return_value=mock_odb)

    with pytest.raises(ValueError, match='no private endpoint'):
        _resolve_odb_private_endpoint('us-east-1', 'adb_x')


def test_resolve_odb_private_endpoint_client_error(mocker):
    """get_autonomous_database ClientError surfaces a clear ValueError."""
    server_config.configured_default_secret_arn = (
        'arn:aws:secretsmanager:us-east-1:123:secret:cfg'  # pragma: allowlist secret
    )
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mock_odb = MagicMock()
    mock_odb.get_autonomous_database.side_effect = ClientError(
        {'Error': {'Code': 'AccessDeniedException', 'Message': 'not onboarded'}},
        'GetAutonomousDatabase',
    )
    mocker.patch('boto3.client', return_value=mock_odb)

    with pytest.raises(ValueError, match='Failed to get autonomous database'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='adb_err',
            db_endpoint=None,
            port=1522,
            database='ORCL',
            service_name='HIGH',
        )


def test_internal_create_connection_tenant_describe_client_error(mocker):
    """With no configured secret, refuse before any tenant describe (no error mapping)."""
    mocker.patch.object(db_connection_map, 'get', return_value=None)
    mock_rds = MagicMock()
    mock_rds.describe_tenant_databases.side_effect = ClientError(
        {'Error': {'Code': 'DBInstanceNotFound', 'Message': 'nope'}},
        'DescribeTenantDatabases',
    )
    mocker.patch('boto3.client', return_value=mock_rds)

    with pytest.raises(ValueError, match='No secret resolved for RDS instance'):
        internal_create_connection(
            region='us-east-1',
            connection_method=ConnectionMethod.ORACLE_PASSWORD,
            instance_identifier='inst1',
            db_endpoint='ep1',
            port=1521,
            database='ORCL',
            service_name='ORCL',
            tenant_database_name='MYPDB',
        )
    mock_rds.describe_tenant_databases.assert_not_called()


def test_main_ssl_encryption_sets_mode(mocker):
    """--ssl_encryption sets the single operator-configured TLS mode."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch('sys.argv', ['prog', '--ssl_encryption', 'noverify'])
    mocker.patch.object(server_module, 'mcp')

    server_module.main()

    assert server_module.server_config.ssl_encryption_mode == 'noverify'


def test_main_ssl_encryption_defaults_to_require(mocker):
    """With no --ssl_encryption, the default mode is require."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch('sys.argv', ['prog'])
    mocker.patch.object(server_module, 'mcp')

    server_module.main()

    assert server_module.server_config.ssl_encryption_mode == 'require'


def test_main_ssl_encryption_invalid_mode_exits(mocker):
    """An unrecognized --ssl_encryption value exits with code 2 (no silent plaintext)."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch('sys.argv', ['prog', '--ssl_encryption', 'true'])
    mocker.patch.object(server_module, 'mcp')

    with pytest.raises(SystemExit) as exc_info:
        server_module.main()
    assert exc_info.value.code == 2


def test_main_rejects_both_service_name_and_sid(mocker):
    """Supplying both --service_name and --sid exits at startup (sole enforcement point)."""
    from awslabs.oracle_mcp_server import server as server_module

    mocker.patch(
        'sys.argv',
        ['prog', '--db_endpoint', 'ep', '--service_name', 'ORCL', '--sid', 'ORCL'],
    )
    mocker.patch.object(server_module, 'mcp')

    with pytest.raises(SystemExit) as exc_info:
        server_module.main()
    assert exc_info.value.code == 1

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

"""Tests for the Redshift MCP Server tools."""

import gc
import math
import pytest
import re
import sys
import time
import weakref
from awslabs.redshift_mcp_server import clusters as clusters_module
from awslabs.redshift_mcp_server import redshift as redshift_module
from awslabs.redshift_mcp_server.clusters import resolve_cluster
from awslabs.redshift_mcp_server.consts import (
    ACCESS_MODE_READ_ONLY,
    ACCESS_MODE_READ_WRITE,
    LOG_LEVEL_DEFAULT,
    MAX_OPEN_TRANSACTIONS_PER_TARGET_DEFAULT,
    MAX_RESULT_ROWS_DEFAULT,
    SESSION_KEEPALIVE_DEFAULT,
    SESSION_KEEPALIVE_MAX,
)
from awslabs.redshift_mcp_server.models import (
    ClusterKey,
    QueryResult,
    RedshiftCatalog,
    RedshiftCluster,
    RedshiftColumn,
    RedshiftDatabase,
    RedshiftSchema,
    RedshiftTable,
)
from awslabs.redshift_mcp_server.review.models import (
    ReviewFinding,
    ReviewRecommendation,
    ReviewResult,
)
from awslabs.redshift_mcp_server.server import (
    _CATALOG_DATABASES_EXPRESS_ONLY,
    _CATALOGS_EXPRESS_ONLY,
    _CHUNK_CHARS,
    _SKILL_USAGE,
    GUIDE_POINTER,
    ConfirmWrite,
    _current_settings,
    _execute_query_annotations,
    _resolve_log_file,
    _resolve_log_level,
    _tool_failed,
    _write_confirmation,
    execute_query_tool,
    list_catalogs_tool,
    list_clusters_tool,
    list_columns_tool,
    list_databases_tool,
    list_schemas_tool,
    list_tables_tool,
    mcp,
    retrieve_skill_file_tool,
    review_cluster_tool,
)
from awslabs.redshift_mcp_server.settings import (
    max_open_transactions_per_target,
    max_result_rows,
    session_keepalive,
)
from awslabs.redshift_mcp_server.transactions import NamedTransactionManager
from botocore.exceptions import ClientError, NoRegionError
from datetime import datetime
from helpers import _fake_batch, _fake_cluster
from mcp.server.mcpserver import Context, Elicit, MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import CallToolResult, TextContent
from pathlib import Path


# Found from this file rather than from the server, so the tests read the files as shipped.
SKILL_DIR = (
    Path(__file__).parents[1] / 'awslabs' / 'redshift_mcp_server' / 'skills' / 'redshift-guide'
)
REFERENCES = sorted(f'references/{path.name}' for path in (SKILL_DIR / 'references').glob('*.md'))


class TestWriteConfirmation:
    """The resolver asks the client only when a write needs confirming, naming where it goes."""

    def _configure(self, mocker, access_mode, skip):
        """Pin the resolved access mode and confirmation opt-out."""
        mocker.patch('awslabs.redshift_mcp_server.server.ACCESS_MODE', access_mode)
        mocker.patch('awslabs.redshift_mcp_server.server.SKIP_WRITE_CONFIRMATION', skip)

    def _ctx(self, mocker, *, can_elicit=True):
        """Build a context whose session reports the client's elicitation support."""
        ctx = mocker.Mock()
        ctx.session.check_client_capability = mocker.Mock(return_value=can_elicit)
        return ctx

    def _ask(self, mocker, sql, **transaction):
        """Ask about one statement on the test cluster's dev database."""
        return _write_confirmation(
            self._ctx(mocker), 'test-cluster', 'provisioned', 'dev', sql, **transaction
        )

    @pytest.mark.parametrize(
        'sql', ['SELECT pg_terminate_backend(123)', 'SELECT pg_cancel_backend(123)']
    )
    def test_read_write_asks_before_ending_or_cancelling_a_session(self, mocker, sql):
        """Read as a SELECT, either ran unasked and could end another caller's work."""
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)

        result = self._ask(mocker, sql)

        assert isinstance(result, Elicit)
        assert sql in result.message

    def test_read_write_asks_about_a_statement_only_read_only_mode_denies(self, mocker):
        """Guarded with the read-only list, a GRANT in read-write mode was refused.

        And the refusal named the wrong mode: `not allowed in read-only mode`.
        """
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)

        result = self._ask(mocker, 'GRANT SELECT ON t TO u')

        assert isinstance(result, Elicit)

    def test_read_write_asks_the_client(self, mocker):
        """Read-write mode returns a request to elicit, against the ConfirmWrite schema."""
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)

        result = self._ask(mocker, 'DELETE FROM t')

        assert isinstance(result, Elicit)
        assert result.schema is ConfirmWrite

    @pytest.mark.parametrize('reprobe', [300, 0], ids=['latched', 'reprobe_due'])
    def test_a_write_is_asked_about_whatever_the_batch_latch_says(self, mocker, reprobe):
        """No state of the latch may decide this, because the tool body reads it again later.

        Skipping the prompt while the batch action is denied saved the caller a question about a
        write the compatibility path refuses anyway. But the re-probe window could fall between
        the two reads - latched here, spent by the time the body probed - and that write ran
        unasked. One prompt in a configuration where every write is refused is the cheaper side.
        """
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)
        # Under the key the latch is written under, which the arguments here spell out.
        latched = {ClusterKey('test-cluster', 'provisioned'): time.monotonic()}
        redshift_module._no_batch_since.update(latched)
        mocker.patch('awslabs.redshift_mcp_server.redshift.FALLBACK_NO_BATCH_REPROBE', reprobe)

        result = self._ask(mocker, 'DELETE FROM t')

        assert isinstance(result, Elicit)
        # Unread as well as unheeded: reading a due re-probe spends it, and the body needs it.
        assert redshift_module._no_batch_since == latched

    def test_prompt_names_target_and_statement(self, mocker):
        """The prompt tells the user which cluster and statement they are approving."""
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)

        result = self._ask(mocker, 'DELETE FROM t')

        assert isinstance(result, Elicit)
        assert 'test-cluster (provisioned):dev' in result.message
        assert 'DELETE FROM t' in result.message
        assert 'cannot be rolled back' in result.message

    @pytest.mark.parametrize('cluster_type', ['provisioned', 'serverless'])
    def test_the_prompt_names_the_type_it_was_given(self, mocker, cluster_type):
        """The identifier alone can name two warehouses, so the user must see which this is."""
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)

        result = _write_confirmation(
            self._ctx(mocker), 'shared', cluster_type, 'dev', 'DELETE FROM t'
        )

        assert isinstance(result, Elicit)
        assert f'against shared ({cluster_type}):dev?' in result.message

    @pytest.mark.parametrize(
        ('database_name', 'runs_in'),
        [
            pytest.param('awsdatacatalog', 'dev', id='glue-runs-in-dev'),
            pytest.param(
                'mybucket@s3tablescatalog', 'mybucket@s3tablescatalog', id='external-database'
            ),
        ],
    )
    def test_the_prompt_names_the_database_an_express_statement_runs_in(
        self, mocker, database_name, runs_in
    ):
        """An external database is where the statement runs; any other name runs it in `dev`."""
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)

        result = _write_confirmation(
            self._ctx(mocker), 'Express', 'express', database_name, 'DELETE FROM t'
        )

        assert isinstance(result, Elicit)
        assert f'against Express (express):{runs_in}?' in result.message

    def test_a_write_inside_a_transaction_is_not_described_as_final(self, mocker):
        """Inside a transaction the write is not final until it is committed."""
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)

        result = self._ask(mocker, 'DELETE FROM t', in_transaction='load')

        assert isinstance(result, Elicit)
        assert "transaction 'load'" in result.message
        assert 'not final until you commit' in result.message
        # Scoped the same way the rollback branch is: a rollback does not reach S3.
        assert 'outside the database' in result.message
        assert 'cannot be rolled back' not in result.message

    def test_a_write_that_commits_in_the_same_call_is_described_as_final(self, mocker):
        """The call being approved takes the commit decision, so it cannot be called pending."""
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)

        result = self._ask(mocker, 'DELETE FROM t', commit_transaction='load')

        assert isinstance(result, Elicit)
        assert "transaction 'load'" in result.message
        assert 'commits it' in result.message
        assert 'cannot be rolled back' in result.message
        assert 'not final until you commit' not in result.message

    def test_a_write_that_is_rolled_back_in_the_same_call_says_it_is_discarded(self, mocker):
        """Promising a pending commit would overstate what approving it keeps."""
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)

        result = self._ask(mocker, 'DELETE FROM t', rollback_transaction='load')

        assert isinstance(result, Elicit)
        assert "transaction 'load'" in result.message
        assert 'in the database is discarded' in result.message
        # Scoped, because a rollback does not reach what UNLOAD already wrote to S3.
        assert 'outside the database' in result.message
        assert 'not final until you commit' not in result.message

    @pytest.mark.parametrize(
        ('access_mode', 'skip', 'sql', 'transaction'),
        [
            # A bare commit or rollback runs no statement of the caller's.
            (ACCESS_MODE_READ_WRITE, False, None, {'commit_transaction': 'load'}),
            # A recognized read is not confirmed, even when writes are permitted.
            (ACCESS_MODE_READ_WRITE, False, 'SELECT 1', {}),
            # Read-only mode persists nothing, a write included.
            (ACCESS_MODE_READ_ONLY, False, 'DELETE FROM t', {}),
            (ACCESS_MODE_READ_WRITE, True, 'DELETE FROM t', {}),
        ],
        ids=['closing', 'read', 'read_only', 'opt_out'],
    )
    def test_nothing_is_asked_when_no_approval_is_due(
        self, mocker, access_mode, skip, sql, transaction
    ):
        """None of these calls is due an approval."""
        self._configure(mocker, access_mode, skip)

        result = self._ask(mocker, sql, **transaction)

        assert result == ConfirmWrite(confirmed=True)

    def test_rejected_sql_is_not_prompted_for(self, mocker):
        """Stacked statements are rejected by the guard before anyone is asked."""
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)
        ctx = self._ctx(mocker)

        with pytest.raises(ToolError, match='single SQL statement is allowed'):
            _write_confirmation(
                ctx, 'test-cluster', 'provisioned', 'dev', 'SELECT 1; DROP TABLE t'
            )

        ctx.session.check_client_capability.assert_not_called()

    def test_client_that_cannot_prompt_is_refused(self, mocker):
        """A client without elicitation support is refused rather than run unconfirmed."""
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)

        with pytest.raises(ToolError, match='cannot prompt for confirmation'):
            _write_confirmation(
                self._ctx(mocker, can_elicit=False),
                'test-cluster',
                'provisioned',
                'dev',
                'DELETE FROM t',
            )

    def test_refusal_names_the_opt_out(self, mocker):
        """The refusal tells the operator which setting lets them proceed."""
        self._configure(mocker, ACCESS_MODE_READ_WRITE, False)

        with pytest.raises(ToolError, match='UNSAFE_SKIP_WRITE_CONFIRMATION'):
            _write_confirmation(
                self._ctx(mocker, can_elicit=False),
                'test-cluster',
                'provisioned',
                'dev',
                'DELETE FROM t',
            )


class TestExecuteQueryAnnotations:
    """The execute_query annotations describe the mode the server actually runs in."""

    def test_read_only_mode_advertises_read_only(self):
        """Read-only mode keeps the read-only hints and title."""
        annotations = _execute_query_annotations(ACCESS_MODE_READ_ONLY)

        assert annotations.title == 'Execute read-only Redshift query'
        assert annotations.read_only_hint is True
        assert annotations.destructive_hint is False
        assert annotations.idempotent_hint is True
        assert annotations.open_world_hint is True

    def test_read_write_mode_advertises_destructive(self):
        """Read-write mode drops the read-only claim and flags the tool as destructive."""
        annotations = _execute_query_annotations(ACCESS_MODE_READ_WRITE)

        assert annotations.title == 'Execute read-write Redshift query'
        assert annotations.read_only_hint is False
        assert annotations.destructive_hint is True
        assert annotations.idempotent_hint is False
        assert annotations.open_world_hint is True


class TestCurrentSettings:
    """The settings block reports resolved values the caller cannot read for itself."""

    def test_lists_every_setting_with_its_value(self):
        """Each setting the prose names appears with the value this server resolved."""
        settings = _current_settings()

        assert '## Current Settings' in settings
        assert f'`ACCESS_MODE`: {ACCESS_MODE_READ_ONLY}' in settings
        assert '`UNSAFE_SKIP_WRITE_CONFIRMATION`: false' in settings
        assert f'`SESSION_KEEPALIVE`: {session_keepalive()} seconds' in settings
        assert (
            f'`MAX_OPEN_TRANSACTIONS_PER_TARGET`: {max_open_transactions_per_target()}' in settings
        )
        # So an agent can plan a query to fit before it is refused.
        assert f'`MAX_RESULT_ROWS`: {max_result_rows()}' in settings

    def test_confirmed_writes_hand_over_nothing(self):
        """With the prompt on, the caller is asked to take on no duty of its own."""
        assert 'get their agreement yourself' not in _current_settings()

    def test_skipped_confirmation_states_it_and_delegates_the_check(self, mocker):
        """With the prompt off, the block reports the mechanism and hands over the duty."""
        mocker.patch('awslabs.redshift_mcp_server.server.SKIP_WRITE_CONFIRMATION', True)

        settings = _current_settings()

        assert '`UNSAFE_SKIP_WRITE_CONFIRMATION`: true' in settings
        assert 'get their agreement yourself' in settings

    def test_the_instructions_lead_with_the_pointer_and_then_the_settings(self):
        """A client that keeps only the start of the instructions still shows both."""
        assert mcp.instructions is not None
        assert mcp.instructions.startswith(f'{GUIDE_POINTER}\n{_current_settings()}')

    # SESSION_KEEPALIVE at its bound; the two unbounded caps beyond any real setting.
    @pytest.mark.parametrize(
        'access_mode, skip, keepalive, transactions, rows',
        [
            (
                ACCESS_MODE_READ_ONLY,
                False,
                SESSION_KEEPALIVE_DEFAULT,
                MAX_OPEN_TRANSACTIONS_PER_TARGET_DEFAULT,
                MAX_RESULT_ROWS_DEFAULT,
            ),
            (ACCESS_MODE_READ_WRITE, True, SESSION_KEEPALIVE_MAX, 1_000, 1_000_000),
        ],
        ids=['defaults', 'longest'],
    )
    def test_the_pointer_and_the_settings_end_within_the_first_2048_chars(
        self, mocker, access_mode, skip, keepalive, transactions, rows
    ):
        """Some clients keep only the first 2,048 characters of the instructions."""
        mocker.patch('awslabs.redshift_mcp_server.server.ACCESS_MODE', access_mode)
        mocker.patch('awslabs.redshift_mcp_server.server.SKIP_WRITE_CONFIRMATION', skip)
        mocker.patch(
            'awslabs.redshift_mcp_server.server.session_keepalive', return_value=keepalive
        )
        mocker.patch(
            'awslabs.redshift_mcp_server.server.max_open_transactions_per_target',
            return_value=transactions,
        )
        mocker.patch('awslabs.redshift_mcp_server.server.max_result_rows', return_value=rows)

        lead = f'{GUIDE_POINTER}\n{_current_settings()}'

        assert f'`MAX_RESULT_ROWS`: {rows}\n' in lead
        assert len(lead) <= 2048


@pytest.mark.asyncio
async def test_tool_annotations():
    """Test that every tool advertises its read-only behavior to MCP clients.

    The server under test is registered with the default (read-only) mode, since the
    tests do not set ACCESS_MODE.
    """
    expected_titles = {
        'retrieve_skill_file': 'Retrieve Redshift guide',
        'list_clusters': 'List Redshift clusters and workgroups',
        'list_catalogs': 'List Redshift catalogs',
        'list_databases': 'List Redshift databases',
        'list_schemas': 'List Redshift schemas',
        'list_tables': 'List Redshift tables',
        'list_columns': 'List Redshift columns',
        'execute_query': 'Execute read-only Redshift query',
        'review_cluster': 'Review Redshift cluster',
    }

    tools = {tool.name: tool for tool in await mcp.list_tools()}

    assert tools.keys() == expected_titles.keys()
    for name, title in expected_titles.items():
        annotations = tools[name].annotations
        assert annotations is not None
        assert annotations.title == title
        assert annotations.read_only_hint is True
        assert annotations.destructive_hint is False
        assert annotations.idempotent_hint is True
        # The guide tool reads only files this package ships; the rest reach the AWS account.
        assert annotations.open_world_hint is (name != 'retrieve_skill_file')


@pytest.mark.asyncio
async def test_resolved_confirmation_is_not_a_tool_argument():
    """The confirmation is resolved server-side, so the model cannot supply it."""
    tools = {tool.name: tool for tool in await mcp.list_tools()}

    properties = tools['execute_query'].input_schema['properties']

    assert set(properties) == {
        'cluster_identifier',
        'database_name',
        'sql',
        'begin_transaction',
        'in_transaction',
        'commit_transaction',
        'rollback_transaction',
        'cluster_type',
    }


@pytest.mark.asyncio
async def test_every_tool_taking_a_cluster_requires_its_type():
    """One identifier can name a provisioned cluster and a workgroup, so alone it picks neither."""
    tools = await mcp.list_tools()
    taking_a_cluster = [
        tool for tool in tools if 'cluster_identifier' in tool.input_schema['properties']
    ]

    assert len(taking_a_cluster) == 7
    for tool in taking_a_cluster:
        assert 'cluster_type' in tool.input_schema['required'], tool.name
        assert tool.input_schema['properties']['cluster_type']['enum'] == [
            'provisioned',
            'serverless',
            'express',
        ]


@pytest.mark.asyncio
async def test_express_is_accepted_as_a_cluster_type(mocker):
    """The schema admits `express`, and the value reaches the layer below unchanged."""
    discover = mocker.patch(
        'awslabs.redshift_mcp_server.server.discover_catalogs', return_value=[]
    )

    await mcp.call_tool(
        'list_catalogs', {'cluster_identifier': 'Express', 'cluster_type': 'express'}
    )

    discover.assert_called_once_with(
        cluster_identifier='Express', database_name='dev', cluster_type='express'
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('tool', 'last'),
    [
        ('list_clusters', 'with type express.'),
        ('list_databases', '"<bucket>@s3tablescatalog"."<namespace>"."<table>"`.'),
        ('list_schemas', 'returns no schemas and no error.'),
    ],
)
async def test_the_express_text_ends_within_the_first_1024_chars(tool, last):
    """Some clients keep only the first 1,024 characters of a tool description."""
    tools = {listed.name: listed for listed in await mcp.list_tools()}
    description = tools[tool].description

    assert description is not None
    assert description.index(last) + len(last) <= 1024


@pytest.mark.asyncio
async def test_a_catalog_scoped_database_id_reaches_the_wire_under_its_field_name(mocker):
    """Read from the `id` column, the field still goes out as `database_id`.

    Tool results are serialized by alias, so an alias of `id` reached the caller as `id`, under
    a name the tool description does not use.
    """
    mocker.patch(
        'awslabs.redshift_mcp_server.server.discover_databases',
        return_value=RedshiftDatabase.from_redshift_response(
            {
                'ColumnMetadata': [{'name': 'database_name'}, {'name': 'id'}],
                'Records': [[{'stringValue': 'dev@my_catalog'}, {'stringValue': 'db-1'}]],
            }
        ),
    )

    result = await mcp.call_tool(
        'list_databases',
        {
            'cluster_identifier': 'Express',
            'cluster_type': 'express',
            'database_catalog_name': 'my_catalog',
        },
    )
    tools = {tool.name: tool for tool in await mcp.list_tools()}

    assert isinstance(result, CallToolResult)
    assert result.structured_content is not None
    (database,) = result.structured_content['result']
    assert database['database_id'] == 'db-1'
    assert 'id' not in database
    output_schema = tools['list_databases'].output_schema
    assert output_schema is not None
    fields = output_schema['$defs']['RedshiftDatabase']['properties']
    assert 'database_id' in fields
    assert 'id' not in fields


class TestTheGuide:
    """retrieve_skill_file serves the guide and its references, and nothing else in the package."""

    @pytest.mark.asyncio
    async def test_it_lists_with_the_usage_note_and_optional_arguments(self):
        """The guide comes back from the call; the description only says when to make it."""
        tools = {tool.name: tool for tool in await mcp.list_tools()}
        tool = tools['retrieve_skill_file']

        assert len(tools) == 9
        assert tool.description == _SKILL_USAGE
        # A structured copy would send every file twice.
        assert tool.output_schema is None
        assert set(tool.input_schema['properties']) == {'file', 'chunk'}
        assert not tool.input_schema.get('required')
        chunk = tool.input_schema['properties']['chunk']
        assert (chunk['default'], chunk['minimum']) == (1, 1)

    def test_the_usage_note_lists_each_file_of_more_than_one_chunk_with_its_count(self):
        """The model plans one parallel call per chunk from this list."""
        counts = {
            file: math.ceil(len((SKILL_DIR / file).read_text(encoding='utf-8')) / _CHUNK_CHARS)
            for file in REFERENCES
        }
        listed = re.findall(r'`(references/[^`]+)` \((\d+) chunks\)', _SKILL_USAGE)

        assert listed
        assert listed == [(file, str(count)) for file, count in counts.items() if count > 1]

    @pytest.mark.asyncio
    async def test_the_pointer_comes_first_in_the_instructions_and_every_other_tool(self):
        """A client may show the model the instructions alone, or a tool's description alone."""
        others = [tool for tool in await mcp.list_tools() if tool.name != 'retrieve_skill_file']

        assert len(GUIDE_POINTER) <= 160
        assert mcp.instructions is not None
        assert mcp.instructions.startswith(GUIDE_POINTER)
        assert len(others) == 8
        for tool in others:
            assert tool.description and tool.description.startswith(GUIDE_POINTER), tool.name

    @pytest.mark.asyncio
    async def test_no_argument_returns_the_guide_without_its_frontmatter(self):
        """Called directly as well, where only the signature supplies the default."""
        skill = (SKILL_DIR / 'SKILL.md').read_text(encoding='utf-8')
        body = skill.split('---\n', 2)[2]

        assert skill.startswith('---\nname: redshift-guide\n')
        assert await retrieve_skill_file_tool() == body
        result = await mcp.call_tool('retrieve_skill_file', {})
        assert isinstance(result, CallToolResult)
        assert result.content == [TextContent(type='text', text=body)]
        assert result.structured_content is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize('file', REFERENCES)
    async def test_each_reference_comes_back_whole_across_its_chunks(self, file):
        """Joined, byte for byte what the package ships; each chunk within Kiro IDE's 30,000 chars."""
        expected = (SKILL_DIR / file).read_text(encoding='utf-8')
        count = math.ceil(len(expected) / _CHUNK_CHARS)
        served = [await retrieve_skill_file_tool(file=file, chunk=n) for n in range(1, count + 1)]
        # Every chunk but the last ends naming the next.
        lines = [f'\n\n[Continued in chunk {n} of {count}.]' for n in range(2, count + 1)] + ['']

        assert all(len(text) <= 30_000 for text in served)
        assert all(text.endswith(line) for text, line in zip(served, lines))
        assert ''.join(text.removesuffix(line) for text, line in zip(served, lines)) == expected
        with pytest.raises(ToolError) as refused:
            await retrieve_skill_file_tool(file=file, chunk=count + 1)
        assert str(refused.value) == f'Chunk {count + 1} not found: {file} ends at chunk {count}.'

    @pytest.mark.asyncio
    async def test_each_chunk_served_is_logged_by_its_path_and_number(self, mocker):
        """The end-to-end guide scenario grades the server log by these lines."""
        info = mocker.patch('awslabs.redshift_mcp_server.server.logger.info')

        await retrieve_skill_file_tool()
        await retrieve_skill_file_tool(file='references/redshift-storage-remediation.md')
        with pytest.raises(ToolError):
            await retrieve_skill_file_tool(file='SKILL.md')

        assert [logged.args[0] for logged in info.call_args_list] == [
            'Serving skill file SKILL.md chunk 1 of 1',
            'Serving skill file references/redshift-storage-remediation.md chunk 1 of 2',
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'file',
        [
            '../SKILL.md',
            'references/../SKILL.md',
            'references/../../server.py',
            '/etc/passwd',
            str(SKILL_DIR / REFERENCES[0]),
            f'{REFERENCES[0]}\x00',
            f'{REFERENCES[0]}\n\x1b[2K',
            'SKILL.md',
            'README.md',
            REFERENCES[0].removeprefix('references/'),
            REFERENCES[0].upper(),
            f'./{REFERENCES[0]}',
            'references/',
            '',
        ],
    )
    async def test_anything_but_a_listed_reference_is_refused(self, file):
        """The refusal lists what is there, and echoes the request with control characters escaped."""
        with pytest.raises(ToolError) as refused:
            await retrieve_skill_file_tool(file=file)

        message = str(refused.value)
        assert message == (
            f'Skill file not found: {file!r}. Available files: {", ".join(REFERENCES)}'
        )
        assert message.isprintable()

    def test_every_reference_the_files_cite_exists_and_the_guide_cites_every_reference(self):
        """A dangling citation sends the model to a refusal; an uncited reference is never read."""
        pattern = r'references/[A-Za-z0-9._-]+\.md'
        guide = (SKILL_DIR / 'SKILL.md').read_text(encoding='utf-8')
        files = [guide, *((SKILL_DIR / file).read_text(encoding='utf-8') for file in REFERENCES)]

        assert set(re.findall(pattern, guide)) == set(re.findall(pattern, '\n'.join(files)))
        assert set(re.findall(pattern, guide)) == set(REFERENCES)

    def test_the_skill_directory_holds_only_the_served_files_and_the_readme(self):
        """Hatch ships everything under the package, so a stray file here reaches every install."""
        files = {path.relative_to(SKILL_DIR).as_posix() for path in SKILL_DIR.rglob('*')}

        assert files == {'SKILL.md', 'README.md', 'references', *REFERENCES}


class TestListClustersTool:
    """Tests for the list_clusters MCP tool."""

    @pytest.mark.asyncio
    async def test_list_clusters_tool_success(self, mocker):
        """Test successful cluster discovery."""
        mock_discover_clusters = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_clusters'
        )
        mock_discover_clusters.return_value = [
            RedshiftCluster(
                identifier='test-cluster',
                type='provisioned',
                status='available',
                database_name='dev',
                endpoint='test-cluster.abc123.us-east-1.redshift.amazonaws.com',
                port=5439,
                vpc_id='vpc-12345',
                node_type='dc2.large',
                number_of_nodes=2,
                creation_time=datetime(2023, 1, 1),
                master_username='testuser',
                publicly_accessible=False,
                encrypted=True,
                tags={'Environment': 'test'},
            ),
            RedshiftCluster(
                identifier='test-workgroup',
                type='serverless',
                status='AVAILABLE',
                database_name='dev',
                endpoint='test-workgroup.123456.us-east-1.redshift-serverless.amazonaws.com',
                port=5439,
                vpc_id='subnet-12345',
                node_type=None,
                number_of_nodes=None,
                creation_time=datetime(2023, 1, 1),
                master_username=None,
                publicly_accessible=False,
                encrypted=True,
                tags={},
            ),
        ]

        result = await list_clusters_tool(Context())

        # Verify return type and structure
        assert isinstance(result, list)
        assert len(result) == 2
        assert all(isinstance(cluster, RedshiftCluster) for cluster in result)

        # Verify first cluster
        assert result[0].identifier == 'test-cluster'
        assert result[0].type == 'provisioned'
        assert result[0].status == 'available'
        assert result[0].database_name == 'dev'

        # Verify second cluster
        assert result[1].identifier == 'test-workgroup'
        assert result[1].type == 'serverless'
        assert result[1].status == 'AVAILABLE'

    @pytest.mark.asyncio
    async def test_list_clusters_tool_empty(self, mocker):
        """Test when no clusters are found."""
        mock_discover_clusters = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_clusters'
        )
        mock_discover_clusters.return_value = []

        result = await list_clusters_tool(Context())

        # Verify return type
        assert isinstance(result, list)
        assert len(result) == 0

    @pytest.mark.asyncio
    async def test_an_empty_list_is_refused_when_a_half_could_not_be_listed(self, mocker):
        """Nothing in the returned list says a half was skipped, so `[]` read as none exist.

        A caller denied one listing with nothing on the other half was told the account holds no
        Redshift clusters, and went on to report that.
        """

        async def deny_one_half(denied_sink=None, **_kwargs):
            if denied_sink is not None:
                denied_sink.add('serverless')
            return []

        mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_clusters', side_effect=deny_one_half
        )

        with pytest.raises(ToolError) as raised:
            await list_clusters_tool(Context())

        assert 'Listing serverless clusters was denied' in str(raised.value)
        # Names the ambiguity rather than asserting the account holds clusters, which this cannot
        # know: the granted half may be genuinely empty.
        assert (
            'cannot tell an account with no clusters from one whose clusters it may not list'
            in (str(raised.value))
        )

    @pytest.mark.asyncio
    async def test_a_partial_list_with_something_in_it_is_returned(self, mocker):
        """Only an empty list reads as a complete answer, so only an empty one is refused.

        Refused whenever a half was denied, every account with one listing denied lost
        list_clusters entirely - and this tool's contract says a partial list is normal.
        """

        async def deny_one_half(denied_sink=None, **_kwargs):
            if denied_sink is not None:
                denied_sink.add('serverless')
            return [_fake_cluster()]

        mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_clusters', side_effect=deny_one_half
        )

        result = await list_clusters_tool(Context())

        assert [cluster.identifier for cluster in result] == ['test-cluster']

    @pytest.mark.asyncio
    async def test_what_it_lists_is_what_the_next_statement_resolves_against(self, mocker):
        """A refusal from the stored discovery tells the caller to run list_clusters.

        So list_clusters has to replace what is stored: left as it was, a cluster it had just
        shown was refused again with the same advice.
        """
        redshift_client = mocker.Mock()
        redshift_client.get_paginator.return_value.paginate.return_value = [
            {'Clusters': [{'ClusterIdentifier': 'new-cluster', 'ClusterStatus': 'available'}]}
        ]
        serverless_client = mocker.Mock()
        serverless_client.get_paginator.return_value.paginate.return_value = [{'workgroups': []}]
        mocker.patch(
            'awslabs.redshift_mcp_server.redshift.client_manager.redshift_client',
            return_value=redshift_client,
        )
        mocker.patch(
            'awslabs.redshift_mcp_server.redshift.client_manager.redshift_serverless_client',
            return_value=serverless_client,
        )
        # Stored before the cluster existed.
        clusters_module._discovered = (time.monotonic(), [])

        await list_clusters_tool(Context())
        discovered = redshift_client.get_paginator.return_value.paginate.call_count

        assert (await resolve_cluster('new-cluster', 'provisioned')).identifier == 'new-cluster'
        # Answered from what list_clusters stored, not from a discovery of its own.
        assert redshift_client.get_paginator.return_value.paginate.call_count == discovered

    @pytest.mark.asyncio
    async def test_list_clusters_tool_error(self, mocker):
        """Test list_clusters_tool error handling."""
        from unittest.mock import Mock

        mock_ctx = Mock()

        mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_clusters',
            side_effect=Exception('Test error'),
        )

        with pytest.raises(Exception, match='Test error'):
            await list_clusters_tool(mock_ctx)


class TestListToolsForwardTheirArguments:
    """Every other list-tool test mocks discover_* and reads only what came back."""

    @pytest.mark.asyncio
    async def test_each_list_tool_forwards_the_names_it_was_given(self, mocker):
        """Swapped or dropped, a listing answered for another database, schema or table."""
        catalogs = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_catalogs', return_value=[]
        )
        databases = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_databases', return_value=[]
        )
        schemas = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_schemas', return_value=[]
        )
        tables = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_tables', return_value=[]
        )
        columns = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_columns', return_value=[]
        )

        await list_catalogs_tool(Context(), 'c1', 'express', 'analytics')
        await list_databases_tool(Context(), 'c1', 'serverless', 'analytics')
        await list_schemas_tool(Context(), 'c1', 'serverless', 'analytics')
        await list_tables_tool(Context(), 'c1', 'serverless', 'analytics', 'sales')
        await list_columns_tool(Context(), 'c1', 'serverless', 'analytics', 'sales', 'orders')

        catalogs.assert_called_once_with(
            cluster_identifier='c1', database_name='analytics', cluster_type='express'
        )
        databases.assert_called_once_with(
            cluster_identifier='c1',
            database_name='analytics',
            database_catalog_name=None,
            cluster_type='serverless',
        )
        schemas.assert_called_once_with(
            cluster_identifier='c1', schema_database_name='analytics', cluster_type='serverless'
        )
        tables.assert_called_once_with(
            cluster_identifier='c1',
            table_database_name='analytics',
            table_schema_name='sales',
            cluster_type='serverless',
        )
        columns.assert_called_once_with(
            cluster_identifier='c1',
            column_database_name='analytics',
            column_schema_name='sales',
            column_table_name='orders',
            cluster_type='serverless',
        )


class TestListCatalogsTool:
    """Tests for the list_catalogs MCP tool."""

    @pytest.mark.asyncio
    async def test_list_catalogs_tool_success(self, mocker):
        """Test successful catalog discovery."""
        mock_discover_catalogs = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_catalogs'
        )
        mock_discover_catalogs.return_value = [
            RedshiftCatalog(
                catalog_name='my_rms_catalog',
                catalog_type='aws:redshift',
                catalog_id='123456789012:my_rms_catalog',
            ),
            RedshiftCatalog(
                catalog_name='my_bucket@s3tablescatalog',
                catalog_type='my-s3-tables-connection',
                catalog_id='123456789012:my_bucket@s3tablescatalog',
            ),
        ]

        result = await list_catalogs_tool(Context(), 'Express', 'express', 'dev')

        # Verify return type and structure
        assert isinstance(result, list)
        assert len(result) == 2
        assert all(isinstance(catalog, RedshiftCatalog) for catalog in result)

        # Verify catalog properties
        assert result[0].catalog_name == 'my_rms_catalog'
        assert result[0].catalog_type == 'aws:redshift'
        assert result[0].catalog_id == '123456789012:my_rms_catalog'
        assert result[1].catalog_name == 'my_bucket@s3tablescatalog'
        assert result[1].catalog_id == '123456789012:my_bucket@s3tablescatalog'

    @pytest.mark.asyncio
    async def test_list_catalogs_tool_empty(self, mocker):
        """Test when no catalogs are found."""
        mock_discover_catalogs = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_catalogs'
        )
        mock_discover_catalogs.return_value = []

        result = await list_catalogs_tool(Context(), 'Express', 'express', 'dev')

        # Verify return type
        assert isinstance(result, list)
        assert len(result) == 0

    @pytest.mark.asyncio
    async def test_list_catalogs_tool_error(self, mocker):
        """Test list_catalogs_tool error handling."""
        from unittest.mock import Mock

        mock_ctx = Mock()

        mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_catalogs',
            side_effect=Exception('Catalog error'),
        )

        with pytest.raises(Exception, match='Catalog error'):
            await list_catalogs_tool(mock_ctx, 'Express', 'express')


@pytest.mark.parametrize('cluster_type', ['provisioned', 'serverless'])
class TestCatalogListingIsExpressOnly:
    """Provisioned and Serverless refuse SHOW CATALOGS and SHOW DATABASES FROM CATALOG."""

    @pytest.mark.asyncio
    async def test_list_catalogs_refuses_before_any_call(self, mocker, cluster_type):
        """The refusal names the listing that works there, and nothing reaches the cluster."""
        discover = mocker.patch('awslabs.redshift_mcp_server.server.discover_catalogs')

        with pytest.raises(ToolError) as raised:
            await list_catalogs_tool(Context(), 'c1', cluster_type, 'dev')

        assert str(raised.value) == _CATALOGS_EXPRESS_ONLY
        assert 'list_databases' in str(raised.value)
        discover.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_catalog_scoped_database_listing_refuses_before_any_call(
        self, mocker, cluster_type
    ):
        """Only the catalog argument is refused; the target's own listing still runs."""
        discover = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_databases', return_value=[]
        )

        with pytest.raises(ToolError) as raised:
            await list_databases_tool(Context(), 'c1', cluster_type, 'dev', 'my_catalog')

        assert str(raised.value) == _CATALOG_DATABASES_EXPRESS_ONLY
        discover.assert_not_called()

        assert await list_databases_tool(Context(), 'c1', cluster_type, 'dev', None) == []
        discover.assert_called_once_with(
            cluster_identifier='c1',
            database_name='dev',
            database_catalog_name=None,
            cluster_type=cluster_type,
        )


class TestListDatabasesTool:
    """Tests for the list_databases MCP tool."""

    @pytest.mark.asyncio
    async def test_list_databases_tool_success(self, mocker):
        """Test successful database discovery."""
        mock_discover_databases = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_databases'
        )
        mock_discover_databases.return_value = [
            RedshiftDatabase(
                database_name='dev',
                database_owner=100,
                database_type='local',
                database_acl='user=admin',
                parameters='encoding=utf8',
                database_isolation_level='Snapshot Isolation',
            ),
            RedshiftDatabase(
                database_name='test',
                database_owner=101,
                database_type='shared',
                database_acl='user=readonly',
                parameters='encoding=utf8',
                database_isolation_level='Serializable',
            ),
        ]

        result = await list_databases_tool(Context(), 'test-cluster', 'provisioned', 'dev')

        # Verify return type and structure
        assert isinstance(result, list)
        assert len(result) == 2
        assert all(isinstance(db, RedshiftDatabase) for db in result)

        # Verify database properties
        assert result[0].database_name == 'dev'
        assert result[0].database_type == 'local'
        assert result[0].database_owner == 100
        assert result[1].database_name == 'test'
        assert result[1].database_type == 'shared'

    @pytest.mark.asyncio
    async def test_list_databases_tool_empty(self, mocker):
        """Test when no databases are found."""
        mock_discover_databases = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_databases'
        )
        mock_discover_databases.return_value = []

        result = await list_databases_tool(Context(), 'test-cluster', 'provisioned', 'dev')

        # Verify return type
        assert isinstance(result, list)
        assert len(result) == 0

    @pytest.mark.asyncio
    async def test_list_databases_tool_error(self, mocker):
        """Test list_databases_tool error handling."""
        from unittest.mock import Mock

        mock_ctx = Mock()

        mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_databases',
            side_effect=Exception('DB error'),
        )

        with pytest.raises(Exception, match='DB error'):
            await list_databases_tool(mock_ctx, 'test-cluster', 'provisioned')

    @pytest.mark.asyncio
    async def test_list_databases_tool_catalog_scoped(self, mocker):
        """Test the catalog argument reaching discover_databases."""
        mock_discover_databases = mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_databases'
        )
        # Validated from a mapping rather than constructed: pyright reads the positional None
        # defaults of the six older fields as required, so the constructor would need them all.
        mock_discover_databases.return_value = [
            RedshiftDatabase.model_validate(
                {
                    'database_name': 'dev@my_catalog',
                    'database_type': 'shared',
                    'database_id': 'db-1',
                    'catalog_name': 'my_catalog',
                }
            ),
        ]

        result = await list_databases_tool(Context(), 'Express', 'express', 'dev', 'my_catalog')

        # The catalog reaches the discovery function, which is what selects the statement.
        assert mock_discover_databases.call_args.kwargs['database_catalog_name'] == 'my_catalog'

        assert len(result) == 1
        assert result[0].database_name == 'dev@my_catalog'
        assert result[0].database_id == 'db-1'
        assert result[0].catalog_name == 'my_catalog'


class TestListSchemasTool:
    """Tests for the list_schemas MCP tool."""

    @pytest.mark.asyncio
    async def test_list_schemas_tool_success(self, mocker):
        """Test successful schema discovery."""
        mock_discover_schemas = mocker.patch('awslabs.redshift_mcp_server.server.discover_schemas')
        mock_discover_schemas.return_value = [
            RedshiftSchema(
                database_name='dev',
                schema_name='public',
                schema_owner=100,
                schema_type='local',
                schema_acl='user=admin',
                source_database=None,
                schema_option=None,
            ),
            RedshiftSchema(
                database_name='dev',
                schema_name='external_schema',
                schema_owner=100,
                schema_type='external',
                schema_acl='user=admin',
                source_database='s3_source',
                schema_option='IAM_ROLE arn:aws:iam::123456789012:role/RedshiftRole',
            ),
        ]

        result = await list_schemas_tool(Context(), 'test-cluster', 'provisioned', 'dev')

        # Verify return type and structure
        assert isinstance(result, list)
        assert len(result) == 2
        assert all(isinstance(schema, RedshiftSchema) for schema in result)

        # Verify schema properties
        assert result[0].schema_name == 'public'
        assert result[0].schema_type == 'local'
        assert result[0].database_name == 'dev'
        assert result[1].schema_name == 'external_schema'
        assert result[1].schema_type == 'external'

    @pytest.mark.asyncio
    async def test_list_schemas_tool_empty(self, mocker):
        """Test when no schemas are found."""
        mock_discover_schemas = mocker.patch('awslabs.redshift_mcp_server.server.discover_schemas')
        mock_discover_schemas.return_value = []

        result = await list_schemas_tool(Context(), 'test-cluster', 'provisioned', 'dev')

        # Verify return type
        assert isinstance(result, list)
        assert len(result) == 0

    @pytest.mark.asyncio
    async def test_list_schemas_tool_error(self, mocker):
        """Test list_schemas_tool error handling."""
        from unittest.mock import Mock

        mock_ctx = Mock()

        mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_schemas',
            side_effect=Exception('Schema error'),
        )

        with pytest.raises(Exception, match='Schema error'):
            await list_schemas_tool(mock_ctx, 'test-cluster', 'provisioned', 'test-db')


class TestListTablesTool:
    """Tests for the list_tables MCP tool."""

    @pytest.mark.asyncio
    async def test_list_tables_tool_success(self, mocker):
        """Test successful table discovery."""
        mock_discover_tables = mocker.patch('awslabs.redshift_mcp_server.server.discover_tables')
        mock_discover_tables.return_value = [
            RedshiftTable(
                database_name='dev',
                schema_name='public',
                table_name='users',
                table_acl='user=admin',
                table_type='TABLE',
                table_subtype='REGULAR TABLE',
                remarks='User data table',
            ),
            RedshiftTable(
                database_name='dev',
                schema_name='public',
                table_name='user_view',
                table_acl='user=admin',
                table_type='VIEW',
                table_subtype=None,
                remarks='User view',
            ),
        ]

        result = await list_tables_tool(Context(), 'test-cluster', 'provisioned', 'dev', 'public')

        # Verify return type and structure
        assert isinstance(result, list)
        assert len(result) == 2
        assert all(isinstance(table, RedshiftTable) for table in result)

        # Verify table properties
        assert result[0].table_name == 'users'
        assert result[0].table_type == 'TABLE'
        assert result[0].schema_name == 'public'
        assert result[1].table_name == 'user_view'
        assert result[1].table_type == 'VIEW'

    @pytest.mark.asyncio
    async def test_list_tables_tool_empty(self, mocker):
        """Test when no tables are found."""
        mock_discover_tables = mocker.patch('awslabs.redshift_mcp_server.server.discover_tables')
        mock_discover_tables.return_value = []

        result = await list_tables_tool(Context(), 'test-cluster', 'provisioned', 'dev', 'public')

        # Verify return type
        assert isinstance(result, list)
        assert len(result) == 0

    @pytest.mark.asyncio
    async def test_list_tables_tool_error(self, mocker):
        """Test list_tables_tool error handling."""
        from unittest.mock import Mock

        mock_ctx = Mock()

        mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_tables',
            side_effect=Exception('Table error'),
        )

        with pytest.raises(Exception, match='Table error'):
            await list_tables_tool(
                mock_ctx, 'test-cluster', 'provisioned', 'test-db', 'test-schema'
            )


class TestListColumnsTool:
    """Tests for the list_columns MCP tool."""

    @pytest.mark.asyncio
    async def test_list_columns_tool_success(self, mocker):
        """Test successful column discovery."""
        mock_discover_columns = mocker.patch('awslabs.redshift_mcp_server.server.discover_columns')
        mock_discover_columns.return_value = [
            RedshiftColumn(
                database_name='dev',
                schema_name='public',
                table_name='users',
                column_name='id',
                ordinal_position=1,
                column_default=None,
                is_nullable='NO',
                data_type='integer',
                character_maximum_length=None,
                numeric_precision=None,
                numeric_scale=None,
                remarks='Primary key',
            ),
            RedshiftColumn(
                database_name='dev',
                schema_name='public',
                table_name='users',
                column_name='name',
                ordinal_position=2,
                column_default=None,
                is_nullable='YES',
                data_type='varchar',
                character_maximum_length=255,
                numeric_precision=None,
                numeric_scale=None,
                remarks='User name',
            ),
        ]

        result = await list_columns_tool(
            Context(), 'test-cluster', 'provisioned', 'dev', 'public', 'users'
        )

        # Verify return type and structure
        assert isinstance(result, list)
        assert len(result) == 2
        assert all(isinstance(column, RedshiftColumn) for column in result)

        # Verify column properties
        assert result[0].column_name == 'id'
        assert result[0].data_type == 'integer'
        assert result[0].is_nullable == 'NO'
        assert result[0].ordinal_position == 1
        assert result[1].column_name == 'name'
        assert result[1].data_type == 'varchar'
        assert result[1].character_maximum_length == 255

    @pytest.mark.asyncio
    async def test_list_columns_tool_empty(self, mocker):
        """Test when no columns are found."""
        mock_discover_columns = mocker.patch('awslabs.redshift_mcp_server.server.discover_columns')
        mock_discover_columns.return_value = []

        result = await list_columns_tool(
            Context(), 'test-cluster', 'provisioned', 'dev', 'public', 'users'
        )

        # Verify return type
        assert isinstance(result, list)
        assert len(result) == 0

    @pytest.mark.asyncio
    async def test_list_columns_tool_error(self, mocker):
        """Test list_columns_tool error handling."""
        from unittest.mock import Mock

        mock_ctx = Mock()

        mocker.patch(
            'awslabs.redshift_mcp_server.server.discover_columns',
            side_effect=Exception('Column error'),
        )

        with pytest.raises(Exception, match='Column error'):
            await list_columns_tool(
                mock_ctx, 'test-cluster', 'provisioned', 'test-db', 'test-schema', 'test-table'
            )


class TestExecuteQueryTool:
    """Tests for the execute_query MCP tool."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize('parameter', ['commit_transaction', 'rollback_transaction'])
    async def test_the_closer_asked_for_is_the_one_forwarded(self, mocker, parameter):
        """Swapped, a commit rolled back and reported success, and a rollback committed.

        Every other forwarding test passes both as None, which cannot tell them apart.
        """
        mocker.patch('awslabs.redshift_mcp_server.server.ACCESS_MODE', ACCESS_MODE_READ_WRITE)
        forwarded = mocker.patch(
            'awslabs.redshift_mcp_server.server.execute_query',
            return_value={'columns': [], 'rows': [], 'row_count': 0, 'query_id': 'q'},
        )

        await execute_query_tool(
            Context(),
            ConfirmWrite(confirmed=True),
            cluster_identifier='test-cluster',
            cluster_type='provisioned',
            database_name='dev',
            sql=None,
            commit_transaction='load' if parameter == 'commit_transaction' else None,
            rollback_transaction='load' if parameter == 'rollback_transaction' else None,
        )

        assert forwarded.call_args.kwargs[parameter] == 'load'
        other = ({'commit_transaction', 'rollback_transaction'} - {parameter}).pop()
        assert forwarded.call_args.kwargs[other] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('database_name', 'runs_in'),
        [
            pytest.param('awsdatacatalog', 'dev', id='glue-runs-in-dev'),
            pytest.param(
                'mybucket@s3tablescatalog', 'mybucket@s3tablescatalog', id='external-database'
            ),
        ],
    )
    async def test_an_express_statement_is_forwarded_against_the_database_it_runs_in(
        self, mocker, database_name, runs_in
    ):
        """The forwarded database keys and caps the transaction, and reaches the Data API."""
        forwarded = mocker.patch(
            'awslabs.redshift_mcp_server.server.execute_query',
            return_value={'columns': [], 'rows': [], 'row_count': 0, 'query_id': 'q'},
        )

        await execute_query_tool(
            Context(),
            ConfirmWrite(confirmed=True),
            cluster_identifier='Express',
            cluster_type='express',
            database_name=database_name,
            sql=None,
            begin_transaction='load',
        )

        assert forwarded.call_args.kwargs['database_name'] == runs_in
        assert forwarded.call_args.kwargs['pass_external_database'] is True

    @pytest.mark.asyncio
    async def test_an_express_transaction_is_keyed_capped_and_sent_per_the_database_it_runs_in(
        self, mocker
    ):
        """Through the tool and the layers under it, one database decides all three.

        With a cap of one, a second transaction on the same external database is refused before
        anything is sent, while one given a name without `@` runs in `dev`, a target of its own.
        """
        manager = NamedTransactionManager(max_open_per_target=1)
        mocker.patch('awslabs.redshift_mcp_server.redshift.transaction_manager', manager)
        mocker.patch('awslabs.redshift_mcp_server.server.ACCESS_MODE', ACCESS_MODE_READ_ONLY)
        client = mocker.Mock()
        client.batch_execute_statement.side_effect = [
            {'Id': 'batch-id', 'Status': 'FINISHED', 'SessionId': 'session-1'},
            {'Id': 'batch-id', 'Status': 'FINISHED', 'SessionId': 'session-2'},
            AssertionError('submitted more often than scripted'),
        ]
        client.describe_statement.side_effect = [
            _fake_batch(['FINISHED', 'FINISHED'], session_id='session-1'),
            _fake_batch(['FINISHED', 'FINISHED'], session_id='session-2'),
            AssertionError('described more often than scripted'),
        ]
        mocker.patch(
            'awslabs.redshift_mcp_server.redshift.client_manager.redshift_data_client',
            return_value=client,
        )

        async def begin(database_name, name):
            return await execute_query_tool(
                Context(),
                ConfirmWrite(confirmed=True),
                cluster_identifier='Express',
                cluster_type='express',
                database_name=database_name,
                sql=None,
                begin_transaction=name,
                in_transaction=None,
                commit_transaction=None,
                rollback_transaction=None,
            )

        await begin('mybucket@s3tablescatalog', 'one')
        with pytest.raises(ToolError, match='Too many open transactions'):
            await begin('mybucket@s3tablescatalog', 'two')
        await begin('awsdatacatalog', 'three')

        express = ClusterKey('Express', 'express')
        assert manager.find(express, 'mybucket@s3tablescatalog', 'one') is not None
        assert manager.find(express, 'dev', 'three') is not None
        requests = [call.kwargs for call in client.batch_execute_statement.call_args_list]
        assert [request['Database'] for request in requests] == [
            'mybucket@s3tablescatalog',
            'dev',
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('identifier', 'cluster_type', 'target_key'),
        [
            pytest.param('test-cluster', 'provisioned', 'ClusterIdentifier', id='provisioned'),
            pytest.param('test-workgroup', 'serverless', 'WorkgroupName', id='serverless'),
        ],
    )
    async def test_a_provisioned_or_serverless_statement_runs_in_the_database_passed(
        self, mocker, identifier, cluster_type, target_key
    ):
        """Only Express runs a name without `@` in `dev`; the other two get the name passed.

        Passed the database the Express tests pass, and read off the request the Data API
        receives, so a `dev` substituted at any layer from the tool down fails here.
        """
        mocker.patch(
            'awslabs.redshift_mcp_server.clusters.discover_clusters',
            return_value=[_fake_cluster(identifier=identifier, type=cluster_type)],
        )
        client = mocker.Mock()
        client.batch_execute_statement.return_value = {'Id': 'batch-id', 'Status': 'FINISHED'}
        client.describe_statement.return_value = _fake_batch(['FINISHED'] * 4)
        mocker.patch(
            'awslabs.redshift_mcp_server.redshift.client_manager.redshift_data_client',
            return_value=client,
        )

        await execute_query_tool(
            Context(),
            ConfirmWrite(confirmed=True),
            cluster_identifier=identifier,
            cluster_type=cluster_type,
            database_name='awsdatacatalog',
            sql='SELECT 1',
            begin_transaction=None,
            in_transaction=None,
            commit_transaction=None,
            rollback_transaction=None,
        )

        (request,) = [call.kwargs for call in client.batch_execute_statement.call_args_list]
        assert request['Database'] == 'awsdatacatalog'
        assert request[target_key] == identifier

    @pytest.mark.asyncio
    async def test_execute_query_tool_success(self, mocker):
        """Test successful query execution."""
        mock_execute_query = mocker.patch('awslabs.redshift_mcp_server.server.execute_query')
        mock_execute_query.return_value = {
            'columns': ['id', 'name', 'age', 'active', 'score'],
            'rows': [
                [1, 'Sergey', 54, True, 95.5],
                [2, 'Max', 42, False, None],
            ],
            'row_count': 2,
            'query_id': 'query-123',
        }

        result = await execute_query_tool(
            Context(),
            ConfirmWrite(confirmed=True),
            cluster_identifier='test-cluster',
            cluster_type='provisioned',
            database_name='dev',
            sql='SELECT id, name, age, active, score FROM users LIMIT 2',
        )

        # Verify return type and structure
        assert isinstance(result, QueryResult)

        # Verify query result properties
        assert result.columns == ['id', 'name', 'age', 'active', 'score']
        assert len(result.rows) == 2
        assert result.rows[0] == [1, 'Sergey', 54, True, 95.5]
        assert result.rows[1] == [2, 'Max', 42, False, None]
        assert result.row_count == 2
        assert result.query_id == 'query-123'

    @pytest.mark.parametrize(
        ('access_mode', 'allow_writes'),
        [(ACCESS_MODE_READ_ONLY, False), (ACCESS_MODE_READ_WRITE, True)],
    )
    @pytest.mark.asyncio
    async def test_execute_query_tool_forwards_configured_mode(
        self, mocker, access_mode, allow_writes
    ):
        """The tool translates the server's configured mode into the execute_query flag."""
        mocker.patch('awslabs.redshift_mcp_server.server.ACCESS_MODE', access_mode)
        mock_execute_query = mocker.patch('awslabs.redshift_mcp_server.server.execute_query')
        mock_execute_query.return_value = {
            'columns': ['id'],
            'rows': [[1]],
            'row_count': 1,
            'query_id': 'query-123',
        }

        # Serverless, so a body that dropped the caller's type for a default could not pass.
        await execute_query_tool(
            Context(),
            ConfirmWrite(confirmed=True),
            cluster_identifier='test-cluster',
            cluster_type='serverless',
            database_name='dev',
            sql='SELECT 1 AS id',
        )

        mock_execute_query.assert_called_once_with(
            cluster_identifier='test-cluster',
            database_name='dev',
            sql='SELECT 1 AS id',
            enforce_read_only=not allow_writes,
            begin_transaction=None,
            in_transaction=None,
            commit_transaction=None,
            rollback_transaction=None,
            cluster_type='serverless',
            pass_external_database=True,
        )

    @pytest.mark.asyncio
    async def test_accepted_but_unconfirmed_statement_is_not_executed(self, mocker):
        """An accepted prompt answered `confirmed: false` stops the statement.

        Decline and cancel never reach here: the framework aborts the call at the
        resolver, so this covers only the accepted-but-refused path.
        """
        from unittest.mock import Mock

        mock_execute_query = mocker.patch('awslabs.redshift_mcp_server.server.execute_query')
        mock_ctx = Mock()

        with pytest.raises(ToolError, match='not confirmed'):
            await execute_query_tool(
                mock_ctx,
                ConfirmWrite(confirmed=False),
                cluster_identifier='test-cluster',
                cluster_type='provisioned',
                database_name='dev',
                sql='DELETE FROM t',
            )

        mock_execute_query.assert_not_called()

    @pytest.mark.asyncio
    async def test_execute_query_tool_empty_results(self, mocker):
        """Test query execution with no results."""
        mock_execute_query = mocker.patch('awslabs.redshift_mcp_server.server.execute_query')
        mock_execute_query.return_value = {
            'columns': ['count'],
            'rows': [],
            'row_count': 0,
            'query_id': 'query-456',
        }

        result = await execute_query_tool(
            Context(),
            ConfirmWrite(confirmed=True),
            cluster_identifier='test-workgroup',
            cluster_type='serverless',
            database_name='test_db',
            sql='SELECT COUNT(*) FROM empty_table',
        )

        # Verify return type and structure
        assert isinstance(result, QueryResult)

        # Verify empty result properties
        assert result.columns == ['count']
        assert len(result.rows) == 0
        assert result.row_count == 0
        assert result.query_id == 'query-456'

    @pytest.mark.asyncio
    async def test_execute_query_tool_error(self, mocker):
        """Test execute_query_tool error handling."""
        from unittest.mock import Mock

        mock_ctx = Mock()

        mocker.patch(
            'awslabs.redshift_mcp_server.server.execute_query',
            side_effect=Exception('Query error'),
        )

        with pytest.raises(Exception, match='Query error'):
            await execute_query_tool(
                mock_ctx,
                ConfirmWrite(confirmed=True),
                'test-cluster',
                'provisioned',
                'test-db',
                'SELECT 1',
            )


class TestReviewClusterTool:
    """Tests for the review_cluster MCP tool."""

    def _make_review_result(self, findings=None):
        """Helper to build a ReviewResult with sensible defaults."""
        return ReviewResult(
            signals_evaluated=13,
            findings=findings or [],
            recommendations=[
                ReviewRecommendation(
                    id='REC_017',
                    text='## For additional scalability, enable short query acceleration\n\n...',
                    triggered_by_signals=['WLMConfig'],
                ),
            ]
            if findings
            else [],
            queries_executed=['NodeDetails', 'WLMConfig'],
        )

    def _make_mock_ctx(self, mocker):
        """Build a mock Context."""
        mock_ctx = mocker.Mock(spec=Context)
        mock_ctx.request_context = mocker.Mock()
        return mock_ctx

    @pytest.mark.asyncio
    async def test_review_cluster_success(self, mocker):
        """Test review_cluster returns a ReviewResult on success."""
        findings = [
            ReviewFinding(
                signal_name='HighSQAEligibility',
                section='WLMConfig',
                affected_row_count=3,
                unit='queues',
                recommendation_ids=['REC_017'],
            ),
        ]
        expected = self._make_review_result(findings=findings)

        mock_pipeline = mocker.patch(
            'awslabs.redshift_mcp_server.server.review_cluster',
            return_value=expected,
        )
        mock_ctx = self._make_mock_ctx(mocker)

        result = await review_cluster_tool(
            ctx=mock_ctx,
            cluster_identifier='test-cluster',
            database_name='dev',
            cluster_type='serverless',
        )

        assert isinstance(result, ReviewResult)
        assert result.signals_evaluated == 13
        assert len(result.findings) == 1
        assert result.findings[0].signal_name == 'HighSQAEligibility'
        assert result.findings[0].affected_row_count == 3
        assert len(result.recommendations) == 1
        assert result.recommendations[0].id == 'REC_017'

        mock_pipeline.assert_called_once()
        call_kwargs = mock_pipeline.call_args.kwargs
        assert call_kwargs['cluster_identifier'] == 'test-cluster'
        assert call_kwargs['database_name'] == 'dev'
        assert call_kwargs['cluster_type'] == 'serverless'

    @pytest.mark.asyncio
    async def test_review_cluster_empty_results(self, mocker):
        """Test review_cluster with no findings returns a clean response."""
        expected = self._make_review_result(findings=[])

        mocker.patch(
            'awslabs.redshift_mcp_server.server.review_cluster',
            return_value=expected,
        )
        mock_ctx = self._make_mock_ctx(mocker)

        result = await review_cluster_tool(
            ctx=mock_ctx,
            cluster_identifier='test-cluster',
            cluster_type='provisioned',
            database_name='dev',
        )

        assert isinstance(result, ReviewResult)
        assert result.findings == []
        assert result.recommendations == []
        assert result.signals_evaluated == 13

    @pytest.mark.asyncio
    async def test_review_cluster_error(self, mocker):
        """Test review_cluster propagates pipeline errors."""
        mocker.patch(
            'awslabs.redshift_mcp_server.server.review_cluster',
            side_effect=Exception('Data API timeout'),
        )
        mock_ctx = self._make_mock_ctx(mocker)

        with pytest.raises(Exception, match='Data API timeout'):
            await review_cluster_tool(
                ctx=mock_ctx,
                cluster_identifier='test-cluster',
                cluster_type='provisioned',
                database_name='dev',
            )


class TestAnticipatedFailuresReachTheModel:
    """Regression cover for GH #4603: anticipated failures keep their text."""

    @pytest.mark.asyncio
    async def test_tool_error_keeps_its_message_and_bare_exception_does_not(self):
        """Pin the SDK contract this server's exception choice depends on.

        The SDK classifies a tool failure by its exception type: `ToolError` is
        anticipated and its message reaches the model, anything else is a crash whose
        text is withheld. Every failure the caller can act on is therefore raised as
        `ToolError`. If a future SDK release changes that split, this test fails and
        names the reason rather than leaving the server quietly opaque again.
        """
        message = 'Statement failed: ERROR: column "error" does not exist'
        scratch = MCPServer('test-anticipated-failures')

        @scratch.tool(name='anticipated')
        async def anticipated() -> str:
            """Fails the way this server's tools fail."""
            raise ToolError(message)

        @scratch.tool(name='crash')
        async def crash() -> str:
            """Fails with a bare exception, as this server used to."""
            raise Exception(message)

        with pytest.raises(ToolError) as anticipated_failure:
            await scratch.call_tool('anticipated', {})
        assert message in str(anticipated_failure.value)
        assert not isinstance(anticipated_failure.value, UnexpectedToolError)

        with pytest.raises(UnexpectedToolError) as crash_failure:
            await scratch.call_tool('crash', {})
        assert message not in str(crash_failure.value)

    @pytest.mark.asyncio
    async def test_aws_reported_failures_keep_their_message(self):
        """An AWS error reaches the caller; a defect in this server does not.

        Found end to end against a paused cluster: the Data API refused the submission with
        `Redshift endpoint is not available`, the server logged exactly that, and the caller
        got a bare "Error executing tool execute_query" with nothing to act on. Every
        infrastructure condition failed the same way, because a `ClientError` was re-raised
        as itself and the SDK withholds the text of anything that is not a `ToolError`.
        """
        denied = ClientError(
            {
                'Error': {
                    'Code': 'ValidationException',
                    'Message': 'Redshift endpoint is not available.',
                }
            },
            'BatchExecuteStatement',
        )

        with pytest.raises(ToolError) as reported:
            _tool_failed('execute_query_tool', denied)
        assert 'Redshift endpoint is not available.' in str(reported.value)
        assert not isinstance(reported.value, UnexpectedToolError)

        # The SDK refusing to make the call at all names something the operator must fix, and
        # reaches them as a bare 'Error executing tool ...' unless it is wrapped.
        misconfigured = NoRegionError()
        with pytest.raises(ToolError) as reported:
            _tool_failed('list_clusters_tool', misconfigured)
        assert 'You must specify a region' in str(reported.value)
        assert not isinstance(reported.value, UnexpectedToolError)

        # A bug here tells the caller nothing, so it stays a crash rather than becoming advice.
        defect = KeyError('Records')
        with pytest.raises(KeyError):
            _tool_failed('execute_query_tool', defect)


class TestToolFailedDoesNotRetainTheFailingFrame:
    """Regression cover for GH #5374: a failure must not keep the frames that raised it."""

    def _alive_after(self, fail, expected):
        """Whether an object from the failing frame is still alive after `_tool_failed`.

        The exception is dropped before the check, so a live weakref means a cycle kept the
        traceback, not that the test still holds the error. GC is off so only refcounting
        can free it.
        """

        class Marker:
            pass

        def failing_frame():
            held = Marker()
            alive = weakref.ref(held)
            try:
                try:
                    fail()
                except Exception as error:
                    _tool_failed('execute_query_tool', error)
            except expected:
                pass
            return alive

        was_enabled = gc.isenabled()
        gc.disable()
        try:
            return failing_frame()() is not None
        finally:
            if was_enabled:
                gc.enable()

    @pytest.mark.asyncio
    async def test_a_result_refused_by_read_result_is_freed_without_a_collection(self, mocker):
        """`raise error` left `_tool_failed`'s `error` pointing at the exception it raised.

        The traceback then held that frame, the frame held the exception, and every earlier
        frame stayed alive with it, including `_read_result` and the page it had parsed.
        Reference counting never broke that cycle.
        """
        mocker.patch.object(redshift_module, 'max_result_rows', return_value=1)
        client = mocker.Mock()
        client.get_statement_result.return_value = {
            'ColumnMetadata': [{'name': 'n'}],
            'Records': [[{'longValue': 1}], [{'longValue': 2}]],
            'TotalNumRows': 2,
        }
        mocker.patch(
            'awslabs.redshift_mcp_server.redshift.client_manager.redshift_data_client',
            return_value=client,
        )

        class Marker:
            pass

        async def failing_frame():
            held = Marker()
            alive = weakref.ref(held)
            try:
                try:
                    await redshift_module._read_result('stmt-id')
                except ToolError as error:
                    _tool_failed('execute_query_tool', error)
            except ToolError:
                pass
            return alive

        was_enabled = gc.isenabled()
        gc.disable()
        try:
            alive = await failing_frame()
            assert alive() is None
        finally:
            if was_enabled:
                gc.enable()

    def test_a_client_error_is_freed_without_a_collection(self):
        """Wrapping a `ClientError` still has to drop `_tool_failed`'s hold on it."""

        def fail():
            raise ClientError(
                {
                    'Error': {
                        'Code': 'ValidationException',
                        'Message': 'endpoint is not available',
                    }
                },
                'BatchExecuteStatement',
            )

        assert not self._alive_after(fail, ToolError)

    def test_a_botocore_error_is_freed_without_a_collection(self):
        """The same wrap covers a `BotoCoreError`, whose text the operator has to read."""

        def fail():
            raise NoRegionError()

        assert not self._alive_after(fail, ToolError)


class TestLogLevelNeverStopsTheServerStarting:
    """It is read at import, so anything loguru refuses takes the server down with it."""

    @pytest.mark.parametrize('raw', ['', 'verbose', 'TRACE_ALL', '7'], ids=lambda v: repr(v))
    def test_a_level_loguru_refuses_falls_back(self, raw, monkeypatch):
        """The empty string an MCP config template leaves behind is the likely one.

        Loguru answers `ValueError: Level '' does not exist`, and this is read at import, so
        without the fallback the operator gets a traceback and no tools.
        """
        monkeypatch.setenv('LOG_LEVEL', raw)

        assert _resolve_log_level() == LOG_LEVEL_DEFAULT

    @pytest.mark.parametrize('raw', ['DEBUG', 'debug', ' info ', 'Error'])
    def test_a_level_loguru_knows_is_honoured_whatever_its_casing(self, raw, monkeypatch):
        """Stripped and upper-cased, so the operator's intent is not lost to formatting."""
        monkeypatch.setenv('LOG_LEVEL', raw)

        assert _resolve_log_level() == raw.strip().upper()

    def test_the_undocumented_variable_still_works(self, monkeypatch):
        """Kept so configurations written against the earlier name keep their level."""
        monkeypatch.delenv('LOG_LEVEL', raising=False)
        monkeypatch.setenv('FASTMCP_LOG_LEVEL', 'ERROR')

        assert _resolve_log_level() == 'ERROR'

    def test_neither_set_uses_the_default(self, monkeypatch):
        """The common case: an operator who never named a level."""
        monkeypatch.delenv('LOG_LEVEL', raising=False)
        monkeypatch.delenv('FASTMCP_LOG_LEVEL', raising=False)

        assert _resolve_log_level() == LOG_LEVEL_DEFAULT


class TestLogFileNeverStopsTheServerStarting:
    """Read at import too, and a path loguru cannot open takes the server down with it."""

    def test_empty_reads_as_unset(self, monkeypatch):
        """Loguru resolves `''` to the working directory and answers IsADirectoryError.

        Read at import, so the operator got a traceback, no tools, and an error naming a directory
        they never configured. An empty value is what an MCP config template leaves behind, and the
        README documents this variable as logging to stderr when not specified.
        """
        monkeypatch.setenv('LOG_FILE', '')

        assert _resolve_log_file() is sys.stderr

    def test_a_named_file_is_honoured(self, monkeypatch):
        """Which is the point of the variable."""
        monkeypatch.setenv('LOG_FILE', '/tmp/redshift-mcp.log')

        assert _resolve_log_file() == '/tmp/redshift-mcp.log'

    def test_unset_logs_to_stderr(self, monkeypatch):
        """The documented default."""
        monkeypatch.delenv('LOG_FILE', raising=False)

        assert _resolve_log_file() is sys.stderr

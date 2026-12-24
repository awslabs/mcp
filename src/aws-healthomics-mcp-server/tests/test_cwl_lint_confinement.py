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

"""Tests that CWL lint cannot read local files outside its temporary folder.

CWL documents can pull in other files with ``$include``, ``$import``, ``$mixin``,
``run:`` and ``$schemas``. In every mode cwltool runs with a fetcher that loads
only the submitted files in the lint temp folder and refuses every URL. These
tests run the real cwltool in a subprocess, as the tools do, against dummy
canary files. Single-file WDL lint gets its own temp folder too.
"""

import ctypes
import json
import os
import pytest
import socket
import sys
import tempfile
import threading
import uuid
from awslabs.aws_healthomics_mcp_server import cwl_confined_lint, wdl_confined_lint
from awslabs.aws_healthomics_mcp_server.tools import workflow_linting
from pathlib import Path
from unittest.mock import AsyncMock


MARK = 'HOMICS-CWL-CANARY-7Q2Z'  # dummy marker, not a secret
TOOL = 'cwlVersion: v1.2\nclass: CommandLineTool\nbaseCommand: echo\ninputs: []\noutputs: []\n'


def _workflow_with_step(run_value: str) -> str:
    return (
        'cwlVersion: v1.2\nclass: Workflow\ninputs: []\noutputs: []\nsteps:\n'
        f'  s1:\n    run: {run_value}\n    in: []\n    out: []\n'
    )


@pytest.fixture
def outside(tmp_path):
    """Canary files outside any lint temp folder; each echoes MARK if cwltool reads it."""
    folder = tmp_path / 'outside'
    folder.mkdir()
    (folder / 'fake_credentials').write_text(f'[default]\nmarker = {MARK}\n')
    (folder / 'hint.yml').write_text(f'class: {MARK}\n')
    (folder / 'mixin.yml').write_text(f'baseCommand: echo\n{MARK}: x\n')
    (folder / 'tool.cwl').write_text(TOOL + f'{MARK}: x\n')
    (folder / 'schema.ttl').write_text(f'@prefix x: <http://example.com/{MARK}#> .\n')
    return folder


def _document(form: str, ref: str) -> str:
    if form == '$include':
        return TOOL + f'hints:\n  - class: {{$include: "{ref}"}}\n'
    if form == '$import':
        return TOOL + f'hints:\n  - {{$import: "{ref}"}}\n'
    if form == '$mixin':
        return _workflow_with_step(
            f'\n      $mixin: "{ref}"\n      class: CommandLineTool\n'
            '      inputs: []\n      outputs: []'
        )
    if form == 'run':
        return _workflow_with_step(f'"{ref}"')
    if form == '$schemas':
        return TOOL + f'$schemas: ["{ref}"]\n'
    raise AssertionError(form)


_TARGET = {
    '$include': 'fake_credentials',
    '$import': 'hint.yml',
    '$mixin': 'mixin.yml',
    'run': 'tool.cwl',
    '$schemas': 'schema.ttl',
}


def _reference(kind: str, target: Path) -> str:
    """Name ``target`` as an absolute path, a file:// URI, or ../ from the lint folder."""
    if kind == 'absolute':
        return str(target)
    if kind == 'file_uri':
        return target.as_uri()
    # The lint file sits one folder below the resolved temp root.
    return '../' + os.path.relpath(target, os.path.realpath(tempfile.gettempdir()))


async def _lint(tool: str, text: str):
    if tool == 'definition':
        return await workflow_linting.lint_workflow_definition(
            ctx=AsyncMock(), workflow_content=text, workflow_format='cwl', filename=None
        )
    return await workflow_linting.lint_workflow_bundle(
        ctx=AsyncMock(),
        workflow_files={'main.cwl': text},
        workflow_format='cwl',
        main_workflow_file='main.cwl',
    )


def _refused(result) -> bool:
    raw = result['raw_output']
    return cwl_confined_lint.REFUSED_MESSAGE in raw or 'undefined reference to' in raw


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', ['definition', 'bundle'])
@pytest.mark.parametrize('form', [form for form in _TARGET if form != '$schemas'])
async def test_reference_forms_refused(outside, tool, form):
    """Every reference form, named by absolute path, is refused by both lint tools."""
    text = _document(form, _reference('absolute', outside / _TARGET[form]))
    result = await _lint(tool, text)
    assert result['status'] == 'success', result
    assert MARK not in json.dumps(result)
    assert _refused(result), result['raw_output'][-400:]


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', ['definition', 'bundle'])
async def test_schemas_are_skipped(outside, tool):
    """--skip-schemas: a $schemas document is not loaded, and lint still runs."""
    text = _document('$schemas', _reference('absolute', outside / 'schema.ttl'))
    result = await _lint(tool, text)
    assert MARK not in json.dumps(result)
    assert 'is valid CWL' in result['raw_output'], result['raw_output'][-400:]


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', ['definition', 'bundle'])
@pytest.mark.parametrize('kind', ['file_uri', 'dotdot'])
@pytest.mark.parametrize('form', ['$include', 'run'])
async def test_file_uri_and_dotdot_refused(outside, tool, kind, form):
    """file:// URIs and ../ paths out of the lint folder are refused too."""
    text = _document(form, _reference(kind, outside / _TARGET[form]))
    result = await _lint(tool, text)
    assert MARK not in json.dumps(result)
    assert _refused(result), result['raw_output'][-400:]


@pytest.mark.parametrize('kind', ['absolute', 'dotdot'])
def test_plain_cwltool_reads_the_reference(outside, kind):
    """Without the confined fetcher cwltool reads the canary (shows the probe is real)."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        root = Path(tmp_dir).resolve()
        doc = root / 'workflow.cwl'
        doc.write_text(_document('$include', _reference(kind, outside / 'fake_credentials')))
        result = workflow_linting._run_linter_module('cwltool', ['--validate', str(doc)])
    assert MARK in result.stdout + result.stderr


class _CountingListener:
    """A TCP listener on 127.0.0.1 that only counts the connections it accepts."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(16)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.connections = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            self.connections += 1
            conn.close()

    def close(self):
        self._stop.set()
        self._thread.join(timeout=2)
        self.sock.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', ['definition', 'bundle'])
@pytest.mark.parametrize('form', ['run', '$import', '$include', '$mixin'])
async def test_url_references_make_no_connection(tool, form):
    """URL references are refused before any request: the listener sees no connection."""
    listener = _CountingListener()
    token = uuid.uuid4().hex
    try:
        url = f'http://127.0.0.1:{listener.port}/{token}.cwl'
        result = await _lint(tool, _document(form, url))
    finally:
        listener.close()
    assert listener.connections == 0
    assert _refused(result), result['raw_output'][-400:]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'url',
    [
        'https://127.0.0.1:9/x.cwl',
        'ftp://127.0.0.1/x.cwl',
        'data:text/plain,class:x',
        'file://otherhost/x.cwl',
    ],
)
async def test_other_schemes_are_refused(url):
    """Every scheme other than a local file: URL inside the lint folder is refused."""
    result = await _lint('definition', _document('run', url))
    assert _refused(result), result['raw_output'][-400:]
    assert 'is valid CWL' not in result['raw_output']


@pytest.mark.asyncio
@pytest.mark.parametrize('columns', ['40', '80'])
async def test_refusal_text_does_not_depend_on_columns(monkeypatch, columns):
    """COLUMNS in the server's os.environ does not change the lint text.

    A narrower width used to split "undefined reference to" across lines.
    """
    monkeypatch.setenv('COLUMNS', columns)
    result = await _lint('definition', _document('run', 'https://127.0.0.1:9/x.cwl'))
    assert 'undefined reference to' in result['raw_output'], result['raw_output'][-400:]


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == 'win32', reason='C-level setenv')
async def test_refusal_text_ignores_c_environment_columns():
    """Readline writes COLUMNS to the C environment only; os.environ never shows it."""
    libc = ctypes.CDLL(None)
    libc.setenv(b'COLUMNS', b'40', 1)
    try:
        result = await _lint('definition', _document('run', 'https://127.0.0.1:9/x.cwl'))
    finally:
        if 'COLUMNS' in os.environ:
            os.environ['COLUMNS'] = os.environ['COLUMNS']  # re-sync C env
        else:
            libc.unsetenv(b'COLUMNS')
    assert 'undefined reference to' in result['raw_output'], result['raw_output'][-400:]


@pytest.mark.asyncio
async def test_references_inside_the_bundle_still_work():
    """A run: reference between files of the same bundle still validates."""
    result = await workflow_linting.lint_workflow_bundle(
        ctx=AsyncMock(),
        workflow_files={
            'main.cwl': _workflow_with_step('tools/inner.cwl'),
            'tools/inner.cwl': TOOL,
            'tools/hint.yml': 'class: ResourceRequirement\ncoresMin: 1\n',
            'tools/with_import.cwl': TOOL + 'hints:\n  - {$import: hint.yml}\n',
        },
        workflow_format='cwl',
        main_workflow_file='main.cwl',
    )
    assert 'is valid CWL' in result['raw_output'], result['raw_output'][-400:]
    plain = await _lint('definition', TOOL)
    assert 'is valid CWL' in plain['raw_output'], plain['raw_output'][-400:]


# ---------------------------------------------------------------------------
# The confined fetcher itself (in-process, no cwltool run)
# ---------------------------------------------------------------------------


def test_fetcher_refuses_outside_file_urls_without_reading(tmp_path, outside, monkeypatch):
    """fetch_text refuses outside file: URLs before opening; check_exists says False."""
    from schema_salad.exceptions import ValidationException

    root = tmp_path / 'root'
    root.mkdir()
    (root / 'inner.yml').write_text('ok: 1\n')
    (root / 'link.yml').symlink_to(outside / 'hint.yml')
    fetcher = cwl_confined_lint.make_fetcher_class(os.path.realpath(root))({}, None)
    assert fetcher.fetch_text((root / 'inner.yml').as_uri()) == 'ok: 1\n'
    assert fetcher.check_exists((root / 'inner.yml').as_uri())

    def no_open(*_args, **_kwargs):
        raise AssertionError('opened an outside file')

    monkeypatch.setattr('builtins.open', no_open)
    for url in (
        (outside / 'hint.yml').as_uri(),
        (root / 'link.yml').as_uri(),
        (root / '..' / 'outside' / 'hint.yml').as_uri(),
        # Percent-encoded "..", decoded the way DefaultFetcher decodes it.
        root.as_uri() + '/%2e%2e/outside/hint.yml',
        root.as_uri() + '/%2E%2E/outside/hint.yml',
        root.as_uri() + '/..%2foutside/hint.yml',
        'file://otherhost' + str(outside / 'hint.yml'),
        'file://otherhost' + str(root / 'inner.yml'),
        'http://127.0.0.1:9/x.cwl',
        'https://example.com/x.cwl',
        'ftp://example.com/x.cwl',
    ):
        with pytest.raises(ValidationException) as excinfo:
            fetcher.fetch_text(url)
        # Fixed text that names the class of reference, never the reference.
        assert str(excinfo.value) == cwl_confined_lint.REFUSED_MESSAGE
        assert not fetcher.check_exists(url)


def test_fetcher_serves_cached_text(tmp_path):
    """Cached schema text (cwltool's bundled schemas) is still served from the cache."""
    from schema_salad.fetcher import DefaultFetcher
    from schema_salad.utils import CacheType

    cache: CacheType = {'file:///elsewhere/cached.yml': 'cached: 1\n'}
    cls = cwl_confined_lint.make_fetcher_class(str(tmp_path))
    assert issubclass(cls, DefaultFetcher)
    fetcher = cls(cache, None)
    assert fetcher.fetch_text('file:///elsewhere/cached.yml') == 'cached: 1\n'
    assert fetcher.check_exists('file:///elsewhere/cached.yml')


def test_fetcher_checks_four_slash_file_urls_as_opened(tmp_path, outside):
    """A file://// URL is checked as the absolute path DefaultFetcher opens for it."""
    from schema_salad.exceptions import ValidationException
    from schema_salad.fetcher import DefaultFetcher

    root = tmp_path / 'root'
    root.mkdir()
    (root / 'inner.yml').write_text('ok: 1\n')
    fetcher = cwl_confined_lint.make_fetcher_class(os.path.realpath(root))({}, None)
    inside_url = 'file:///' + os.path.realpath(root / 'inner.yml')
    outside_url = 'file:///' + os.path.realpath(outside / 'hint.yml')
    assert inside_url.startswith('file:////') and outside_url.startswith('file:////')
    assert fetcher.fetch_text(inside_url) == 'ok: 1\n'
    assert fetcher.check_exists(inside_url)
    # DefaultFetcher reads the outside file at this URL; the confined one refuses it.
    assert MARK in DefaultFetcher({}, None).fetch_text(outside_url)
    with pytest.raises(ValidationException) as excinfo:
        fetcher.fetch_text(outside_url)
    assert str(excinfo.value) == cwl_confined_lint.REFUSED_MESSAGE
    assert not fetcher.check_exists(outside_url)


def test_fetcher_refuses_relative_file_urls(tmp_path, outside, monkeypatch):
    """A file: URL with a relative path is refused, not resolved against the working folder."""
    from schema_salad.exceptions import ValidationException
    from schema_salad.fetcher import DefaultFetcher

    root = tmp_path / 'root'
    root.mkdir()
    fetcher = cwl_confined_lint.make_fetcher_class(os.path.realpath(root))({}, None)
    monkeypatch.chdir(outside)
    for url in ('file:hint.yml', 'file:../outside/hint.yml'):
        # DefaultFetcher opens these relative to the working folder.
        assert MARK in DefaultFetcher({}, None).fetch_text(url)
        with pytest.raises(ValidationException) as excinfo:
            fetcher.fetch_text(url)
        assert str(excinfo.value) == cwl_confined_lint.REFUSED_MESSAGE
        assert not fetcher.check_exists(url)


def test_runner_usage_error():
    """The runner refuses to start without --confine-root."""
    assert cwl_confined_lint.main(['--validate', 'x.cwl']) == 2


def test_lint_always_runs_the_confined_runner(monkeypatch, tmp_path):
    """The CWL linter always uses the confined runner with --skip-schemas.

    There is no off switch: HEALTHOMICS_LOCAL_FILE_ACCESS=unrestricted is about
    paths in tool arguments, not about what cwltool loads during lint.
    """
    from awslabs.aws_healthomics_mcp_server.utils import local_file_access

    calls = []
    monkeypatch.setattr(
        workflow_linting, '_run_linter_module', lambda module, args: calls.append((module, args))
    )
    expected = (
        'awslabs.aws_healthomics_mcp_server.cwl_confined_lint',
        [
            '--confine-root',
            str(tmp_path),
            '--skip-schemas',
            '--validate',
            str(tmp_path / 'w.cwl'),
        ],
    )
    workflow_linting._run_cwltool_validate(tmp_path / 'w.cwl', tmp_path)
    if hasattr(local_file_access, '_unrestricted'):
        monkeypatch.setattr(local_file_access, '_unrestricted', True)
    workflow_linting._run_cwltool_validate(tmp_path / 'w.cwl', tmp_path)
    assert calls == [expected, expected]


# ---------------------------------------------------------------------------
# Single-file WDL lint: its own temp folder
# ---------------------------------------------------------------------------

WDL_TASK = 'version 1.0\ntask t {\n  command <<< echo hi >>>\n}\n'


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['relative', 'absolute'])
async def test_wdl_definition_lint_cannot_import_from_the_temp_folder(how):
    """A file planted in the system temp folder is not imported by single-file WDL lint."""
    token = uuid.uuid4().hex
    marker = f'WDLMARK{token}'
    with tempfile.TemporaryDirectory() as planted:
        planted_dir = Path(planted)
        (planted_dir / 'notes.txt').write_text(f'token = {marker}\n')
        (planted_dir / 'lib.wdl').write_text(
            f'version 1.0\ntask {marker} {{\n  command <<< echo {marker} >>>\n}}\n'
        )
        if how == 'relative':
            # Siblings in the temp folder (where the file used to be written), and
            # the same files one level up from the lint file's own folder.
            refs = [
                f'{planted_dir.name}/notes.txt',
                f'{planted_dir.name}/lib.wdl',
                f'../{planted_dir.name}/notes.txt',
                f'../{planted_dir.name}/lib.wdl',
            ]
        else:
            refs = [
                str(planted_dir.resolve() / 'notes.txt'),
                str(planted_dir.resolve() / 'lib.wdl'),
            ]
        for ref in refs:
            text = f'version 1.0\nimport "{ref}" as lib\nworkflow w {{}}\n'
            result = await workflow_linting.lint_workflow_definition(
                ctx=AsyncMock(), workflow_content=text, workflow_format='wdl', filename=None
            )
            assert result['status'] == 'success', result
            assert marker not in json.dumps(result), result['raw_output'][-400:]
            assert 'Return code: 0' not in result['raw_output']


@pytest.mark.asyncio
async def test_wdl_definition_lint_still_passes():
    """A normal single-file WDL lint still succeeds."""
    result = await workflow_linting.lint_workflow_definition(
        ctx=AsyncMock(), workflow_content=WDL_TASK, workflow_format='wdl', filename=None
    )
    assert result['status'] == 'success', result
    assert 'Return code: 0' in result['raw_output'], result['raw_output'][-400:]


# ---------------------------------------------------------------------------
# WDL imports: URLs refused, local imports checked before any open
# ---------------------------------------------------------------------------


def _wdl_importing(ref: str) -> str:
    return f'version 1.0\nimport "{ref}" as lib\nworkflow w {{}}\n'


async def _lint_wdl(tool: str, text: str):
    if tool == 'definition':
        return await workflow_linting.lint_workflow_definition(
            ctx=AsyncMock(), workflow_content=text, workflow_format='wdl', filename=None
        )
    return await workflow_linting.lint_workflow_bundle(
        ctx=AsyncMock(),
        workflow_files={'main.wdl': text},
        workflow_format='wdl',
        main_workflow_file='main.wdl',
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', ['definition', 'bundle'])
@pytest.mark.parametrize('scheme', ['http', 'https'])
async def test_wdl_url_imports_make_no_connection(tool, scheme):
    """A WDL import of a URL is refused before any request: the listener sees nothing."""
    listener = _CountingListener()
    token = uuid.uuid4().hex
    try:
        url = f'{scheme}://127.0.0.1:{listener.port}/{token}.wdl'
        result = await _lint_wdl(tool, _wdl_importing(url))
    finally:
        listener.close()
    assert listener.connections == 0
    assert result['status'] == 'success', result
    assert wdl_confined_lint.REFUSED_MESSAGE in result['raw_output'], result['raw_output'][-400:]
    assert 'Return code: 0' not in result['raw_output']


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', ['definition', 'bundle'])
async def test_wdl_imports_outside_the_lint_folder_are_refused(outside, tool):
    """Absolute, file:// and ../ imports of an outside file are refused with the fixed text."""
    target = outside / 'tool.cwl'
    (outside / 'lib.wdl').write_text(f'version 1.0\ntask {MARK} {{\n  command <<< echo >>>\n}}\n')
    for ref in (str(outside / 'lib.wdl'), (outside / 'lib.wdl').as_uri(), str(target)):
        result = await _lint_wdl(tool, _wdl_importing(ref))
        assert MARK not in json.dumps(result), result['raw_output'][-400:]
        assert wdl_confined_lint.REFUSED_MESSAGE in result['raw_output'], result['raw_output'][
            -400:
        ]


@pytest.mark.asyncio
async def test_wdl_import_of_an_outside_fifo_is_refused_without_opening(tmp_path):
    """An outside FIFO is refused by the path check (miniwdl itself skips non-regular files)."""
    fifo = tmp_path / 'pipe.wdl'
    os.mkfifo(fifo)
    result = await _lint_wdl('definition', _wdl_importing(str(fifo)))
    assert 'timed out' not in json.dumps(result)
    assert wdl_confined_lint.REFUSED_MESSAGE in result['raw_output'], result['raw_output'][-400:]


@pytest.mark.asyncio
async def test_wdl_imports_inside_the_bundle_still_work():
    """A relative import between files of the same bundle still validates."""
    result = await workflow_linting.lint_workflow_bundle(
        ctx=AsyncMock(),
        workflow_files={
            'main.wdl': 'version 1.0\nimport "tasks/t.wdl" as t\nworkflow w {\n  call t.t\n}\n',
            'tasks/t.wdl': WDL_TASK,
        },
        workflow_format='wdl',
        main_workflow_file='main.wdl',
    )
    assert 'Return code: 0' in result['raw_output'], result['raw_output'][-400:]


def test_wdl_reader_refuses_without_opening(tmp_path, outside, monkeypatch):
    """read_inside refuses schemes and outside paths before any open()."""
    root = tmp_path / 'root'
    root.mkdir()
    (root / 'inner.wdl').write_text(WDL_TASK)
    (root / 'link.wdl').symlink_to(outside / 'tool.cwl')
    real_root = os.path.realpath(root)
    assert wdl_confined_lint.read_inside('inner.wdl', None, real_root).source_text == WDL_TASK

    def no_open(*_args, **_kwargs):
        raise AssertionError('opened a file')

    monkeypatch.setattr('builtins.open', no_open)
    for uri in (
        'http://127.0.0.1:9/x.wdl',
        'https://example.com/x.wdl',
        'ftp://example.com/x.wdl',
        'file:///etc/hostname',
        str(outside / 'tool.cwl'),
        '../outside/tool.cwl',
        'link.wdl',
    ):
        with pytest.raises(PermissionError) as excinfo:
            wdl_confined_lint.read_inside(uri, None, real_root)
        assert str(excinfo.value) == wdl_confined_lint.REFUSED_MESSAGE


def test_wdl_runner_fails_closed(monkeypatch):
    """The runner refuses to start without --confine-root, or if miniwdl lost the hook."""
    import WDL.CLI

    assert wdl_confined_lint.main(['check', 'x.wdl']) == 2
    monkeypatch.delattr(WDL.CLI, 'make_read_source')
    assert wdl_confined_lint.main(['--confine-root', '/nonexistent', 'check', 'x.wdl']) == 2


def test_wdl_runner_fails_closed_if_check_stops_using_the_hook(monkeypatch):
    """If WDL.CLI.check no longer names make_read_source, the runner refuses to lint."""
    import WDL.CLI

    def check_without_the_hook(**_kwargs):
        return None

    monkeypatch.setattr(WDL.CLI, 'check', check_without_the_hook)
    assert not wdl_confined_lint.install('/nonexistent')
    assert wdl_confined_lint.main(['--confine-root', '/nonexistent', 'check', 'x.wdl']) == 2


def test_wdl_relative_path_is_not_inside(tmp_path, monkeypatch):
    """A relative path is refused, even one that would resolve inside the lint folder.

    os.path.commonpath raises ValueError for a relative path and an absolute
    folder, and the check treats that as outside.
    """
    (tmp_path / 'inner.wdl').write_text(WDL_TASK)
    root = os.path.realpath(tmp_path)
    monkeypatch.chdir(root)
    assert os.path.realpath('inner.wdl') == os.path.join(root, 'inner.wdl')
    assert wdl_confined_lint.is_inside('inner.wdl', root) is False
    assert wdl_confined_lint.is_inside(os.path.join(root, 'inner.wdl'), root) is True


def test_wdl_runner_returns_0_when_miniwdl_returns(monkeypatch, tmp_path):
    """If miniwdl's main returns instead of exiting, the runner reports success (0)."""
    import WDL
    import WDL.CLI
    import WDL.Tree

    for module, name in (
        (WDL.CLI, 'make_read_source'),
        (WDL.CLI, 'read_source_default'),
        (WDL.Tree, 'read_source_default'),
        (WDL, 'read_source_default'),
    ):
        monkeypatch.setattr(module, name, getattr(module, name))  # restored after the test
    calls = []
    monkeypatch.setattr(WDL.CLI, 'main', lambda args: calls.append(args))
    root = os.path.realpath(tmp_path)
    assert (
        wdl_confined_lint.main([wdl_confined_lint.CONFINE_ROOT_FLAG, root, 'check', 'x.wdl']) == 0
    )
    assert calls == [['check', 'x.wdl']]


def test_wdl_fallback_reader_is_confined_too(monkeypatch, tmp_path):
    """install() also replaces miniwdl's fallback reader read_source_default."""
    import asyncio
    import WDL
    import WDL.CLI
    import WDL.Tree

    for module, name in (
        (WDL.CLI, 'make_read_source'),
        (WDL.CLI, 'read_source_default'),
        (WDL.Tree, 'read_source_default'),
        (WDL, 'read_source_default'),
    ):
        monkeypatch.setattr(module, name, getattr(module, name))  # restored after the test
    root = os.path.realpath(tmp_path)
    (tmp_path / 'inner.wdl').write_text(WDL_TASK)
    assert wdl_confined_lint.install(root)
    assert WDL.CLI.read_source_default is WDL.Tree.read_source_default
    for reader in (
        WDL.Tree.read_source_default,
        WDL.read_source_default,
        WDL.CLI.read_source_default,
    ):
        with pytest.raises(PermissionError, match='not loaded during lint'):
            asyncio.run(reader('http://127.0.0.1:9/x.wdl', [], None))
        with pytest.raises(PermissionError, match='not loaded during lint'):
            asyncio.run(reader('/etc/hostname', [], None))
        assert asyncio.run(reader('inner.wdl', [], None)).source_text == WDL_TASK


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', ['definition', 'bundle'])
async def test_wdl_import_of_dev_fd_0_is_refused(tool):
    """An import of /dev/fd/0 (stdin, which miniwdl would read) is refused at once."""
    result = await _lint_wdl(tool, _wdl_importing('/dev/fd/0'))
    assert 'timed out' not in json.dumps(result)
    assert wdl_confined_lint.REFUSED_MESSAGE in result['raw_output'], result['raw_output'][-400:]


def test_linter_child_never_reads_the_server_stdin(monkeypatch):
    """The lint subprocess gets /dev/null as stdin, not the client's JSON-RPC stream."""
    import subprocess

    seen = {}

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, '', '')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    workflow_linting._run_linter_module('WDL', ['--version'])
    assert seen['stdin'] is subprocess.DEVNULL


def test_wdl_lint_always_runs_the_confined_runner(monkeypatch, tmp_path):
    """Both WDL lint tools go through the confined runner."""
    calls = []
    monkeypatch.setattr(
        workflow_linting, '_run_linter_module', lambda module, args: calls.append((module, args))
    )
    workflow_linting._run_wdl_check(tmp_path / 'w.wdl', tmp_path)
    assert calls == [
        (
            'awslabs.aws_healthomics_mcp_server.wdl_confined_lint',
            [
                '--confine-root',
                str(tmp_path),
                'check',
                '--no-outside-imports',
                str(tmp_path / 'w.wdl'),
            ],
        )
    ]


def test_cwl_fetcher_does_not_resolve_an_outside_path(tmp_path, outside, monkeypatch):
    """The CWL fetcher refuses an outside file: URL before calling realpath on it."""
    from schema_salad.exceptions import ValidationException

    (tmp_path / 'root').mkdir()
    root = os.path.realpath(tmp_path / 'root')
    fetcher = cwl_confined_lint.make_fetcher_class(root)({}, None)
    resolved = []
    real_realpath = os.path.realpath

    def recording_realpath(path, *args, **kwargs):
        resolved.append(path)
        return real_realpath(path, *args, **kwargs)

    monkeypatch.setattr(cwl_confined_lint.os.path, 'realpath', recording_realpath)
    with pytest.raises(ValidationException):
        fetcher.fetch_text((outside / 'hint.yml').as_uri())
    assert not fetcher.check_exists((outside / 'hint.yml').as_uri())
    assert not any(str(outside) in path for path in resolved), resolved

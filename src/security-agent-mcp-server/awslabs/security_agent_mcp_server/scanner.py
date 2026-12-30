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

"""Scanner — orchestrates zip, upload, create code review, start job, poll status, fetch findings."""

import gitignorefile
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import uuid
import zipfile
from awslabs.security_agent_mcp_server.aws_client import SecurityAgentClient
from awslabs.security_agent_mcp_server.state import StateManager
from botocore.exceptions import ClientError
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional


MAX_ZIP_SIZE = 2 * 1024 * 1024 * 1024  # 2GB

EXCLUDE_DIRS = {
    '.git',
    'node_modules',
    '__pycache__',
    '.venv',
    'venv',
    'dist',
    'build',
    'target',
    '.mypy_cache',
    '.pytest_cache',
    '.tox',
    '.next',
    'cdk.out',
}

EXCLUDE_FILES = {
    '.DS_Store',
    'Thumbs.db',
    '*.pyc',
    '*.pyo',
}

# The diff scan never lets git read the scanned repository's own configuration: much of
# it names programs git runs (core.fsmonitor, filter drivers, tar.<format>.command,
# gpg.program, promisor remotes), and core.worktree points git at files outside the scanned
# folder. Instead, git runs against a temporary git directory holding a config written here,
# copies of the repository's HEAD, refs and index, and the repository's object store (see
# Scanner._isolated_git). Settings from the user's own global and system config still apply.
#
# These settings are passed on every diff scan git command as well. core.hooksPath points at
# a path that can't hold hooks. On Windows, git is expected to read /dev/null as \dev\null on
# the current drive, which the scanned tree can't create either; this is untested on Windows.
GIT_SAFE_CONFIG = [
    '-c',
    'core.fsmonitor=false',
    '-c',
    'core.hooksPath=/dev/null',
    '-c',
    'safe.bareRepository=explicit',
]

# Environment variables that would point git at a different repository, work tree, index or
# object store than the ones the diff scan sets up.
GIT_LOCATION_ENV = {
    'GIT_DIR',
    'GIT_WORK_TREE',
    'GIT_INDEX_FILE',
    'GIT_OBJECT_DIRECTORY',
    'GIT_ALTERNATE_OBJECT_DIRECTORIES',
    'GIT_COMMON_DIR',
    'GIT_NAMESPACE',
    'GIT_CEILING_DIRECTORIES',
    'GIT_DISCOVERY_ACROSS_FILESYSTEM',
}

# File names the diff scan looks for on PATH. Only git.exe on Windows: a .cmd or .bat file
# would be run through cmd.exe.
GIT_PROGRAM_NAMES = ('git.exe',) if os.name == 'nt' else ('git',)

# Attributes for the temporary git directory. $GIT_DIR/info/attributes overrides the
# .gitattributes files committed in the tree; export-subst would make git archive expand
# placeholders such as %G?, which runs the signature-checking program.
GIT_VIEW_ATTRIBUTES = '* -export-subst\n'

# Extension values the temporary git directory copies from the repository.
SUPPORTED_OBJECT_FORMATS = {'sha1', 'sha256'}

# A .git file or gitdir file longer than this is not a git pointer file.
MAX_GIT_POINTER_BYTES = 4096

# safe.bareRepository was added in git 2.38; older releases ignore it.
MIN_GIT_VERSION = (2, 38)

# Repository settings that describe the checkout's file system rather than name a program or
# a path, with the values the temporary config accepts for each. Git for Windows and macOS
# write some of these into every repository; without them the diff shows spurious mode or
# line-ending changes.
GIT_PLATFORM_SETTINGS = {
    key: {'true', 'false', 'yes', 'no', 'on', 'off', '1', '0'}
    for key in ('core.filemode', 'core.symlinks', 'core.ignorecase', 'core.precomposeunicode')
}
GIT_PLATFORM_SETTINGS['core.autocrlf'] = {'true', 'false', 'input'}

# The message names only the setting, never a path or value from the config.
LAYOUT_ERROR = (
    "This repository's git settings (core.worktree, commondir or a .git file) place its "
    'working tree or git directory somewhere other than the scanned folder, which '
    'start_diff_scan does not support. Use start_security_scan instead.'
)

# Files in an object store that name other object stores git reads objects from (see
# gitrepository-layout(5), objects/info/alternates and objects/info/http-alternates). Git
# follows alternates whether their paths are absolute or relative, and follows the
# alternates of those stores in turn, so a repository with any would let the scan put
# another repository's files into source.zip and diff.patch.
OBJECT_SOURCE_FILES = ('alternates', 'http-alternates')

# Read at most this much of an alternates file; a longer one is refused.
MAX_ALTERNATES_BYTES = 64 * 1024

OBJECT_SOURCE_ERROR = (
    "This repository's object store lists other object stores (objects/info/alternates or "
    'objects/info/http-alternates), as git clone --shared or --reference creates. '
    'start_diff_scan reads objects only from the scanned repository. Run git repack -a -d '
    'and remove the alternates file, or use start_security_scan instead.'
)


def _is_within(path: str, root: str) -> bool:
    """Whether path is root or inside it. Both must be absolute, resolved paths."""
    try:
        return os.path.commonpath([os.path.normcase(path), os.path.normcase(root)]) == (
            os.path.normcase(root)
        )
    except ValueError:  # different drives on Windows
        return False


def _absolute_path_entries() -> list[str]:
    """The absolute entries of PATH, without surrounding double quotes on Windows."""
    entries = []
    for entry in os.environ.get('PATH', '').split(os.pathsep):
        if os.name == 'nt':
            # Windows allows PATH entries in double quotes.
            entry = entry.strip('"')
        if entry and os.path.isabs(entry):
            entries.append(entry)
    return entries


def _find_git(untrusted_dir: str) -> str:
    """Return the full path of the git program, never one inside untrusted_dir.

    Only absolute PATH entries are searched, so the current folder is never searched (a
    program search on Windows otherwise looks there first). A git that is inside
    untrusted_dir, or is a link to a file inside it, is skipped. The path found on PATH is
    returned rather than the link's target, so shims that dispatch on the name they were run
    by (mise, asdf) still work.

    Raises:
        ValueError: if no such git is found.
    """
    root = os.path.realpath(untrusted_dir)
    for entry in _absolute_path_entries():
        for name in GIT_PROGRAM_NAMES:
            candidate = os.path.abspath(os.path.join(entry, name))
            if _is_within(candidate, root) or _is_within(os.path.realpath(candidate), root):
                continue
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    raise ValueError('git is not installed or not in PATH.')


def _read_pointer(path: Path, prefix: str) -> Optional[str]:
    """Read a one-line git pointer file such as '.git' ('gitdir: <path>'), or None."""
    with open(path, 'rb') as f:
        data = f.read(MAX_GIT_POINTER_BYTES + 1)
    if len(data) > MAX_GIT_POINTER_BYTES:
        return None
    text = data.decode('utf-8', errors='replace').strip()
    if not text.startswith(prefix):
        return None
    return text[len(prefix) :].strip() or None


def _is_plain(path: Path, directory: bool) -> bool:
    """Whether path exists as a plain directory (or regular file), without following links.

    Raises:
        ValueError: if path is a symbolic link or some other kind of file.
    """
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return False
    if stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode):
        return True
    raise ValueError(
        "This repository's git directory holds a symbolic link or special file in place of "
        'HEAD, refs, the index or the object store, which start_diff_scan does not support. Use '
        'start_security_scan instead.'
    )


def _check_tree(root: Path) -> None:
    """Check that everything under the plain directory root is a plain directory or file.

    Raises:
        ValueError: if a symbolic link or special file is found.
        OSError: if a folder can't be listed (one that can be entered but not listed
            could otherwise hide a link).
    """

    def fail(error: OSError) -> None:
        raise error

    for parent, dirs, names in os.walk(root, onerror=fail):
        for name in dirs:
            _is_plain(Path(parent) / name, directory=True)
        for name in names:
            _is_plain(Path(parent) / name, directory=False)


def _check_object_sources(objects: Path) -> None:
    """Refuse an object store that lists other object stores.

    Git skips empty lines and lines starting with '#' in an alternates file; any other line
    names an object store, so it is refused, whatever its path or protocol.

    Raises:
        ValueError: if objects/info holds an alternates or http-alternates entry, or a
            symbolic link or special file in their place.
        OSError: if such a file can't be read.
    """
    for name in OBJECT_SOURCE_FILES:
        path = objects / 'info' / name
        if not _is_plain(path, directory=False):
            continue
        with open(path, 'rb') as f:
            data = f.read(MAX_ALTERNATES_BYTES + 1)
        if len(data) > MAX_ALTERNATES_BYTES or any(
            line and not line.startswith(b'#') for line in data.split(b'\n')
        ):
            raise ValueError(OBJECT_SOURCE_ERROR)


def _find_repository(abs_path: str) -> tuple[str, str, str, bool]:
    """Find the repository containing abs_path without running git.

    Returns (top, git_dir, common_dir, redirected): the folder holding the '.git' entry, the
    git directory it names, the shared git directory (different for a linked worktree), and
    whether the git directory lies somewhere other than top/.git (a '.git' file or symlink).
    Only '.git' entries are used, so a committed directory laid out like a bare repository is
    never taken for a repository.

    Raises:
        ValueError: if abs_path is not inside a git repository.
    """
    start = Path(abs_path).resolve()
    for top in (start, *start.parents):
        dot_git = top / '.git'
        if dot_git.is_file():
            target = _read_pointer(dot_git, 'gitdir:')
            if target is None:
                continue
            git_dir = Path(os.path.realpath(top / target))
        elif dot_git.is_dir():
            git_dir = Path(os.path.realpath(dot_git))
        else:
            continue
        if not (git_dir / 'HEAD').is_file():
            continue
        redirected = git_dir != top / '.git'
        common_dir = git_dir
        if os.path.lexists(git_dir / 'commondir'):
            common = (
                _read_pointer(git_dir / 'commondir', '')
                if (git_dir / 'commondir').is_file()
                else None
            )
            if common is None:
                raise ValueError(f'{abs_path} has a git directory start_diff_scan cannot read.')
            common_dir = Path(os.path.realpath(git_dir / common))
            # Only a linked worktree's git directory, <common>/worktrees/<name>, names a
            # shared one. Anywhere else, commondir would make the scan read another
            # repository's refs and objects.
            if not redirected or (
                git_dir.parent.name != 'worktrees' or git_dir.parent.parent != common_dir
            ):
                raise ValueError(LAYOUT_ERROR)
        return str(top), str(git_dir), str(common_dir), redirected
    raise ValueError(f'{abs_path} is not inside a git repository.')


class _RepoGit:
    """Runs git for the diff scan against the temporary git directory."""

    def __init__(self, git: str, env: dict[str, str], cwd: str):
        """Hold the git program, environment and working folder for each command."""
        self.git = git
        self.env = env
        self.cwd = cwd

    def run(self, args: list[str], timeout: int) -> subprocess.CompletedProcess:
        """Run git with GIT_SAFE_CONFIG and args."""
        return subprocess.run(
            [self.git, *GIT_SAFE_CONFIG, *args],
            cwd=self.cwd,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )


class Scanner:
    """Orchestrates code packaging, scan execution, and findings retrieval."""

    def __init__(self, client: SecurityAgentClient, state: StateManager):
        """Initialize Scanner with API client and state manager."""
        self._client = client
        self._state = state

    @staticmethod
    def _workspace_id(abs_path: str) -> str:
        """Stable short identifier for a workspace path, used as the S3 key prefix."""
        return hashlib.md5(abs_path.encode(), usedforsecurity=False).hexdigest()[:12]

    @staticmethod
    def _validate_git_ref(base_ref: str) -> None:
        """Validate base_ref before it is used on a git command line.

        ``base_ref`` is placed on git command lines (``git diff <base_ref> --`` and
        ``git archive ... -- <base_ref>``). A value that is empty or begins with ``-`` is
        rejected: git would otherwise treat a leading-dash value as an option rather than a
        revision, which is never intended here. Well-formed refs are left for git to resolve.
        """
        if not base_ref or not base_ref.strip():
            raise ValueError('base_ref must not be empty.')
        if base_ref.strip().startswith('-'):
            raise ValueError(
                f'Invalid base_ref "{base_ref}": must be a git ref, not start with "-".'
            )

    @staticmethod
    def _check_git_version(git: str) -> None:
        """Refuse git releases older than MIN_GIT_VERSION.

        Older releases silently ignore safe.bareRepository, so a committed directory laid out
        like a bare repository would be used as one.

        Raises:
            ValueError: if git is older than MIN_GIT_VERSION or its version can't be read.
        """
        result = subprocess.run(
            [git, 'version'],
            capture_output=True,
            text=True,
            timeout=30,
        )
        match = re.match(r'git version (\d+)\.(\d+)', result.stdout)
        required = '.'.join(map(str, MIN_GIT_VERSION))
        if result.returncode != 0 or not match:
            raise ValueError(
                f'Could not read the git version. git {required} or later is required for '
                'start_diff_scan.'
            )
        if (int(match.group(1)), int(match.group(2))) < MIN_GIT_VERSION:
            raise ValueError(
                f'git {match.group(1)}.{match.group(2)} is too old. git {required} or later is '
                'required for start_diff_scan.'
            )

    @staticmethod
    def _read_repo_config(git: str, env: dict[str, str], cwd: str, file: Path, key: str) -> list:
        """Read every value of key from one repository config file, as data.

        ``git config --file`` reads only that file and does not follow include.path, so
        nothing the file names is run or read.

        Raises:
            ValueError: if git can't read the file.
        """
        if not file.is_file():
            return []
        result = subprocess.run(
            [git, 'config', '--file', str(file), '--no-includes', '--get-all', key],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        # Exit code 1 means the key is not set.
        if result.returncode == 1:
            return []
        if result.returncode != 0:
            raise ValueError(
                f'Could not read the repository git config (git config exited with '
                f'{result.returncode}).'
            )
        return result.stdout.splitlines()

    @staticmethod
    @contextmanager
    def _isolated_git(abs_path: str) -> Iterator[_RepoGit]:
        """Set up git to read the repository at abs_path without using its git config.

        Git runs with GIT_DIR set to a temporary directory holding a config written here,
        GIT_WORK_TREE set to the folder holding '.git', and GIT_OBJECT_DIRECTORY set to the
        repository's object store. The repository's HEAD, refs, packed-refs, shallow file and
        index are copied in, so git diff and git archive resolve refs and compare the working
        tree as they would in the repository itself. Submodules are not entered (git diff
        runs with --ignore-submodules=all), so their own git config is not used either.

        Refs that depend on the repository's config, such as @{upstream}, don't resolve.

        Raises:
            ValueError: if abs_path is not in a git repository, git is not found outside it,
                git is too old, or the repository's layout or format is one this can't copy.
        """
        top, git_dir, common_dir, redirected = _find_repository(abs_path)
        git = _find_git(top)
        Scanner._check_git_version(git)
        view = tempfile.mkdtemp(prefix='security-agent-git-')
        try:
            base_env = {k: v for k, v in os.environ.items() if k not in GIT_LOCATION_ENV}
            # Reads of the repository's config files run in the empty temporary directory, and
            # git's repository search stops at its parent.
            read_env = {**base_env, 'GIT_CEILING_DIRECTORIES': os.path.dirname(view)}
            git_dir_path, common_path = Path(git_dir), Path(common_dir)
            config_files = [common_path / 'config', git_dir_path / 'config.worktree']

            def read(key: str) -> list:
                values = []
                for file in config_files:
                    values += Scanner._read_repo_config(git, read_env, view, file, key)
                return values

            layout_error = LAYOUT_ERROR
            worktrees = [os.path.realpath(os.path.join(git_dir, w)) for w in read('core.worktree')]
            if any(w != top for w in worktrees):
                raise ValueError(layout_error)
            if redirected and not worktrees:
                # A linked worktree's git directory points back at its .git file.
                back = git_dir_path / 'gitdir'
                target = _read_pointer(back, '') if back.is_file() else None
                if target is None or os.path.realpath(
                    os.path.join(git_dir, target)
                ) != os.path.join(top, '.git'):
                    raise ValueError(layout_error)

            ref_storage = [v.lower() for v in read('extensions.refstorage')]
            if any(v != 'files' for v in ref_storage):
                raise ValueError(
                    'start_diff_scan does not support repositories that store refs in the '
                    'reftable format. Use start_security_scan instead.'
                )
            object_format = ([v.lower() for v in read('extensions.objectformat')] or ['sha1'])[-1]
            if object_format not in SUPPORTED_OBJECT_FORMATS:
                raise ValueError(
                    'start_diff_scan does not support this repository object format. Use '
                    'start_security_scan instead.'
                )

            view_path = Path(view)
            config = '[core]\n\trepositoryformatversion = {}\n\tbare = false\n'.format(
                0 if object_format == 'sha1' else 1
            )
            for key, accepted in GIT_PLATFORM_SETTINGS.items():
                values = [v.strip().lower() for v in read(key)]
                if values and values[-1] in accepted:
                    config += f'\t{key.split(".")[1]} = {values[-1]}\n'
            if object_format != 'sha1':
                config += f'[extensions]\n\tobjectformat = {object_format}\n'
            # Git LFS keeps its objects under the git directory, which here is the temporary
            # one; point it at the repository's own store so LFS files still check out.
            lfs = common_path / 'lfs'
            # Missing is fine (git-lfs creates it); links in it are refused below.
            if any(c in str(lfs) for c in '\n\r'):
                raise ValueError("Could not read the repository's git directory.")
            lfs_value = str(lfs).replace('\\', '\\\\').replace('"', '\\"')
            config += f'[lfs]\n\tstorage = "{lfs_value}"\n'
            (view_path / 'config').write_text(config)
            (view_path / 'info').mkdir()
            (view_path / 'info' / 'attributes').write_text(GIT_VIEW_ATTRIBUTES)
            # Only plain files and directories are copied, refs/ included: a symbolic link here
            # could point at any file or device on the machine, and reading a device can block
            # forever.
            files = [git_dir_path / 'HEAD']
            files += [common_path / name for name in ('packed-refs', 'shallow')]
            # A split index keeps its shared part next to the index.
            files += [git_dir_path / 'index', *git_dir_path.glob('sharedindex.*')]
            refs = common_path / 'refs'
            try:
                present = [f for f in files if _is_plain(f, directory=False)]
                if git_dir_path / 'HEAD' not in present:
                    raise ValueError(layout_error)
                # A link anywhere in the object store or the LFS store would let the scan read
                # another repository's objects or any file on the machine (git-lfs checks only
                # an object's size, not its hash).
                objects = common_path / 'objects'
                if not _is_plain(objects, directory=True):
                    raise ValueError(layout_error)
                _check_tree(objects)
                # Git reads objects only from GIT_OBJECT_DIRECTORY (set below) and the stores
                # its alternates name. A linked worktree's own git directory holds no object
                # store git uses, but one there is refused the same way, so no layout can
                # carry an alternates file into a later git release that reads it.
                _check_object_sources(objects)
                if git_dir_path != common_path:
                    _check_object_sources(git_dir_path / 'objects')
                if _is_plain(lfs, directory=True):
                    _check_tree(lfs)
                if _is_plain(refs, directory=True):
                    _check_tree(refs)
                    shutil.copytree(refs, view_path / 'refs')
                else:
                    (view_path / 'refs').mkdir()
                for source in present:
                    # copy2 keeps the mtime: git trusts an index entry's cached stat data
                    # only when the file is older than the index, so a fresh mtime on the
                    # copy would hide an edit made in the same second as the last index write.
                    shutil.copy2(source, view_path / source.name)
            except OSError:
                raise ValueError("Could not read the repository's git directory.")

            env = {
                **base_env,
                'GIT_DIR': view,
                'GIT_WORK_TREE': top,
                'GIT_OBJECT_DIRECTORY': str(common_path / 'objects'),
                # Never fetch a missing object.
                'GIT_NO_LAZY_FETCH': '1',
                # Git sets the working tree as the current folder of the programs it starts
                # (git-lfs, sh). On Windows this keeps their program search out of that
                # folder; it has no effect elsewhere. Untested on Windows.
                'NoDefaultCurrentDirectoryInExePath': '1',
                # An empty, '.' or other relative entry would make those programs' search look
                # in the working tree.
                'PATH': os.pathsep.join(_absolute_path_entries()),
            }
            yield _RepoGit(git, env, str(Path(abs_path).resolve()))
        finally:
            shutil.rmtree(view, ignore_errors=True)

    def _zip_and_upload_source(self, path: str, abs_path: str, s3_bucket: str) -> tuple[str, int]:
        """Zip the workspace and upload to a stable per-workspace S3 key, overwriting any prior upload.

        Returns (s3_url, zip_size_bytes).
        """
        zip_path = self._zip_code(path)
        zip_size = os.path.getsize(zip_path)
        if zip_size > MAX_ZIP_SIZE:
            os.unlink(zip_path)
            raise ValueError(
                f'Code too large ({zip_size // 1024 // 1024}MB). Max {MAX_ZIP_SIZE // 1024 // 1024}MB.'
            )
        try:
            s3_key = f'security-scans/source/{self._workspace_id(abs_path)}/source.zip'
            s3_url = self._client.upload_to_s3(s3_bucket, s3_key, zip_path)
        finally:
            if os.path.exists(zip_path):
                os.unlink(zip_path)
        return s3_url, zip_size

    def _zip_committed_and_upload(
        self, abs_path: str, base_ref: str, s3_bucket: str, git: _RepoGit
    ) -> tuple[str, int]:
        """Zip the committed state at base_ref using git archive and upload.

        git comes from ``_isolated_git``. Returns (s3_url, zip_size_bytes).
        """
        tmp = tempfile.NamedTemporaryFile(suffix='.zip', delete=False)
        tmp.close()
        try:
            try:
                result = git.run(
                    ['archive', '--format=zip', '-o', tmp.name, '--', base_ref], timeout=120
                )
            except FileNotFoundError:
                raise ValueError('git is not installed or not in PATH.')
            except subprocess.TimeoutExpired:
                raise ValueError('git archive timed out (>120s).')
            if result.returncode != 0:
                raise ValueError(f'git archive failed: {result.stderr.strip()}')

            zip_size = os.path.getsize(tmp.name)
            if zip_size > MAX_ZIP_SIZE:
                raise ValueError(
                    f'Code too large ({zip_size // 1024 // 1024}MB). '
                    f'Max {MAX_ZIP_SIZE // 1024 // 1024}MB.'
                )
            s3_key = f'security-scans/source/{self._workspace_id(abs_path)}/source.zip'
            s3_url = self._client.upload_to_s3(s3_bucket, s3_key, tmp.name)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)
        return s3_url, zip_size

    async def start_scan(self, path: str = '.', title: Optional[str] = None) -> dict:
        """Package code, upload to S3, and start a security scan.

        Reuses an existing CodeReview for the same workspace path if one exists.
        Only creates a new CodeReview on first scan of a workspace.
        """
        config = self._state.get_config()
        agent_space_id = config.get('agent_space_id')
        service_role = config.get('service_role')
        s3_bucket = config.get('s3_bucket')

        if not agent_space_id or not service_role:
            return {'error': 'Not configured. Run setup_check and setup first.'}
        if not s3_bucket:
            return {'error': 'No S3 bucket configured. Run setup first.'}

        # Verify agent space still exists
        space = self._client.get_agent_space(agent_space_id)
        if not space:
            self._state.clear_config_keys('agent_space_id')
            return {'error': f'Agent space {agent_space_id} no longer exists. Run setup again.'}

        abs_path = os.path.abspath(path)
        scan_id = f'scan-{uuid.uuid4().hex[:8]}'
        title = title or f'pre-cr-{datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")}'

        # 1+2. Zip code and upload to stable per-workspace S3 key (overwrites prior uploads)
        try:
            s3_url, zip_size = self._zip_and_upload_source(path, abs_path, s3_bucket)
        except ValueError as e:
            return {'error': str(e)}

        # 3. Get or create code review for this workspace
        code_review_id = self._state.get_code_review_id(abs_path)
        if not code_review_id:
            cr_result = self._client.create_code_review(
                agent_space_id=agent_space_id,
                title=title,
                service_role=service_role,
                s3_url=s3_url,
            )
            code_review_id = cr_result['codeReviewId']
            self._state.set_code_review_id(abs_path, code_review_id)

        # 4. Start code review job (recreate if code review was deleted externally)
        try:
            job_result = self._client.start_code_review_job(
                agent_space_id=agent_space_id,
                code_review_id=code_review_id,
            )
        except ClientError as e:
            if e.response['Error']['Code'] == 'ResourceNotFoundException':
                cr_result = self._client.create_code_review(
                    agent_space_id=agent_space_id,
                    title=title,
                    service_role=service_role,
                    s3_url=s3_url,
                )
                code_review_id = cr_result['codeReviewId']
                self._state.set_code_review_id(abs_path, code_review_id)
                job_result = self._client.start_code_review_job(
                    agent_space_id=agent_space_id,
                    code_review_id=code_review_id,
                )
            else:
                raise
        job_id = job_result['codeReviewJobId']

        # 5. Save state
        self._state.save_scan(
            scan_id,
            {
                'scan_id': scan_id,
                'code_review_id': code_review_id,
                'job_id': job_id,
                'agent_space_id': agent_space_id,
                'status': 'IN_PROGRESS',
                'scan_type': 'FULL',
                'title': title,
                'path': abs_path,
                'started_at': datetime.now(timezone.utc).isoformat(),
                'zip_size_bytes': zip_size,
            },
        )

        return {
            'scan_id': scan_id,
            'code_review_id': code_review_id,
            'job_id': job_id,
            'status': 'STARTED',
            'scan_type': 'FULL',
            'title': title,
            'message': 'Security scan started. Ask the user if they want you to poll for status periodically, or if they prefer to check back later.',
        }

    async def start_diff_scan(
        self, path: str = '.', base_ref: str = 'HEAD', title: Optional[str] = None
    ) -> dict:
        """Run a diff scan — analyzes only changed code with full repo context.

        Uploads the committed state at base_ref as the baseline source, and the
        diff (base_ref vs working tree) as the changes to focus on.
        """
        config = self._state.get_config()
        agent_space_id = config.get('agent_space_id')
        service_role = config.get('service_role')
        s3_bucket = config.get('s3_bucket')

        if not agent_space_id or not service_role:
            return {'error': 'Not configured. Run setup_check and setup first.'}
        if not s3_bucket:
            return {'error': 'No S3 bucket configured. Run setup first.'}

        # Validate base_ref before it reaches the git commands below.
        try:
            self._validate_git_ref(base_ref)
        except ValueError as e:
            return {'error': str(e)}

        # Verify agent space still exists
        space = self._client.get_agent_space(agent_space_id)
        if not space:
            self._state.clear_config_keys('agent_space_id')
            return {'error': f'Agent space {agent_space_id} no longer exists. Run setup again.'}

        abs_path = os.path.abspath(path)

        # 1. Generate diff: base_ref vs working tree (fail fast if no changes)
        # --no-ext-diff and --no-textconv keep diff.external and textconv drivers from running.
        # --ignore-submodules=all keeps git from running inside submodules, whose own git
        # config would apply there.
        diff_args = [
            'diff',
            '--no-ext-diff',
            '--no-textconv',
            '--ignore-submodules=all',
            base_ref,
            '--',
        ]

        try:
            with self._isolated_git(abs_path) as git:
                try:
                    diff_result = git.run(diff_args, timeout=60)
                except subprocess.TimeoutExpired:
                    return {'error': 'git diff timed out (>60s). Try a narrower base_ref.'}

                if diff_result.returncode != 0:
                    return {
                        'error': f'git diff failed: {diff_result.stderr.strip()}. '
                        f'Verify that "{base_ref}" is a valid ref in this repo.'
                    }

                diff_content = diff_result.stdout
                if not diff_content.strip():
                    return {'error': f'No diff found for git diff {base_ref} --. Nothing to scan.'}

                # 2. Zip committed state at base_ref (baseline) and upload
                s3_url, zip_size = self._zip_committed_and_upload(
                    abs_path, base_ref, s3_bucket, git
                )
        except ValueError as e:
            return {'error': str(e)}
        except FileNotFoundError:
            return {'error': 'git is not installed or not in PATH.'}
        except subprocess.TimeoutExpired:
            return {'error': 'git timed out while preparing the diff scan.'}

        scan_id = f'scan-{uuid.uuid4().hex[:8]}'
        title = title or f'diff-{base_ref}-{datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")}'

        # 3. Get or create code review for this workspace
        code_review_id = self._state.get_code_review_id(abs_path)
        if not code_review_id:
            cr_result = self._client.create_code_review(
                agent_space_id=agent_space_id,
                title=title,
                service_role=service_role,
                s3_url=s3_url,
            )
            code_review_id = cr_result['codeReviewId']
            self._state.set_code_review_id(abs_path, code_review_id)

        # 4. Upload diff patch to a scan-specific S3 key
        diff_tmp = tempfile.NamedTemporaryFile(suffix='.patch', delete=False, mode='w')
        diff_tmp.write(diff_content)
        diff_tmp.close()
        try:
            s3_key_diff = f'security-scans/diffs/{scan_id}/diff.patch'
            self._client.upload_to_s3(s3_bucket, s3_key_diff, diff_tmp.name)
            diff_s3_uri = f's3://{s3_bucket}/{s3_key_diff}'
        finally:
            if os.path.exists(diff_tmp.name):
                os.unlink(diff_tmp.name)

        # 5. Start code review job with diffSource (recreate CodeReview if deleted externally)
        try:
            job_result = self._client.start_code_review_job_with_diff(
                agent_space_id=agent_space_id,
                code_review_id=code_review_id,
                diff_s3_uri=diff_s3_uri,
            )
        except (RuntimeError, ClientError) as e:
            is_not_found = (
                isinstance(e, ClientError)
                and e.response['Error']['Code'] == 'ResourceNotFoundException'
            ) or (isinstance(e, RuntimeError) and 'ResourceNotFoundException' in str(e))
            if is_not_found:
                cr_result = self._client.create_code_review(
                    agent_space_id=agent_space_id,
                    title=title,
                    service_role=service_role,
                    s3_url=s3_url,
                )
                code_review_id = cr_result['codeReviewId']
                self._state.set_code_review_id(abs_path, code_review_id)
                job_result = self._client.start_code_review_job_with_diff(
                    agent_space_id=agent_space_id,
                    code_review_id=code_review_id,
                    diff_s3_uri=diff_s3_uri,
                )
            else:
                raise

        job_id = job_result['codeReviewJobId']

        self._state.save_scan(
            scan_id,
            {
                'scan_id': scan_id,
                'code_review_id': code_review_id,
                'job_id': job_id,
                'agent_space_id': agent_space_id,
                'status': 'IN_PROGRESS',
                'scan_type': 'DIFF',
                'base_ref': base_ref,
                'title': title,
                'path': abs_path,
                'started_at': datetime.now(timezone.utc).isoformat(),
                'zip_size_bytes': zip_size,
                'diff_size_bytes': len(diff_content.encode('utf-8')),
            },
        )

        return {
            'scan_id': scan_id,
            'code_review_id': code_review_id,
            'job_id': job_id,
            'status': 'STARTED',
            'scan_type': 'DIFF',
            'base_ref': base_ref,
            'title': title,
            'message': 'Diff scan started. Should complete in 10-15 minutes. '
            'Use get_scan_status to check progress.',
        }

    async def start_threat_model_review(
        self,
        path: str = '.',
        specs: Optional[list[str]] = None,
        title: Optional[str] = None,
    ) -> dict:
        """Run a threat model review — analyzes source code guided by design/requirement specs.

        Uploads the current repo (overwriting prior uploads) and the provided spec
        documents (e.g., Kiro design.md / requirements.md), creates a threat model
        with the source as an asset and the specs as scope docs, then starts a job.
        """
        config = self._state.get_config()
        agent_space_id = config.get('agent_space_id')
        service_role = config.get('service_role')
        s3_bucket = config.get('threat_model_s3_bucket')

        if not agent_space_id or not service_role:
            return {'error': 'Not configured. Run setup_check and setup first.'}
        if not s3_bucket:
            return {'error': 'No threat-model S3 bucket configured. Run setup first.'}
        if not specs:
            return {
                'error': 'No specs provided. Provide at least one design/requirements doc path.'
            }

        missing = [s for s in specs if not os.path.isfile(s)]
        if missing:
            return {'error': f'Spec files not found: {", ".join(missing)}'}

        # Verify agent space still exists
        space = self._client.get_agent_space(agent_space_id)
        if not space:
            self._state.clear_config_keys('agent_space_id')
            return {'error': f'Agent space {agent_space_id} no longer exists. Run setup again.'}

        abs_path = os.path.abspath(path)
        scan_id = f'scan-{uuid.uuid4().hex[:8]}'
        title = title or f'threatmodel-{datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")}'

        # 1. Zip and upload current repo to stable per-workspace S3 key (overwrites prior)
        try:
            s3_url, zip_size = self._zip_and_upload_source(path, abs_path, s3_bucket)
        except ValueError as e:
            return {'error': str(e)}

        # 2. Upload each spec doc to a scan-specific S3 key -> scope docs
        scope_docs = []
        for i, spec in enumerate(specs):
            s3_key_spec = (
                f'security-scans/threat-models/{scan_id}/specs/{i}_{os.path.basename(spec)}'
            )
            self._client.upload_to_s3(s3_bucket, s3_key_spec, spec)
            scope_docs.append({'s3Location': f's3://{s3_bucket}/{s3_key_spec}'})

        # 3. Create threat model (source as asset, specs as scope docs)
        tm_result = self._client.create_threat_model(
            agent_space_id=agent_space_id,
            title=title,
            service_role=service_role,
            assets={'sourceCode': [{'s3Location': s3_url}]},
            scope_docs=scope_docs,
        )
        threat_model_id = tm_result['threatModelId']

        # 4. Start threat model job
        job_result = self._client.start_threat_model_job(
            agent_space_id=agent_space_id,
            threat_model_id=threat_model_id,
        )
        job_id = job_result['threatModelJobId']

        self._state.save_scan(
            scan_id,
            {
                'scan_id': scan_id,
                'threat_model_id': threat_model_id,
                'job_id': job_id,
                'agent_space_id': agent_space_id,
                'status': 'IN_PROGRESS',
                'scan_type': 'THREAT_MODEL',
                'title': title,
                'path': abs_path,
                'specs': specs,
                'started_at': datetime.now(timezone.utc).isoformat(),
                'zip_size_bytes': zip_size,
            },
        )

        return {
            'scan_id': scan_id,
            'threat_model_id': threat_model_id,
            'job_id': job_id,
            'status': 'STARTED',
            'scan_type': 'THREAT_MODEL',
            'title': title,
            'spec_count': len(specs),
            'message': 'Threat model review started. Use get_scan_status to check progress '
            'and get_scan_findings to retrieve identified threats.',
        }

    async def get_status(self, scan_id: Optional[str] = None) -> dict:
        """Get the current status of a scan."""
        scan = self._state.get_scan(scan_id)
        if not scan:
            return {'error': 'No scan found. Start one with start_security_scan.'}

        if scan.get('scan_type') == 'THREAT_MODEL':
            result = self._client.batch_get_threat_model_jobs(
                agent_space_id=scan['agent_space_id'],
                job_ids=[scan['job_id']],
            )
            jobs = result.get('threatModelJobs', [])
        else:
            result = self._client.batch_get_code_review_jobs(
                agent_space_id=scan['agent_space_id'],
                job_ids=[scan['job_id']],
            )
            jobs = result.get('codeReviewJobs', [])

        if not jobs:
            return {'error': f'Job {scan["job_id"]} not found.'}

        job = jobs[0]
        status = job.get('status', 'UNKNOWN')
        if scan.get('status') != status:
            scan['status'] = status
            self._state.save_scan(scan['scan_id'], scan)

        elapsed = ''
        if scan.get('started_at'):
            start = datetime.fromisoformat(scan['started_at'])
            elapsed = f'{int((datetime.now(timezone.utc) - start).total_seconds())}s'

        return {
            'scan_id': scan['scan_id'],
            'status': status,
            'title': scan.get('title'),
            'elapsed': elapsed,
            'steps': job.get('steps', []),
        }

    async def get_findings(
        self, scan_id: Optional[str] = None, severity: Optional[str] = None
    ) -> dict:
        """Get findings from a scan. Works during IN_PROGRESS (partial) or after COMPLETED."""
        scan = self._state.get_scan(scan_id)
        if not scan:
            return {'error': 'No scan found.'}

        # Get current status for context
        status_result = await self.get_status(scan_id=scan['scan_id'])
        scan_status = status_result.get('status', 'UNKNOWN')

        if scan.get('scan_type') == 'THREAT_MODEL':
            return self._get_threat_findings(scan, scan_status, severity)

        result = self._client.list_findings(
            agent_space_id=scan['agent_space_id'],
            code_review_job_id=scan['job_id'],
        )
        findings_summaries = result.get('findingsSummaries', [])

        if severity:
            severity_order = ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'INFORMATIONAL']
            severity_upper = severity.upper()
            if severity_upper in severity_order:
                min_idx = severity_order.index(severity_upper)
                allowed = set(severity_order[: min_idx + 1])
                findings_summaries = [
                    f for f in findings_summaries if (f.get('riskLevel') or '').upper() in allowed
                ]

        # Batch get full details (including remediationCode and codeLocations)
        finding_ids = [f['findingId'] for f in findings_summaries]
        findings = []
        if finding_ids:
            batch_result = self._client.batch_get_findings(
                agent_space_id=scan['agent_space_id'],
                finding_ids=finding_ids,
            )
            findings = [
                {
                    'findingId': f.get('findingId'),
                    'name': f.get('name'),
                    'description': f.get('description'),
                    'riskLevel': f.get('riskLevel'),
                    'riskType': f.get('riskType'),
                    'confidence': f.get('confidence'),
                    'status': f.get('status'),
                    'remediationCode': f.get('remediationCode'),
                    'codeLocations': f.get('codeLocations'),
                }
                for f in batch_result.get('findings', [])
            ]

        result = {
            'scan_id': scan['scan_id'],
            'title': scan.get('title'),
            'scan_status': scan_status,
            'total_findings': len(findings),
            'findings': findings,
        }
        if scan_status not in ('COMPLETED', 'PARTIALLY_COMPLETED'):
            result['note'] = 'Scan still in progress. More findings may appear. Check again later.'
        return result

    def _get_threat_findings(self, scan: dict, scan_status: str, severity: Optional[str]) -> dict:
        """Get threats (findings) for a threat model scan."""
        summaries = self._client.list_threats(
            agent_space_id=scan['agent_space_id'],
            threat_job_id=scan['job_id'],
        ).get('threats', [])

        if severity:
            severity_order = ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'INFORMATIONAL']
            severity_upper = severity.upper()
            if severity_upper in severity_order:
                allowed = set(severity_order[: severity_order.index(severity_upper) + 1])
                summaries = [t for t in summaries if (t.get('severity') or '').upper() in allowed]

        threat_ids = [t.get('threatId') for t in summaries if t.get('threatId')]
        threats = []
        if threat_ids:
            batch_result = self._client.batch_get_threats(
                agent_space_id=scan['agent_space_id'],
                threat_ids=threat_ids,
            )
            threats = [
                {
                    'threatId': t.get('threatId'),
                    'statement': t.get('statement'),
                    'severity': t.get('severity'),
                    'status': t.get('status'),
                    'stride': t.get('stride'),
                    'threatImpact': t.get('threatImpact'),
                    'recommendation': t.get('recommendation'),
                    'impactedAssets': t.get('impactedAssets'),
                }
                for t in batch_result.get('threats', [])
            ]

        result = {
            'scan_id': scan['scan_id'],
            'title': scan.get('title'),
            'scan_status': scan_status,
            'total_findings': len(threats),
            'findings': threats,
        }
        if scan_status not in ('COMPLETED', 'PARTIALLY_COMPLETED'):
            result['note'] = 'Scan still in progress. More threats may appear. Check again later.'
        return result

    async def stop_scan(self, scan_id: str) -> dict:
        """Stop a running scan."""
        scan = self._state.get_scan(scan_id)
        if not scan:
            return {'error': 'No scan found.'}

        if scan.get('scan_type') == 'THREAT_MODEL':
            self._client.call(
                'StopThreatModelJob',
                {
                    'agentSpaceId': scan['agent_space_id'],
                    'threatModelJobId': scan['job_id'],
                },
            )
        else:
            self._client.stop_code_review_job(
                agent_space_id=scan['agent_space_id'],
                code_review_job_id=scan['job_id'],
            )
        scan['status'] = 'STOPPED'
        self._state.save_scan(scan['scan_id'], scan)
        return {'scan_id': scan['scan_id'], 'status': 'STOPPED'}

    def _zip_code(self, path: str) -> str:
        root = Path(path).resolve()
        if not root.is_dir():
            raise ValueError(f'Path does not exist or is not a directory: {root}')
        gitignore_path = root / '.gitignore'
        matches = (
            gitignorefile.parse(str(gitignore_path))
            if gitignore_path.exists()
            else lambda _: False
        )

        tmp = tempfile.NamedTemporaryFile(suffix='.zip', delete=False)
        try:
            with zipfile.ZipFile(tmp.name, 'w', zipfile.ZIP_DEFLATED) as zf:
                for dirpath, dirnames, filenames in os.walk(root):
                    dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
                    for filename in filenames:
                        filepath = Path(dirpath) / filename
                        if filepath.is_symlink():
                            continue
                        rel_path = filepath.relative_to(root)
                        if not matches(str(filepath)) and not any(
                            filepath.match(p) for p in EXCLUDE_FILES
                        ):
                            zf.write(filepath, rel_path)
        except Exception:
            os.unlink(tmp.name)
            raise
        return tmp.name

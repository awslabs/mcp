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
# ruff: noqa: D101, D102, D103
"""Tests for path validation."""

import ntpath
import os
import pytest
import sys
import types
from awslabs.sagemaker_ai_mcp_server import path_validation
from awslabs.sagemaker_ai_mcp_server.path_validation import validate_file_read_path


@pytest.fixture
def windows_rules(monkeypatch):
    """Make validate_file_read_path use Windows path rules (ntpath) on any OS."""

    def apply(
        blocked_dirs=('C:\\Users\\me\\.aws', 'C:\\Users\\me\\.ssh'),
        realpath=ntpath.realpath,
    ):
        fake_path = types.SimpleNamespace(
            isabs=ntpath.isabs,
            expanduser=ntpath.expanduser,
            normpath=ntpath.normpath,
            normcase=ntpath.normcase,
            basename=ntpath.basename,
            realpath=realpath,
        )
        fake_os = types.SimpleNamespace(path=fake_path, sep='\\', name='nt', stat=os.stat)
        monkeypatch.setattr(path_validation, 'os', fake_os)
        monkeypatch.setattr(path_validation, '_IS_WINDOWS', True)
        monkeypatch.setattr(path_validation, '_CASE_INSENSITIVE_FS', True)
        monkeypatch.setattr(path_validation, 'BLOCKED_READ_DIRS', tuple(blocked_dirs))

    return apply


class TestValidateFileReadPath:
    """Tests for validate_file_read_path."""

    def test_valid_absolute_path(self):
        """Test that a valid absolute path is accepted and resolved."""
        result = validate_file_read_path('/tmp/test-params.json')
        assert os.path.isabs(result)

    def test_relative_path_rejected(self):
        """Test that relative paths are rejected."""
        with pytest.raises(ValueError, match='Path must be absolute'):
            validate_file_read_path('../test.json')

    def test_relative_path_with_traversal_rejected(self):
        """Test that relative paths with traversal are rejected."""
        with pytest.raises(ValueError, match='Path must be absolute'):
            validate_file_read_path('../../.aws/credentials')

    def test_dot_relative_path_rejected(self):
        """Test that dot-relative paths are rejected."""
        with pytest.raises(ValueError, match='Path must be absolute'):
            validate_file_read_path('./params.json')

    def test_aws_credentials_blocked(self):
        """Test that ~/.aws/credentials is blocked."""
        home = os.path.expanduser('~')
        with pytest.raises(ValueError, match='sensitive directory'):
            validate_file_read_path(os.path.join(home, '.aws', 'credentials'))

    def test_aws_config_blocked(self):
        """Test that ~/.aws/config is blocked."""
        home = os.path.expanduser('~')
        with pytest.raises(ValueError, match='sensitive directory'):
            validate_file_read_path(os.path.join(home, '.aws', 'config'))

    def test_ssh_directory_blocked(self):
        """Test that ~/.ssh/ files are blocked."""
        home = os.path.expanduser('~')
        with pytest.raises(ValueError, match='sensitive directory'):
            validate_file_read_path(os.path.join(home, '.ssh', 'id_rsa'))

    def test_gnupg_directory_blocked(self):
        """Test that ~/.gnupg/ files are blocked."""
        home = os.path.expanduser('~')
        with pytest.raises(ValueError, match='sensitive directory'):
            validate_file_read_path(os.path.join(home, '.gnupg', 'private-keys-v1.d'))

    def test_docker_directory_blocked(self):
        """Test that ~/.docker/ files are blocked."""
        home = os.path.expanduser('~')
        with pytest.raises(ValueError, match='sensitive directory'):
            validate_file_read_path(os.path.join(home, '.docker', 'config.json'))

    def test_etc_shadow_blocked(self):
        """Test that /etc/shadow is blocked."""
        with pytest.raises(ValueError, match='sensitive'):
            validate_file_read_path('/etc/shadow')

    def test_etc_passwd_blocked(self):
        """Test that /etc/passwd is blocked."""
        with pytest.raises(ValueError, match='sensitive'):
            validate_file_read_path('/etc/passwd')

    def test_proc_blocked(self):
        """Test that /proc/ files are blocked."""
        with pytest.raises(ValueError, match='sensitive directory'):
            validate_file_read_path('/proc/self/environ')

    def test_sensitive_filename_id_rsa_blocked(self):
        """Test that id_rsa filename is blocked regardless of directory."""
        with pytest.raises(ValueError, match='sensitive file'):
            validate_file_read_path('/tmp/id_rsa')

    def test_sensitive_filename_credentials_blocked(self):
        """Test that 'credentials' filename is blocked regardless of directory."""
        with pytest.raises(ValueError, match='sensitive file'):
            validate_file_read_path('/tmp/credentials')

    def test_sensitive_filename_env_blocked(self):
        """Test that .env filename is blocked regardless of directory."""
        with pytest.raises(ValueError, match='sensitive file'):
            validate_file_read_path('/tmp/.env')

    def test_sensitive_filename_netrc_blocked(self):
        """Test that .netrc filename is blocked regardless of directory."""
        with pytest.raises(ValueError, match='sensitive file'):
            validate_file_read_path('/tmp/.netrc')

    def test_valid_json_filename_allowed(self):
        """Test that a normal JSON file in a safe directory is allowed."""
        result = validate_file_read_path('/tmp/my-cluster-params.json')
        assert result.endswith('my-cluster-params.json')

    def test_valid_path_in_home_allowed(self):
        """Test that a normal file in home directory is allowed."""
        home = os.path.expanduser('~')
        result = validate_file_read_path(os.path.join(home, 'workspace', 'params.json'))
        assert 'workspace' in result

    def test_symlink_traversal_to_sensitive_dir_blocked(self, tmp_path):
        """Test that symlinks resolving to sensitive directories are blocked."""
        home = os.path.expanduser('~')
        aws_dir = os.path.join(home, '.aws')
        if os.path.exists(aws_dir):
            link = tmp_path / 'sneaky-link'
            link.symlink_to(aws_dir)
            with pytest.raises(ValueError, match='sensitive directory'):
                validate_file_read_path(str(link / 'credentials'))

    def test_path_with_dot_dot_in_absolute_resolves_and_validates(self):
        """Test that /tmp/../etc/passwd is resolved and blocked."""
        with pytest.raises(ValueError, match='sensitive'):
            validate_file_read_path('/tmp/../etc/passwd')

    def test_tilde_expansion(self):
        """Test that ~ paths are rejected as non-absolute."""
        with pytest.raises(ValueError, match='Path must be absolute'):
            validate_file_read_path('~/.aws/credentials')


class TestWindowsPathForms:
    r"""Windows spellings that os.path.realpath keeps, and that bypassed the blocklist.

    These tests run on any OS: they check strings, or patch os to ntpath with
    the windows_rules fixture.
    """

    @pytest.mark.parametrize(
        'path',
        [
            'C:\\Users\\me\\params.json',
            'c:\\work\\my-cluster-params.json',
            'Z:\\share\\params.json',
        ],
    )
    def test_plain_drive_paths_accepted(self, path):
        assert path_validation._is_plain_windows_drive_path(path)

    @pytest.mark.parametrize(
        'path',
        [
            # Extended-length prefix: any user can open the file this way.
            '\\\\?\\C:\\Users\\me\\.aws\\sso\\cache\\token.json',
            '//?/C:/Users/me/.aws/sso/cache/token.json',
            '\\\\?\\UNC\\localhost\\C$\\Users\\me\\.aws\\sso\\cache\\token.json',
            # Device prefix.
            '\\\\.\\C:\\Users\\me\\.aws\\sso\\cache\\token.json',
            # UNC admin shares.
            '\\\\localhost\\C$\\Users\\me\\.aws\\sso\\cache\\token.json',
            '\\\\127.0.0.1\\C$\\Users\\me\\.aws\\sso\\cache\\token.json',
            '\\\\server\\share\\params.json',
            # NT object namespace.
            '\\??\\C:\\Users\\me\\.aws\\sso\\cache\\token.json',
            # NTFS alternate data streams.
            'C:\\Users\\me\\params.json:hidden',
            'C:\\Users\\me\\.aws::$INDEX_ALLOCATION\\sso\\cache\\token.json',
            # Drive-relative and rooted forms.
            'C:params.json',
            '\\Users\\me\\params.json',
        ],
    )
    def test_prefixed_or_non_local_paths_rejected(self, path):
        assert not path_validation._is_plain_windows_drive_path(path)

    @pytest.mark.parametrize(
        'path, error',
        [
            ('C:\\Users\\me\\.aws\\sso\\cache\\token.json', 'sensitive directory'),
            ('C:\\USERS\\ME\\.AWS\\sso\\cache\\token.json', 'sensitive directory'),
            ('\\\\?\\C:\\Users\\me\\.aws\\sso\\cache\\token.json', 'local drive path'),
            ('\\\\localhost\\C$\\Users\\me\\.aws\\sso\\cache\\token.json', 'local drive path'),
            ('\\\\127.0.0.1\\C$\\Users\\me\\.ssh\\config', 'local drive path'),
            ('\\\\.\\C:\\Users\\me\\.aws\\sso\\cache\\token.json', 'local drive path'),
        ],
    )
    def test_reported_variants_blocked_with_windows_path_rules(self, windows_rules, path, error):
        """Run the reported bypass paths through ntpath, as on Windows."""
        windows_rules()
        with pytest.raises(ValueError, match=error):
            validate_file_read_path(path)

    @pytest.mark.parametrize(
        'path',
        ['C:\\Users\\me\\work\\my-cluster-params.json', 'C:/Users/me/work/my-cluster-params.json'],
    )
    def test_plain_windows_path_allowed_with_windows_path_rules(self, windows_rules, path):
        windows_rules()
        assert validate_file_read_path(path) == 'C:\\Users\\me\\work\\my-cluster-params.json'

    def test_unc_input_refused_before_realpath(self, windows_rules):
        """A UNC input is refused before realpath, which opens the path."""

        def realpath(path):
            raise AssertionError(f'realpath must not run for {path}')

        windows_rules(realpath=realpath)
        with pytest.raises(ValueError, match='local drive path'):
            validate_file_read_path('\\\\attacker.example\\share\\params.json')

    def test_mapped_drive_resolving_to_unc_refused(self, windows_rules):
        """A mapped network drive passes the input check but resolves to a UNC path."""
        windows_rules(realpath=lambda path: '\\\\fs\\home\\me\\params.json')
        with pytest.raises(ValueError, match='local drive path'):
            validate_file_read_path('H:\\params.json')


class TestCaseInsensitiveFileSystems:
    """macOS and Windows file systems ignore case, so ~/.AWS is ~/.aws."""

    def test_upper_case_sensitive_dir_blocked(self, monkeypatch):
        monkeypatch.setattr(path_validation, '_CASE_INSENSITIVE_FS', True)
        home = os.path.expanduser('~')
        with pytest.raises(ValueError, match='sensitive directory'):
            validate_file_read_path(os.path.join(home, '.AWS', 'sso', 'cache', 'token.json'))

    def test_upper_case_sensitive_file_blocked(self, monkeypatch):
        monkeypatch.setattr(path_validation, '_CASE_INSENSITIVE_FS', True)
        with pytest.raises(ValueError, match='sensitive'):
            validate_file_read_path(os.path.realpath('/etc/passwd').upper())

    def test_sensitive_filename_case_folded(self, tmp_path):
        """U+017F (long s) case-folds to s, which str.lower() does not do."""
        with pytest.raises(ValueError, match='sensitive file'):
            validate_file_read_path(str(tmp_path / '.git-credential\u017f'))


@pytest.mark.skipif(os.name == 'nt', reason='symlink_to needs elevation on Windows')
class TestSymlinkedSensitiveDir:
    """A blocked directory that is itself a symlink blocks its target too."""

    def test_target_of_symlinked_aws_dir_blocked(self, tmp_path, monkeypatch):
        home = tmp_path / 'home'
        home.mkdir()
        monkeypatch.setattr(path_validation, 'BLOCKED_READ_DIRS', (str(home / '.aws'),))
        # Create the symlink after the module was imported: the blocked
        # directories are resolved on every call, not once at import.
        real_aws = tmp_path / 'dotfiles' / 'aws'
        (real_aws / 'sso' / 'cache').mkdir(parents=True)
        (home / '.aws').symlink_to(real_aws)
        with pytest.raises(ValueError, match='sensitive directory'):
            validate_file_read_path(str(real_aws / 'sso' / 'cache' / 'token.json'))


class TestHomeDirs:
    """The blocklist covers the account's real home, not only $HOME."""

    @pytest.mark.skipif(not hasattr(os, 'getuid'), reason='no os.getuid on this OS')
    def test_password_database_home_added_when_home_env_differs(self, tmp_path, monkeypatch):
        sandbox = str(tmp_path / 'sandbox')
        real_home = str(tmp_path / 'real-home')
        fake_pwd = types.SimpleNamespace(
            getpwuid=lambda uid: types.SimpleNamespace(pw_dir=real_home)
        )
        monkeypatch.setenv('HOME', sandbox)
        monkeypatch.setitem(sys.modules, 'pwd', fake_pwd)
        assert path_validation._home_dirs() == (sandbox, real_home)

    @pytest.mark.skipif(not hasattr(os, 'getuid'), reason='no os.getuid on this OS')
    def test_same_home_listed_once(self, tmp_path, monkeypatch):
        home = str(tmp_path / 'home')
        fake_pwd = types.SimpleNamespace(getpwuid=lambda uid: types.SimpleNamespace(pw_dir=home))
        monkeypatch.setenv('HOME', home)
        monkeypatch.setitem(sys.modules, 'pwd', fake_pwd)
        assert path_validation._home_dirs() == (home,)

    def test_no_pwd_module_falls_back_to_home_env(self, tmp_path, monkeypatch):
        sandbox = str(tmp_path / 'sandbox')
        monkeypatch.setenv('HOME', sandbox)
        monkeypatch.setenv('USERPROFILE', sandbox)
        monkeypatch.setitem(sys.modules, 'pwd', None)
        assert path_validation._home_dirs() == (sandbox,)

    @pytest.mark.skipif(not hasattr(os, 'getuid'), reason='no os.getuid on this OS')
    def test_account_missing_from_password_database(self, tmp_path, monkeypatch):
        def getpwuid(uid):
            raise KeyError(uid)

        sandbox = str(tmp_path / 'sandbox')
        monkeypatch.setenv('HOME', sandbox)
        monkeypatch.setitem(sys.modules, 'pwd', types.SimpleNamespace(getpwuid=getpwuid))
        assert path_validation._home_dirs() == (sandbox,)

    @pytest.mark.skipif(os.name == 'nt', reason='Windows finds home from USERPROFILE, not pwd')
    def test_no_home_found_gives_no_literal_tilde(self, monkeypatch):
        """With no $HOME and no passwd entry, expanduser returns '~' unchanged."""

        def getpwuid(uid):
            raise KeyError(uid)

        monkeypatch.delenv('HOME', raising=False)
        monkeypatch.setitem(sys.modules, 'pwd', types.SimpleNamespace(getpwuid=getpwuid))
        assert os.path.expanduser('~') == '~'
        assert path_validation._home_dirs() == ()

    def test_blocklist_covers_every_home(self):
        for home in path_validation._home_dirs():
            for subdir in ('.aws', '.ssh', '.gnupg', '.docker'):
                assert os.path.join(home, subdir) in path_validation.BLOCKED_READ_DIRS


class TestRegularFileOnly:
    """Device files and FIFOs would hang the read or never end it."""

    def test_small_regular_file_allowed(self, tmp_path):
        params_file = tmp_path / 'params.json'
        params_file.write_text('[]')
        assert validate_file_read_path(str(params_file)) == os.path.realpath(params_file)

    @pytest.mark.skipif(not os.path.exists('/dev/zero'), reason='no /dev/zero')
    def test_dev_zero_rejected(self):
        with pytest.raises(ValueError, match='regular file'):
            validate_file_read_path('/dev/zero')

    @pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='no FIFOs on this OS')
    def test_fifo_rejected(self, tmp_path):
        fifo = tmp_path / 'params.json'
        os.mkfifo(fifo)
        with pytest.raises(ValueError, match='regular file'):
            validate_file_read_path(str(fifo))

    def test_directory_rejected(self, tmp_path):
        with pytest.raises(ValueError, match='regular file'):
            validate_file_read_path(str(tmp_path))

    def test_file_over_size_cap_rejected(self, tmp_path):
        big = tmp_path / 'params.json'
        with open(big, 'wb') as f:
            f.truncate(path_validation.MAX_READ_FILE_BYTES + 1)
        with pytest.raises(ValueError, match='larger than'):
            validate_file_read_path(str(big))

    def test_file_at_size_cap_allowed(self, tmp_path):
        params_file = tmp_path / 'params.json'
        with open(params_file, 'wb') as f:
            f.truncate(path_validation.MAX_READ_FILE_BYTES)
        assert validate_file_read_path(str(params_file)) == os.path.realpath(params_file)


@pytest.fixture
def macos_rules(monkeypatch):
    """Make validate_file_read_path apply the macOS rules on any OS."""
    monkeypatch.setattr(path_validation, '_IS_MACOS', True)
    monkeypatch.setattr(path_validation, '_CASE_INSENSITIVE_FS', True)


@pytest.mark.skipif(os.name == 'nt', reason='POSIX paths; Windows refuses them before this check')
class TestMacOSAliasPaths:
    """Firmlink (/System/Volumes/Data) and /.vol names for a file are refused on macOS."""

    @pytest.mark.parametrize(
        'path, prefix',
        [
            ('/System/Volumes/Data/Users/me/.aws/sso/cache/token.json', '/System/Volumes/Data'),
            ('/system/volumes/DATA/Users/me/.aws/sso/cache/token.json', '/System/Volumes/Data'),
            ('/System/Volumes/Data', '/System/Volumes/Data'),
            ('/.vol/16777220/12345/sso/cache/token.json', '/.vol'),
            ('/.vol/16777220/67890', '/.vol'),
            ('/.nofollow/Users/me/.aws/config', '/.nofollow'),
            ('/.resolve/1/Users/me/.aws/config', '/.resolve'),
        ],
    )
    def test_alias_paths_refused(self, macos_rules, path, prefix):
        with pytest.raises(ValueError, match=f'Path must not start with {prefix}'):
            validate_file_read_path(path)

    @pytest.mark.parametrize(
        'path',
        [
            '/Users/me/work/params.json',
            '/System/Volumes/DataBackup/params.json',
            '/.volume/params.json',
        ],
    )
    def test_other_paths_allowed(self, macos_rules, path):
        assert validate_file_read_path(path) == os.path.realpath(path)

    def test_alias_prefix_not_refused_off_macos(self, monkeypatch):
        monkeypatch.setattr(path_validation, '_IS_MACOS', False)
        path = '/System/Volumes/Data/params.json'
        assert validate_file_read_path(path) == os.path.realpath(path)

    @pytest.mark.skipif(sys.platform != 'darwin', reason='firmlinks exist only on macOS')
    def test_firmlink_home_refused_on_real_macos(self):
        """The firmlink name survives realpath and is the same folder as ~."""
        home = os.path.expanduser('~')
        alias_home = '/System/Volumes/Data' + home
        assert os.path.realpath(alias_home) == alias_home
        assert os.path.samestat(os.stat(home), os.stat(alias_home))
        with pytest.raises(ValueError, match='Path must not start with /System/Volumes/Data'):
            validate_file_read_path(os.path.join(alias_home, '.aws', 'sso', 'cache', 'x.json'))

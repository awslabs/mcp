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

"""--secret_arn parsing and the startup connection (CFG-*, STA-*)."""

import asyncio
import pytest
import sys
from awslabs.postgres_mcp_server import server
from loguru import logger
from pin_fakes import REGION, secret_arn


ARN_A = secret_arn('a')
ARN_B = secret_arn('b')


class TestParse:
    """CFG-1..CFG-5 on parse_secret_arn_args."""

    def test_keys_are_lowercased_and_stripped(self):
        """CFG-1, CFG-2."""
        assert server.parse_secret_arn_args(
            [f'ClusterA={ARN_A}', f'  Host.Example.COM ={ARN_B}  ']
        ) == {'clustera': ARN_A, 'host.example.com': ARN_B}

    def test_no_values_means_no_pins(self):
        """CFG-7."""
        assert server.parse_secret_arn_args(None) == {}
        assert server.parse_secret_arn_args([]) == {}

    @pytest.mark.parametrize('value', [ARN_A, '   ', ''])
    def test_value_without_a_target_is_rejected(self, value):
        """CFG-3."""
        with pytest.raises(server.SecretArnConfigError) as excinfo:
            server.parse_secret_arn_args([value])
        message = str(excinfo.value)
        assert '<cluster identifier or instance endpoint>=<secret ARN>' in message
        assert 'no longer supported' in message

    @pytest.mark.parametrize('value', [f'={ARN_A}', 'clustera=', ' = '])
    def test_empty_target_or_arn_is_rejected(self, value):
        """CFG-4."""
        with pytest.raises(server.SecretArnConfigError, match='must be non-empty'):
            server.parse_secret_arn_args([value])

    @pytest.mark.parametrize('second', ['clustera', 'CLUSTERA', ' ClusterA '])
    def test_duplicate_target_is_rejected_case_insensitively(self, second):
        """CFG-5."""
        with pytest.raises(server.SecretArnConfigError, match='Duplicate --secret_arn target'):
            server.parse_secret_arn_args([f'clustera={ARN_A}', f'{second}={ARN_B}'])

    def test_arn_value_keeps_its_case(self):
        """Only the target is lowercased; the ARN is used as given."""
        mixed = secret_arn('MixedCase')
        assert server.parse_secret_arn_args([f'c={mixed}']) == {'c': mixed}


def run_main(monkeypatch, *args, lifespan: bool = True):
    """Run main() with argv; mcp.run enters the real lifespan, then returns."""
    monkeypatch.setattr(sys, 'argv', ['server.py', '--region', REGION, *args])
    ran = {'count': 0}

    async def _serve():
        async with server.server_lifespan(server.mcp):
            ran['count'] += 1

    monkeypatch.setattr(
        server.mcp, 'run', (lambda: asyncio.run(_serve())) if lifespan else (lambda: None)
    )
    server.main()
    return ran['count']


@pytest.fixture
def logs():
    """Capture loguru messages."""
    captured = []
    sink = logger.add(lambda m: captured.append(str(m)), level='INFO', format='{message}')
    yield captured
    logger.remove(sink)


class TestMainArguments:
    """CFG-3..CFG-9 through main()."""

    def test_bare_arn_exits_2(self, fake_aws, monkeypatch, logs):
        """CFG-3."""
        with pytest.raises(SystemExit) as excinfo:
            run_main(monkeypatch, '--secret_arn', ARN_A)
        assert excinfo.value.code == 2
        assert any('no longer supported' in line for line in logs)

    def test_case_duplicate_exits_2(self, fake_aws, monkeypatch):
        """CFG-5."""
        with pytest.raises(SystemExit) as excinfo:
            run_main(monkeypatch, '--secret_arn', f'a={ARN_A}', '--secret_arn', f'A={ARN_B}')
        assert excinfo.value.code == 2

    def test_unreadable_pin_exits_1_naming_the_target(self, fake_aws, monkeypatch, logs):
        """CFG-6: the fake has no such secret, so GetSecretValue is denied."""
        with pytest.raises(SystemExit) as excinfo:
            run_main(monkeypatch, '--secret_arn', f'ClusterA={ARN_A}')
        assert excinfo.value.code == 1
        assert any("target 'clustera' is unreadable" in line for line in logs)

    def test_no_pins_starts(self, fake_aws, monkeypatch):
        """CFG-7."""
        assert run_main(monkeypatch) == 1
        assert server.configured_secret_arns == {}

    def test_help_describes_pins_and_the_restart(self, fake_aws, monkeypatch, capsys):
        """CFG-8, CFG-9."""
        with pytest.raises(SystemExit) as excinfo:
            run_main(monkeypatch, '--help')
        assert excinfo.value.code == 0
        out = ' '.join(capsys.readouterr().out.split())
        assert '"<target>=<secret ARN>"' in out
        assert 'requires a restart' in out
        assert 'never falls back to a default' in out
        assert 'Omit to use the port AWS reports' in out


class TestStartupConnection:
    """STA-*: the --db_type startup connection."""

    @pytest.fixture
    def env(self, fake_aws):
        """Aurora, standalone and express targets with one readable secret."""
        fake_aws.rds.add_aurora_cluster('clustera')
        fake_aws.rds.add_instance('db1', port=5433)
        fake_aws.rds.add_express_cluster('exp1')
        fake_aws.secrets.add(ARN_A, 'app_ro')
        return fake_aws

    def _cluster_args(self, method, name='ClusterA'):
        return [
            '--db_type',
            'APG',
            '--connection_method',
            method,
            '--db_cluster_arn',
            f'arn:aws:rds:{REGION}:123456789012:cluster:{name}',
            '--database',
            'postgres',
        ]

    @pytest.mark.parametrize('method', ['RDS_API', 'PG_WIRE_PROTOCOL'])
    def test_pinned_cluster_starts_and_is_validated(self, env, monkeypatch, method):
        """STA-1, STA-6, CFG-9 (RDS_API without --port)."""
        assert (
            run_main(monkeypatch, *self._cluster_args(method), '--secret_arn', f'clustera={ARN_A}')
            == 1
        )
        if method == 'RDS_API':
            assert any(c.get('sql') == server.POSTGRES_PRIVILEGE_QUERY for c in env.data_api.calls)
        else:
            assert any(sql == server.POSTGRES_PRIVILEGE_QUERY for _, sql in env.pg.queries)

    @pytest.mark.parametrize('method', ['RDS_API', 'PG_WIRE_PROTOCOL', 'PG_WIRE_IAM_PROTOCOL'])
    def test_unpinned_cluster_exits_1_cleanly(self, env, monkeypatch, logs, method):
        """STA-2."""
        with pytest.raises(SystemExit) as excinfo:
            run_main(monkeypatch, *self._cluster_args(method))
        assert excinfo.value.code == 1
        assert any(
            line.startswith("Refusing to start: No secret is pinned for 'clustera'.")
            for line in logs
        )
        assert env.secrets.calls == []

    def _instance_args(self, env):
        return [
            '--db_type',
            'RPG',
            '--connection_method',
            'PG_WIRE_PROTOCOL',
            '--db_endpoint',
            env.rds.endpoint_of('db1'),
            '--database',
            'postgres',
        ]

    def test_instance_without_cluster_arn_starts(self, env, monkeypatch):
        """STA-3: no AttributeError on the missing --db_cluster_arn."""
        host = env.rds.endpoint_of('db1')
        assert (
            run_main(monkeypatch, *self._instance_args(env), '--secret_arn', f'{host}={ARN_A}')
            == 1
        )

    def test_unpinned_instance_exits_1(self, env, monkeypatch, logs):
        """STA-4."""
        with pytest.raises(SystemExit) as excinfo:
            run_main(monkeypatch, *self._instance_args(env))
        assert excinfo.value.code == 1
        assert any('Refusing to start: No secret is pinned' in line for line in logs)

    def test_rds_api_with_port_exits_1(self, env, monkeypatch, logs):
        """PT-1 at startup."""
        with pytest.raises(SystemExit) as excinfo:
            run_main(
                monkeypatch,
                *self._cluster_args('RDS_API'),
                '--port',
                '5432',
                '--secret_arn',
                f'clustera={ARN_A}',
            )
        assert excinfo.value.code == 1
        assert any('Remove --port from the server configuration' in line for line in logs)

    @pytest.mark.parametrize('policy', ['warn', 'off', 'enforce'])
    def test_unpinned_express_iam_is_refused(self, env, monkeypatch, logs, policy):
        """STA-5: at startup this process has created no cluster, so express needs a pin."""
        args = [*self._cluster_args('PG_WIRE_IAM_PROTOCOL', 'exp1'), '--privilege_check', policy]
        with pytest.raises(SystemExit) as excinfo:
            run_main(monkeypatch, *args)
        assert excinfo.value.code == 1
        assert any("No secret is pinned for 'exp1'" in line for line in logs)

    def test_unknown_cluster_exits_1_without_a_traceback(self, env, monkeypatch, logs):
        """An AWS error for the startup target is reported plainly."""
        with pytest.raises(SystemExit) as excinfo:
            run_main(monkeypatch, *self._cluster_args('PG_WIRE_PROTOCOL', 'missing'))
        assert excinfo.value.code == 1
        assert any(
            line.startswith('Refusing to start: ') and 'DBClusterNotFoundFault' in line
            for line in logs
        )

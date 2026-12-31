import pytest
import re
from awslabs.aws_api_mcp_server.core.common.errors import CliParsingError, ProhibitedOperatorsError
from awslabs.aws_api_mcp_server.core.parser.lexer import split_cli_command


@pytest.mark.parametrize(
    'command,expected_tokens',
    [
        ('aws s3 ls', ['aws', 's3', 'ls']),
        (
            'aws cloud9 list-environments --debug',
            ['aws', 'cloud9', 'list-environments', '--debug'],
        ),
        (
            'aws cloud9 list-environments --endpoint http://a.txt',
            ['aws', 'cloud9', 'list-environments', '--endpoint', 'http://a.txt'],
        ),
        ('aws s3 ls --query "a | b"', ['aws', 's3', 'ls', '--query', 'a | b']),
        ('aws s3 ls "a;b"', ['aws', 's3', 'ls', 'a;b']),
        ('aws s3 ls my" "key', ['aws', 's3', 'ls', 'my key']),
        (
            'aws s3api list-objects-v2 --delimiter "|"',
            ['aws', 's3api', 'list-objects-v2', '--delimiter', '|'],
        ),
        (
            "aws s3api list-objects-v2 --delimiter ';'",
            ['aws', 's3api', 'list-objects-v2', '--delimiter', ';'],
        ),
        (
            "aws s3api list-objects-v2 --delimiter '&'",
            ['aws', 's3api', 'list-objects-v2', '--delimiter', '&'],
        ),
        (
            "aws s3api list-objects-v2 --delimiter '>'",
            ['aws', 's3api', 'list-objects-v2', '--delimiter', '>'],
        ),
        (
            "aws s3api list-objects-v2 --prefix '`'",
            ['aws', 's3api', 'list-objects-v2', '--prefix', '`'],
        ),
        ('aws s3 ls s3://bucket/k(1)&a.txt', ['aws', 's3', 'ls', 's3://bucket/k(1)&a.txt']),
        ('aws s3 ls --foo a<b', ['aws', 's3', 'ls', '--foo', 'a<b']),
        ('aws s3api list-buckets;ls', ['aws', 's3api', 'list-buckets;ls']),
        ('aws s3api list-buckets|cat', ['aws', 's3api', 'list-buckets|cat']),
        ('aws s3api list-buckets>out', ['aws', 's3api', 'list-buckets>out']),
        ('aws s3api list-buckets<in', ['aws', 's3api', 'list-buckets<in']),
        ('aws s3api list-buckets 2>&1', ['aws', 's3api', 'list-buckets', '2>&1']),
        ('aws s3api list-buckets |& cat', ['aws', 's3api', 'list-buckets', '|&', 'cat']),
        ('aws s3api list-buckets ;; ls', ['aws', 's3api', 'list-buckets', ';;', 'ls']),
        ('aws s3api list-buckets $(whoami)', ['aws', 's3api', 'list-buckets', '$(whoami)']),
        ('aws s3api list-buckets `whoami`', ['aws', 's3api', 'list-buckets', '`whoami`']),
        (
            'aws s3api list-buckets --prefix a;b',
            ['aws', 's3api', 'list-buckets', '--prefix', 'a;b'],
        ),
        (
            'aws s3api list-buckets --prefix "a>b"',
            ['aws', 's3api', 'list-buckets', '--prefix', 'a>b'],
        ),
        (
            'aws s3api list-buckets --prefix "$(x)"',
            ['aws', 's3api', 'list-buckets', '--prefix', '$(x)'],
        ),
        (
            "aws s3api list-buckets --prefix '`x`'",
            ['aws', 's3api', 'list-buckets', '--prefix', '`x`'],
        ),
        (
            "aws ec2 describe-instances --query 'Reservations[?State.Name==`running`] | [0]'",
            [
                'aws',
                'ec2',
                'describe-instances',
                '--query',
                'Reservations[?State.Name==`running`] | [0]',
            ],
        ),
    ],
)
def test_split_cli_command_successfully(command, expected_tokens):
    """Test that split_cli_command tokenizes valid CLI commands correctly."""
    tokens = split_cli_command(command)
    assert tokens == expected_tokens


@pytest.mark.parametrize(
    'command,error,error_args',
    [
        ('aws s3 && rm -rf', ProhibitedOperatorsError, ['&&']),
        ('aws s3 || rm -rf', ProhibitedOperatorsError, ['||']),
        ('aws s3 ls ; rm -rf', ProhibitedOperatorsError, [';']),
        ('aws s3 ls | cat', ProhibitedOperatorsError, ['|']),
        ('aws s3 ls &', ProhibitedOperatorsError, ['&']),
        ('aws s3 ls > out.txt', ProhibitedOperatorsError, ['>']),
        ('aws s3 ls >> out.txt', ProhibitedOperatorsError, ['>>']),
        ('aws s3 ls < in.txt', ProhibitedOperatorsError, ['<']),
        ('aws s3 ls my" "key ; ls', ProhibitedOperatorsError, [';']),
        ('aws s3 ls my" "key < in.txt', ProhibitedOperatorsError, ['<']),
        ('aws s3 ls 2> err.txt', ProhibitedOperatorsError, ['2>']),
        ('aws s3 ls 2>> err.txt', ProhibitedOperatorsError, ['2>>']),
        ('aws s3 ls $() x', ProhibitedOperatorsError, ['$()']),
        ('aws s3 ls ` x', ProhibitedOperatorsError, ['`']),
        ('aws s3 ls "a" | cat && x', ProhibitedOperatorsError, ['&&', '|']),
        ('', CliParsingError, None),
        ('ecs rm', CliParsingError, 'The provided CLI command is not an AWS command'),
        ('aws s3 "', CliParsingError, 'No closing quotation'),
    ],
)
def test_split_cli_command_unsuccessfully(command, error, error_args):
    """Test that split_cli_command raises errors for invalid or prohibited CLI commands."""
    message = None
    if error_args:
        message = re.escape(str(error(error_args)))
    with pytest.raises(error, match=message):
        split_cli_command(command)


@pytest.mark.parametrize('delimiter', ['|', ';', '&', '<', '>'])
def test_quoted_operator_character_values_still_translate(delimiter):
    """A quoted operator character used as an option value is translated like any other value."""
    from awslabs.aws_api_mcp_server.core.aws.driver import translate_cli_to_ir

    ir = translate_cli_to_ir(
        f"aws s3api list-objects-v2 --bucket my-bucket --delimiter '{delimiter}'"
    )

    assert not ir.validation_failures
    assert ir.command_metadata is not None

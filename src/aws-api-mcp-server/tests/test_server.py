import awslabs.aws_api_mcp_server.server as server_module
import os
import pytest
import requests
from awslabs.aws_api_mcp_server.core.common.auth import ClientIdJWTVerifier
from awslabs.aws_api_mcp_server.core.common.config import FileAccessMode, get_server_auth
from awslabs.aws_api_mcp_server.core.common.errors import AwsApiMcpError
from awslabs.aws_api_mcp_server.core.common.help_command import generate_help_document
from awslabs.aws_api_mcp_server.core.common.helpers import as_json
from awslabs.aws_api_mcp_server.core.common.models import (
    AwsCliAliasResponse,
    CallAWSResponse,
    Consent,
    Credentials,
    InterpretationResponse,
    ProgramInterpretationResponse,
)
from awslabs.aws_api_mcp_server.core.security.policy import PolicyDecision
from awslabs.aws_api_mcp_server.server import (
    _execute_single_command,
    call_aws,
    call_aws_helper,
    main,
    suggest_aws_commands,
)
from botocore.exceptions import NoCredentialsError
from fastmcp.server.auth import JWTVerifier
from fastmcp.server.elicitation import AcceptedElicitation
from tests.fixtures import TEST_CREDENTIALS, DummyCtx
from unittest.mock import AsyncMock, MagicMock, patch


@pytest.fixture(autouse=True)
def _present_security_policy_index():
    """Provide a loaded read operations index and a default-ALLOW policy decision.

    The server fails closed when the read operations index is unavailable (see the
    policy fail-open advisory), so request-path tests must run with the index
    present. Tests that exercise a specific policy decision (deny / elicit /
    read-only) override ``check_security_policy`` explicitly.
    """
    with (
        patch.object(server_module, 'READ_OPERATIONS_INDEX', MagicMock()),
        patch.object(server_module, 'check_security_policy', return_value=PolicyDecision.ALLOW),
    ):
        yield


@patch('awslabs.aws_api_mcp_server.server.os.chdir')
@patch('awslabs.aws_api_mcp_server.server.get_read_only_operations')
@patch('awslabs.aws_api_mcp_server.server.server')
def test_main_read_operations_index_load_failure(mock_server, mock_get_read_ops, mock_chdir):
    """Test main refuses to start when the read operations index fails to load.

    The read operations index is required to enforce the security policy, so a
    failure to load it must fail closed (refuse to start) rather than fail open
    (start with policy checks skipped).
    """
    mock_get_read_ops.side_effect = Exception('Failed to load operations')

    with patch('awslabs.aws_api_mcp_server.server.WORKING_DIRECTORY', '/tmp/test'):
        with patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1'):
            with patch('awslabs.aws_api_mcp_server.server.validate_aws_region'):
                # Must propagate the failure and never start serving requests
                with pytest.raises(Exception, match='Failed to load operations'):
                    main()
                mock_server.run.assert_not_called()


@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch('awslabs.aws_api_mcp_server.server.interpret_command')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
@patch('awslabs.aws_api_mcp_server.core.aws.service.is_operation_read_only')
async def test_call_aws_success(
    mock_is_operation_read_only,
    mock_translate_cli_to_ir,
    mock_validate,
    mock_interpret,
):
    """Test call_aws returns success for a valid read-only command."""
    # Create a proper ProgramInterpretationResponse mock
    mock_response = InterpretationResponse(error=None, json='{"Buckets": []}', status_code=200)

    mock_result = ProgramInterpretationResponse(
        response=mock_response,
        metadata=None,
        validation_failures=None,
        missing_context_failures=None,
        failed_constraints=None,
    )
    mock_interpret.return_value = mock_result

    mock_is_operation_read_only.return_value = True

    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'list-buckets'
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_response = MagicMock()
    mock_response.validation_failed = False
    mock_validate.return_value = mock_response

    # Execute
    result = await call_aws('aws s3api list-buckets', DummyCtx())

    # Verify - the result should be the ProgramInterpretationResponse object
    assert result == [CallAWSResponse(cli_command='aws s3api list-buckets', response=mock_result)]
    mock_translate_cli_to_ir.assert_called_once_with('aws s3api list-buckets')
    mock_validate.assert_called_once_with(mock_ir)
    mock_interpret.assert_called_once()


@patch('awslabs.aws_api_mcp_server.server.get_requests_session')
async def test_suggest_aws_commands_success(mock_get_session):
    """Test suggest_aws_commands returns suggestions for a valid query."""
    mock_suggestions = {
        'suggestions': [
            {
                'command': 'aws s3 ls',
                'confidence': 0.95,
                'description': 'List S3 buckets',
                'required_parameters': [],
            },
            {
                'command': 'aws s3api list-buckets',
                'confidence': 0.90,
                'description': 'List all S3 buckets using S3 API',
                'required_parameters': [],
            },
        ]
    }

    mock_response = MagicMock()
    mock_response.json.return_value = mock_suggestions

    mock_session = MagicMock()
    mock_session.post.return_value = mock_response
    mock_session.__enter__.return_value = mock_session
    mock_session.__exit__.return_value = None

    mock_get_session.return_value = mock_session

    result = await suggest_aws_commands('List all S3 buckets', DummyCtx())

    assert result == mock_suggestions
    mock_session.post.assert_called_once()

    # Verify the HTTP call parameters
    call_args = mock_session.post.call_args
    assert call_args[1]['json'] == {'query': 'List all S3 buckets'}
    assert call_args[1]['timeout'] == 30


async def test_suggest_aws_commands_empty_query():
    """Test suggest_aws_commands raises error for empty query."""
    with pytest.raises(AwsApiMcpError) as exc_info:
        await suggest_aws_commands('', DummyCtx())

    assert 'Empty query provided' in str(exc_info.value)


@patch('awslabs.aws_api_mcp_server.server.get_requests_session')
async def test_suggest_aws_commands_exception(mock_get_session):
    """Test suggest_aws_commands raises error when HTTPError is raised."""
    mock_response = MagicMock()
    mock_response.raise_for_status.side_effect = requests.HTTPError('404 Not Found')

    mock_session = MagicMock()
    mock_session.post.return_value = mock_response
    mock_session.__enter__.return_value = mock_session
    mock_session.__exit__.return_value = None

    mock_get_session.return_value = mock_session

    with pytest.raises(AwsApiMcpError) as exc_info:
        await suggest_aws_commands('List S3 buckets', DummyCtx())

    assert 'Failed to execute tool due to internal error' in str(exc_info.value)
    mock_response.raise_for_status.assert_called_once()
    mock_session.post.assert_called_once()


@pytest.mark.parametrize(
    'cli_command',
    [
        'aws s3 ls ; echo hi',
        'aws s3 ls | cat',
        'aws s3 ls &',
        'aws s3 ls > out.txt',
        'aws s3 ls >> out.txt',
        'aws s3 ls 2> err.txt',
        'aws s3 ls && echo hi',
    ],
)
@patch('awslabs.aws_api_mcp_server.server.execute_awscli_customization')
@patch('awslabs.aws_api_mcp_server.server.interpret_command')
async def test_call_aws_helper_rejects_bare_operator_tokens(
    mock_interpret, mock_execute, cli_command
):
    """Commands containing bare operator tokens fail in the real parser and never execute."""
    with pytest.raises(AwsApiMcpError, match='prohibited operators'):
        await call_aws_helper(
            cli_command=cli_command,
            ctx=DummyCtx(),  # type: ignore[arg-type]
            max_results=None,
            credentials=None,
        )

    mock_interpret.assert_not_called()
    mock_execute.assert_not_called()


@patch('awslabs.aws_api_mcp_server.server.execute_awscli_customization')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_helper_passes_region_to_customization(
    mock_translate_cli_to_ir,
    mock_validate,
    mock_execute,
):
    """Ensure region is forwarded to execute_awscli_customization when using customizations."""
    # Arrange IR with customization flag
    mock_command = MagicMock()
    mock_command.is_awscli_customization = True
    mock_command.is_help_operation = False
    mock_command.service_name = 's3'
    mock_command.operation_cli_name = 'ls'
    mock_ir = MagicMock()
    mock_ir.command = mock_command
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_validate.return_value = MagicMock(validation_failed=False)
    mock_execute.return_value = AwsCliAliasResponse(response='', error='')

    # Allow the operation through the policy gate (index present, decision ALLOW)
    with (
        patch('awslabs.aws_api_mcp_server.server.READ_OPERATIONS_INDEX', MagicMock()),
        patch(
            'awslabs.aws_api_mcp_server.server.check_security_policy',
            return_value=PolicyDecision.ALLOW,
        ),
    ):
        # Act
        result = await call_aws_helper(
            cli_command='aws s3 ls',
            ctx=DummyCtx(),  # type: ignore[arg-type]
            max_results=None,
            credentials=None,
            default_region='eu-west-1',
        )

    # Assert
    assert isinstance(result, AwsCliAliasResponse)
    _, kwargs = mock_execute.call_args
    assert kwargs.get('default_region_override') == 'eu-west-1'


@patch('awslabs.aws_api_mcp_server.server.interpret_command')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_helper_passes_region_to_interpret(
    mock_translate_cli_to_ir,
    mock_validate,
    mock_interpret,
):
    """Ensure region is forwarded to interpret_command for normal operations."""
    # Arrange IR without customization
    mock_command = MagicMock()
    mock_command.is_awscli_customization = False
    mock_command.is_help_operation = False
    mock_command.service_name = 's3api'
    mock_command.operation_cli_name = 'list-buckets'
    mock_ir = MagicMock()
    mock_ir.command = mock_command
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_validate.return_value = MagicMock(validation_failed=False)
    mock_interpret.return_value = ProgramInterpretationResponse(
        response=InterpretationResponse(error=None, json='{}', status_code=200),
        metadata=None,
        validation_failures=None,
        missing_context_failures=None,
        failed_constraints=None,
    )

    # Allow the operation through the policy gate (index present, decision ALLOW)
    with (
        patch('awslabs.aws_api_mcp_server.server.READ_OPERATIONS_INDEX', MagicMock()),
        patch(
            'awslabs.aws_api_mcp_server.server.check_security_policy',
            return_value=PolicyDecision.ALLOW,
        ),
    ):
        # Act
        result = await call_aws_helper(
            cli_command='aws s3api list-buckets',
            ctx=DummyCtx(),  # type: ignore[arg-type]
            max_results=None,
            credentials=None,
            default_region='eu-west-2',
        )

    # Assert
    assert isinstance(result, ProgramInterpretationResponse)
    _, kwargs = mock_interpret.call_args
    assert kwargs.get('default_region_override') == 'eu-west-2'


@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch(
    'awslabs.aws_api_mcp_server.server.check_security_policy',
    return_value=PolicyDecision.ELICIT,
)
@patch('awslabs.aws_api_mcp_server.server.interpret_command')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_with_consent_and_accept(
    mock_translate_cli_to_ir,
    mock_validate,
    mock_interpret,
    mock_check_security_policy,
):
    """Test call_aws with a mutating action the policy requires consent for (accepted)."""
    # Create a proper ProgramInterpretationResponse mock
    mock_response = InterpretationResponse(error=None, json='{"Buckets": []}', status_code=200)

    mock_result = ProgramInterpretationResponse(
        response=mock_response,
        metadata=None,
        validation_failures=None,
        missing_context_failures=None,
        failed_constraints=None,
    )
    mock_interpret.return_value = mock_result

    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'create-bucket'
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_response = MagicMock()
    mock_response.validation_failed = False
    mock_validate.return_value = mock_response

    mock_ctx = AsyncMock()
    mock_ctx.elicit.return_value = AcceptedElicitation(data=Consent(answer=True))

    # Execute
    result = await call_aws('aws s3api create-bucket --bucket somebucket', mock_ctx)

    # Verify that consent was requested
    assert result == [
        CallAWSResponse(
            cli_command='aws s3api create-bucket --bucket somebucket', response=mock_result
        )
    ]
    mock_translate_cli_to_ir.assert_called_once_with('aws s3api create-bucket --bucket somebucket')
    mock_validate.assert_called_once_with(mock_ir)
    mock_interpret.assert_called_once()
    mock_ctx.elicit.assert_called_once()


@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch(
    'awslabs.aws_api_mcp_server.server.check_security_policy',
    return_value=PolicyDecision.ELICIT,
)
@patch('awslabs.aws_api_mcp_server.server.interpret_command')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_with_consent_and_reject(
    mock_translate_cli_to_ir,
    mock_validate,
    mock_interpret,
    mock_check_security_policy,
):
    """Test call_aws with a mutating action the policy requires consent for (rejected)."""
    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'create-bucket'
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_response = MagicMock()
    mock_response.validation_failed = False
    mock_validate.return_value = mock_response

    mock_ctx = AsyncMock()
    mock_ctx.elicit.return_value = AcceptedElicitation(data=Consent(answer=False))

    # Execute and verify that consent was requested and error is returned
    result = await call_aws('aws s3api create-bucket --bucket somebucket', mock_ctx)

    assert len(result) == 1
    assert result[0].cli_command == 'aws s3api create-bucket --bucket somebucket'
    assert result[0].error is not None
    assert 'User rejected the execution of the command' in result[0].error
    mock_translate_cli_to_ir.assert_called_once_with('aws s3api create-bucket --bucket somebucket')
    mock_validate.assert_called_once_with(mock_ir)


@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch('awslabs.aws_api_mcp_server.server.interpret_command')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_without_consent(
    mock_translate_cli_to_ir,
    mock_validate,
    mock_interpret,
):
    """Test call_aws with a mutating action the policy allows without consent."""
    # Create a proper ProgramInterpretationResponse mock
    mock_response = InterpretationResponse(error=None, json='{"Buckets": []}', status_code=200)

    mock_result = ProgramInterpretationResponse(
        response=mock_response,
        metadata=None,
        validation_failures=None,
        missing_context_failures=None,
        failed_constraints=None,
    )
    mock_interpret.return_value = mock_result

    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'create-bucket'
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_response = MagicMock()
    mock_response.validation_failed = False
    mock_validate.return_value = mock_response

    # Execute
    result = await call_aws('aws s3api create-bucket --bucket somebucket', DummyCtx())

    # Verify that consent was requested
    assert result == [
        CallAWSResponse(
            cli_command='aws s3api create-bucket --bucket somebucket', response=mock_result
        )
    ]
    mock_translate_cli_to_ir.assert_called_once_with('aws s3api create-bucket --bucket somebucket')
    mock_validate.assert_called_once_with(mock_ir)
    mock_interpret.assert_called_once()


@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_validation_error_awsmcp_error(mock_translate_cli_to_ir):
    """Test call_aws returns error details for AwsApiMcpError during validation."""
    mock_error = AwsApiMcpError('Invalid command syntax')
    mock_failure = MagicMock()
    mock_failure.reason = 'Invalid command syntax'
    mock_error.as_failure = MagicMock(return_value=mock_failure)
    mock_translate_cli_to_ir.side_effect = mock_error

    # Execute and verify
    result = await call_aws('aws invalid-service invalid-operation', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws invalid-service invalid-operation'
    assert result[0].error is not None
    assert 'Invalid command syntax' in result[0].error
    mock_translate_cli_to_ir.assert_called_once_with('aws invalid-service invalid-operation')


@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_validation_error_generic_exception(mock_translate_cli_to_ir):
    """Test call_aws returns error details for generic exception during validation."""
    mock_translate_cli_to_ir.side_effect = ValueError('Generic validation error')

    # Execute and verify
    result = await call_aws('aws s3api list-buckets', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws s3api list-buckets'
    assert result[0].error is not None
    assert 'Generic validation error' in result[0].error


@patch('awslabs.aws_api_mcp_server.server.interpret_command', side_effect=NoCredentialsError())
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
@patch('awslabs.aws_api_mcp_server.core.aws.service.is_operation_read_only')
async def test_call_aws_no_credentials_error(
    mock_is_operation_read_only, mock_translate_cli_to_ir, mock_validate, mock_interpret
):
    """Test call_aws returns error when no AWS credentials are found."""
    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'list-buckets'
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_is_operation_read_only.return_value = True

    # Mock validation response
    mock_response = MagicMock()
    mock_response.validation_failed = False
    mock_validate.return_value = mock_response

    # Execute and verify
    result = await call_aws('aws s3api list-buckets', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws s3api list-buckets'
    assert result[0].error is not None
    assert 'No AWS credentials found' in result[0].error


@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch('awslabs.aws_api_mcp_server.server.interpret_command')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
@patch('awslabs.aws_api_mcp_server.core.aws.service.is_operation_read_only')
async def test_call_aws_execution_error_awsmcp_error(
    mock_is_operation_read_only,
    mock_translate_cli_to_ir,
    mock_validate,
    mock_interpret,
):
    """Test call_aws returns error details for AwsApiMcpError during execution."""
    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'list-buckets'
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_is_operation_read_only.return_value = True

    # Mock validation response
    mock_response = MagicMock()
    mock_response.validation_failed = False
    mock_validate.return_value = mock_response

    mock_error = AwsApiMcpError('Execution failed')
    mock_failure = MagicMock()
    mock_failure.reason = 'Execution failed'
    mock_error.as_failure = MagicMock(return_value=mock_failure)
    mock_interpret.side_effect = mock_error

    # Execute and verify
    result = await call_aws('aws s3api list-buckets', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws s3api list-buckets'
    assert result[0].error is not None
    assert 'Execution failed' in result[0].error


@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch('awslabs.aws_api_mcp_server.server.interpret_command')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
@patch('awslabs.aws_api_mcp_server.core.aws.service.is_operation_read_only')
async def test_call_aws_execution_error_generic_exception(
    mock_is_operation_read_only,
    mock_translate_cli_to_ir,
    mock_validate,
    mock_interpret,
):
    """Test call_aws returns error details for generic exception during execution."""
    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'list-buckets'
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_is_operation_read_only.return_value = True

    # Mock validation response
    mock_response = MagicMock()
    mock_response.validation_failed = False
    mock_validate.return_value = mock_response

    mock_interpret.side_effect = RuntimeError('Generic execution error')

    # Execute and verify
    result = await call_aws('aws s3api list-buckets', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws s3api list-buckets'
    assert result[0].error is not None
    assert 'Generic execution error' in result[0].error


async def test_call_aws_non_aws_command():
    """Test call_aws with command that doesn't start with 'aws'."""
    with patch(
        'awslabs.aws_api_mcp_server.server.translate_cli_to_ir'
    ) as mock_translate_cli_to_ir:
        mock_translate_cli_to_ir.side_effect = ValueError("Command must start with 'aws'")

        result = await call_aws('s3api list-buckets', DummyCtx())

        assert len(result) == 1
        assert result[0].cli_command == 's3api list-buckets'
        assert result[0].error is not None
        assert "Command must start with 'aws'" in result[0].error


@patch(
    'awslabs.aws_api_mcp_server.server.check_security_policy',
    return_value=PolicyDecision.DENY,
)
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_when_operation_is_not_allowed(
    mock_translate_cli_to_ir,
    mock_validate,
    mock_check_security_policy,
):
    """Test call_aws returns error when the security policy denies the operation."""
    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'list-buckets'
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    # Mock validation response
    mock_response = MagicMock()
    mock_response.validation_failed = False
    mock_validate.return_value = mock_response

    # Execute and verify
    result = await call_aws('aws s3api list-buckets', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws s3api list-buckets'
    assert result[0].error is not None
    assert 'Execution of this operation is denied by security policy.' in result[0].error


@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_validation_failures(mock_translate_cli_to_ir, mock_validate):
    """Test call_aws returns error for validation failures."""
    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'list-buckets'
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    # Mock validation response with validation failures
    mock_response = MagicMock()
    mock_response.validation_failures = ['Invalid parameter value']
    mock_response.failed_constraints = None
    mock_response.validation_failed = True
    mock_response.model_dump_json.return_value = (
        '{"validation_failures": ["Invalid parameter value"]}'
    )
    mock_validate.return_value = mock_response

    # Execute and verify
    result = await call_aws('aws s3api list-buckets', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws s3api list-buckets'
    assert result[0].error is not None
    assert 'Invalid parameter value' in result[0].error
    mock_translate_cli_to_ir.assert_called_once_with('aws s3api list-buckets')
    mock_validate.assert_called_once_with(mock_ir)


@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_failed_constraints(mock_translate_cli_to_ir, mock_validate):
    """Test call_aws returns error for failed constraints."""
    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'list-buckets'
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    # Mock validation response with failed constraints
    mock_response = MagicMock()
    mock_response.validation_failures = None
    mock_response.failed_constraints = ['Resource limit exceeded']
    mock_response.validation_failed = True
    mock_response.model_dump_json.return_value = (
        '{"failed_constraints": ["Resource limit exceeded"]}'
    )
    mock_validate.return_value = mock_response

    # Execute and verify
    result = await call_aws('aws s3api list-buckets', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws s3api list-buckets'
    assert result[0].error is not None
    assert 'Resource limit exceeded' in result[0].error
    mock_translate_cli_to_ir.assert_called_once_with('aws s3api list-buckets')
    mock_validate.assert_called_once_with(mock_ir)


@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_both_validation_failures_and_constraints(
    mock_translate_cli_to_ir, mock_validate
):
    """Test call_aws returns error for both validation failures and failed constraints."""
    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'list-buckets'
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    # Mock validation response with both validation failures and failed constraints
    mock_response = MagicMock()
    mock_response.validation_failures = ['Invalid parameter value']
    mock_response.failed_constraints = ['Resource limit exceeded']
    mock_response.validation_failed = True
    mock_response.model_dump_json.return_value = '{"validation_failures": ["Invalid parameter value"], "failed_constraints": ["Resource limit exceeded"]}'
    mock_validate.return_value = mock_response

    # Execute and verify
    result = await call_aws('aws s3api list-buckets', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws s3api list-buckets'
    assert result[0].error is not None
    error_msg = result[0].error
    assert 'Invalid parameter value' in error_msg
    assert 'Resource limit exceeded' in error_msg
    mock_translate_cli_to_ir.assert_called_once_with('aws s3api list-buckets')
    mock_validate.assert_called_once_with(mock_ir)


@patch('awslabs.aws_api_mcp_server.server.execute_awscli_customization')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
@patch('awslabs.aws_api_mcp_server.core.aws.service.is_operation_read_only')
async def test_call_aws_awscli_customization_success(
    mock_is_operation_read_only,
    mock_translate_cli_to_ir,
    mock_validate,
    mock_execute_awscli_customization,
):
    """Test call_aws returns success response for AWS CLI customization command."""
    mock_ir = MagicMock()
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = True
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_is_operation_read_only.return_value = True

    mock_response = MagicMock()
    mock_response.validation_failed = False
    mock_validate.return_value = mock_response

    expected_response = AwsCliAliasResponse(response='Command executed successfully', error=None)
    mock_execute_awscli_customization.return_value = expected_response

    result = await call_aws('aws configure list', DummyCtx())

    assert result == [
        CallAWSResponse(cli_command='aws configure list', response=expected_response)
    ]
    mock_translate_cli_to_ir.assert_called_once_with('aws configure list')
    mock_validate.assert_called_once_with(mock_ir)
    mock_execute_awscli_customization.assert_called_once_with(
        'aws configure list',
        mock_ir.command,
        credentials=None,
        default_region_override=None,
    )


@patch('awslabs.aws_api_mcp_server.server.execute_awscli_customization')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
@patch('awslabs.aws_api_mcp_server.core.aws.service.is_operation_read_only')
async def test_call_aws_awscli_customization_error(
    mock_is_operation_read_only,
    mock_translate_cli_to_ir,
    mock_validate,
    mock_execute_awscli_customization,
):
    """Test call_aws handles error response from AWS CLI customization command."""
    mock_ir = MagicMock()
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = True
    mock_ir.command.is_help_operation = False
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_is_operation_read_only.return_value = True

    mock_response = MagicMock()
    mock_response.validation_failed = False
    mock_validate.return_value = mock_response

    mock_execute_awscli_customization.side_effect = AwsApiMcpError(
        "Error while executing 'aws configure list': Configuration file not found"
    )

    result = await call_aws('aws configure list', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws configure list'
    assert result[0].error is not None
    assert 'Configuration file not found' in result[0].error
    mock_translate_cli_to_ir.assert_called_once_with('aws configure list')
    mock_validate.assert_called_once_with(mock_ir)
    mock_execute_awscli_customization.assert_called_once_with(
        'aws configure list',
        mock_ir.command,
        credentials=None,
        default_region_override=None,
    )


@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', None)
@patch('awslabs.aws_api_mcp_server.server.WORKING_DIRECTORY', '/tmp')
def test_main_missing_aws_region():
    """Test main function raises ValueError when AWS_REGION environment variable is not set."""
    with pytest.raises(ValueError, match=r'AWS_REGION environment variable is not defined.'):
        main()


@patch('awslabs.aws_api_mcp_server.server.os.chdir')
@patch('awslabs.aws_api_mcp_server.server.server')
@patch('awslabs.aws_api_mcp_server.server.get_read_only_operations')
@patch('awslabs.aws_api_mcp_server.server.READ_OPERATIONS_ONLY_MODE', True)
@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch('awslabs.aws_api_mcp_server.server.WORKING_DIRECTORY', '/tmp')
@patch('awslabs.aws_api_mcp_server.server.TRANSPORT', 'stdio')
def test_main_success_with_read_only_mode(
    mock_get_read_only_operations,
    mock_server,
    mock_chdir,
):
    """Test main function executes successfully with read-only mode enabled."""
    mock_read_operations = MagicMock()
    mock_get_read_only_operations.return_value = mock_read_operations
    mock_server.run = MagicMock()

    main()

    mock_chdir.assert_called_once_with('/tmp')
    mock_get_read_only_operations.assert_called_once()
    mock_server.run.assert_called_once_with(transport='stdio')


@patch('awslabs.aws_api_mcp_server.server.os.chdir')
@patch('awslabs.aws_api_mcp_server.server.server')
@patch('awslabs.aws_api_mcp_server.server.get_read_only_operations')
@patch('awslabs.aws_api_mcp_server.server.READ_OPERATIONS_ONLY_MODE', True)
@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch('awslabs.aws_api_mcp_server.server.WORKING_DIRECTORY', '/tmp')
@patch('awslabs.aws_api_mcp_server.server.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.server.HOST', '0.0.0.0')
@patch('awslabs.aws_api_mcp_server.server.PORT', 8080)
@patch('awslabs.aws_api_mcp_server.server.STATELESS_HTTP', True)
@patch('awslabs.aws_api_mcp_server.server.ALLOWED_HOSTS', 'my-mcp-server.example.com,localhost')
@patch('awslabs.aws_api_mcp_server.server.ALLOWED_ORIGINS', 'https://my-mcp-server.example.com')
def test_main_success_with_http_transport(
    mock_get_read_only_operations,
    mock_server,
    mock_chdir,
):
    """Test main function executes successfully with HTTP transport (else branch)."""
    mock_read_operations = MagicMock()
    mock_get_read_only_operations.return_value = mock_read_operations
    mock_server.run = MagicMock()

    main()

    mock_chdir.assert_called_once_with('/tmp')
    mock_get_read_only_operations.assert_called_once()
    mock_server.run.assert_called_once_with(
        transport='streamable-http',
        host='0.0.0.0',
        port=8080,
        stateless_http=True,
        allowed_hosts=['my-mcp-server.example.com', 'localhost'],
        allowed_origins=['https://my-mcp-server.example.com'],
    )


@patch('awslabs.aws_api_mcp_server.server.server')
@patch('awslabs.aws_api_mcp_server.server.os.chdir')
@patch('awslabs.aws_api_mcp_server.server.get_read_only_operations')
@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch('awslabs.aws_api_mcp_server.server.WORKING_DIRECTORY', '/tmp')
@patch('awslabs.aws_api_mcp_server.server.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.server.HOST', '127.0.0.1')
@patch('awslabs.aws_api_mcp_server.server.PORT', 8443)
@patch('awslabs.aws_api_mcp_server.server.STATELESS_HTTP', False)
@patch('awslabs.aws_api_mcp_server.server.ALLOWED_HOSTS', 'localhost')
@patch('awslabs.aws_api_mcp_server.server.ALLOWED_ORIGINS', 'localhost')
@patch(
    'awslabs.aws_api_mcp_server.server.SSL_CONFIG',
    {'ssl_certfile': '/certs/cert.pem', 'ssl_keyfile': '/certs/key.pem'},
)
def test_main_http_transport_with_tls(mock_get_read_only_operations, mock_chdir, mock_server):
    """Test the TLS cert and key are handed to uvicorn when configured."""
    mock_server.run = MagicMock()

    main()

    mock_server.run.assert_called_once_with(
        transport='streamable-http',
        host='127.0.0.1',
        port=8443,
        stateless_http=False,
        allowed_hosts=['localhost'],
        allowed_origins=['localhost'],
        uvicorn_config={'ssl_certfile': '/certs/cert.pem', 'ssl_keyfile': '/certs/key.pem'},
    )


@patch('awslabs.aws_api_mcp_server.server.logger')
@patch('awslabs.aws_api_mcp_server.server.server')
@patch('awslabs.aws_api_mcp_server.server.os.chdir')
@patch('awslabs.aws_api_mcp_server.server.get_read_only_operations')
@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch('awslabs.aws_api_mcp_server.server.WORKING_DIRECTORY', '/tmp')
@patch('awslabs.aws_api_mcp_server.server.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.server.HOST', '0.0.0.0')
@patch('awslabs.aws_api_mcp_server.server.SSL_CONFIG', {})
def test_main_http_transport_warns_without_tls_on_non_loopback(
    mock_get_read_only_operations, mock_chdir, mock_server, mock_logger
):
    """Test a clear-text warning is logged for non-loopback binds without TLS."""
    mock_server.run = MagicMock()

    main()

    assert any('without TLS' in str(call.args[0]) for call in mock_logger.warning.call_args_list)
    assert 'uvicorn_config' not in mock_server.run.call_args.kwargs


@patch('awslabs.aws_api_mcp_server.server.os.chdir')
@patch('awslabs.aws_api_mcp_server.server.get_read_only_operations')
@patch('awslabs.aws_api_mcp_server.server.READ_OPERATIONS_ONLY_MODE', True)
@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch('awslabs.aws_api_mcp_server.server.WORKING_DIRECTORY', '/tmp')
@patch('awslabs.aws_api_mcp_server.server.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.server.HOST', '0.0.0.0')
@patch('awslabs.aws_api_mcp_server.server.PORT', 8080)
@patch('awslabs.aws_api_mcp_server.server.STATELESS_HTTP', True)
@patch('awslabs.aws_api_mcp_server.server.ALLOWED_HOSTS', '*')
@patch('awslabs.aws_api_mcp_server.server.ALLOWED_ORIGINS', '*')
def test_main_http_transport_allowed_hosts_reach_fastmcp_guard(
    mock_get_read_only_operations,
    mock_chdir,
):
    """Test AWS_API_MCP_ALLOWED_HOSTS is honoured by FastMCP's own Host header guard (#4507).

    FastMCP 3.x only accepts loopback Host headers unless ``allowed_hosts`` is passed to
    ``run()``. Build the HTTP app with exactly the keyword arguments ``main()`` hands to
    ``server.run()`` and check that a request carrying a real DNS name is not rejected
    with ``421 Misdirected Request`` when the server is bound to ``0.0.0.0``. Each request
    also carries a cross origin ``Origin`` header so the ``allowed_origins`` side of the
    guard is exercised too; FastMCP falls back to loopback only origins when that
    argument is missing, which would reject the request.
    """
    mock_get_read_only_operations.return_value = MagicMock()
    initialize_request = {
        'jsonrpc': '2.0',
        'id': 1,
        'method': 'initialize',
        'params': {
            'protocolVersion': '2025-06-18',
            'capabilities': {},
            'clientInfo': {'name': 'test', 'version': '0.0.1'},
        },
    }
    status_by_host = {}

    def run_against_test_client(transport, host, port, stateless_http, **run_kwargs):
        from starlette.testclient import TestClient

        app = server_module.server.http_app(
            transport=transport, stateless_http=stateless_http, **run_kwargs
        )
        with TestClient(app, base_url=f'http://{host}:{port}') as client:
            for host_header in ('localhost', 'my-mcp-server.example.com'):
                response = client.post(
                    '/mcp',
                    json=initialize_request,
                    headers={
                        'Host': host_header,
                        'Origin': 'https://console.example.net',
                        'Accept': 'application/json, text/event-stream',
                    },
                )
                status_by_host[host_header] = response.status_code

    with patch.object(server_module.server, 'run', side_effect=run_against_test_client):
        main()

    assert status_by_host == {'localhost': 200, 'my-mcp-server.example.com': 200}


@patch('awslabs.aws_api_mcp_server.core.common.config.ENABLE_AGENT_SCRIPTS', True)
async def test_get_execution_plan_is_available_when_env_var_is_set():
    """Test get_execution_plan returns script content when script exists."""
    # Re-import the server module to ensure the tool is registered
    import awslabs.aws_api_mcp_server.server
    import importlib

    importlib.reload(awslabs.aws_api_mcp_server.server)

    from awslabs.aws_api_mcp_server.server import server

    tools = await server.list_tools()
    tool_names = [tool.name for tool in tools]
    assert 'get_execution_plan' in tool_names


@patch('awslabs.aws_api_mcp_server.core.common.config.ENABLE_AGENT_SCRIPTS', False)
async def test_get_execution_plan_is_available_when_env_var_is_not_set():
    """Test get_execution_plan returns script content when script exists."""
    # Re-import the server module to ensure the tool is not registered
    import awslabs.aws_api_mcp_server.server
    import importlib

    importlib.reload(awslabs.aws_api_mcp_server.server)

    from awslabs.aws_api_mcp_server.server import server

    tools = await server.list_tools()
    tool_names = [tool.name for tool in tools]
    assert 'get_execution_plan' not in tool_names


@patch('awslabs.aws_api_mcp_server.core.common.config.ENABLE_AGENT_SCRIPTS', True)
async def test_get_execution_plan_script_not_found():
    """Test get_execution_plan returns error when script does not exist."""
    # Re-import the server module to ensure the function is defined
    import awslabs.aws_api_mcp_server.server
    import importlib

    importlib.reload(awslabs.aws_api_mcp_server.server)

    from awslabs.aws_api_mcp_server.server import get_execution_plan

    # Mock the AGENT_SCRIPTS_MANAGER after reloading
    with patch(
        'awslabs.aws_api_mcp_server.server.AGENT_SCRIPTS_MANAGER'
    ) as mock_agent_scripts_manager:
        mock_agent_scripts_manager.get_script.return_value = None

        with pytest.raises(AwsApiMcpError) as exc_info:
            await get_execution_plan('non-existent-script', DummyCtx())

        assert 'Script non-existent-script not found' in str(exc_info.value)
        mock_agent_scripts_manager.get_script.assert_called_once_with('non-existent-script')


@patch('awslabs.aws_api_mcp_server.core.common.config.ENABLE_AGENT_SCRIPTS', True)
async def test_get_execution_plan_exception_handling():
    """Test get_execution_plan handles exceptions properly."""
    # Re-import the server module to ensure the function is defined
    import awslabs.aws_api_mcp_server.server
    import importlib

    importlib.reload(awslabs.aws_api_mcp_server.server)

    from awslabs.aws_api_mcp_server.server import get_execution_plan

    # Mock the AGENT_SCRIPTS_MANAGER after reloading
    with patch(
        'awslabs.aws_api_mcp_server.server.AGENT_SCRIPTS_MANAGER'
    ) as mock_agent_scripts_manager:
        mock_agent_scripts_manager.get_script.side_effect = Exception('Test exception')

        with pytest.raises(AwsApiMcpError) as exc_info:
            await get_execution_plan('test-script', DummyCtx())

        assert 'Test exception' in str(exc_info.value)


# Tests for call_aws_helper function
@patch('awslabs.aws_api_mcp_server.server.interpret_command')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_helper_with_credentials(mock_translate, mock_validate, mock_interpret):
    """Test call_aws_helper passes credentials to interpret_command."""
    test_credentials = Credentials(**TEST_CREDENTIALS)

    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'list-buckets'
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_translate.return_value = mock_ir

    mock_validation = MagicMock()
    mock_validation.validation_failed = False
    mock_validate.return_value = mock_validation

    mock_response = MagicMock()
    mock_interpret.return_value = mock_response

    result = await call_aws_helper(
        'aws s3api list-buckets',
        AsyncMock(),
        credentials=test_credentials,
    )

    mock_interpret.assert_called_once_with(
        cli_command='aws s3api list-buckets',
        max_results=None,
        credentials=test_credentials,
        default_region_override=None,
    )
    assert result == mock_response


@patch('awslabs.aws_api_mcp_server.server.interpret_command')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_helper_without_credentials(mock_translate, mock_validate, mock_interpret):
    """Test call_aws_helper works without credentials."""
    # Mock IR with command metadata
    mock_ir = MagicMock()
    mock_ir.command_metadata = MagicMock()
    mock_ir.command_metadata.service_sdk_name = 's3api'
    mock_ir.command_metadata.operation_sdk_name = 'list-buckets'
    mock_ir.command.is_awscli_customization = False  # Ensure interpret_command is called
    mock_ir.command.is_help_operation = False
    mock_translate.return_value = mock_ir

    mock_validation = MagicMock()
    mock_validation.validation_failed = False
    mock_validate.return_value = mock_validation

    mock_response = MagicMock()
    mock_interpret.return_value = mock_response

    result = await call_aws_helper(
        'aws s3api list-buckets',
        AsyncMock(),
        credentials=None,
    )

    mock_interpret.assert_called_once_with(
        cli_command='aws s3api list-buckets',
        max_results=None,
        credentials=None,
        default_region_override=None,
    )
    assert result == mock_response


@patch('awslabs.aws_api_mcp_server.server.call_aws_helper')
async def test_call_aws_delegates_to_helper(mock_call_aws_helper):
    """Test call_aws delegates to call_aws_helper with None credentials."""
    mock_response = ProgramInterpretationResponse(
        response=InterpretationResponse(error=None, json='{"Buckets": []}', status_code=200),
        metadata=None,
        validation_failures=None,
        missing_context_failures=None,
        failed_constraints=None,
    )
    mock_call_aws_helper.return_value = mock_response

    ctx = DummyCtx()

    result = await call_aws('aws s3api list-buckets', ctx)

    mock_call_aws_helper.assert_called_once_with('aws s3api list-buckets', ctx, None, None)
    assert result == [
        CallAWSResponse(cli_command='aws s3api list-buckets', response=mock_response)
    ]


@patch('awslabs.aws_api_mcp_server.server.call_aws_helper')
async def test_call_aws_runs_multiple_commands(mock_call_aws_helper):
    """Test call_aws returns success for multiple commands."""
    # Create a proper ProgramInterpretationResponse mock
    mock_response = InterpretationResponse(error=None, json='{"Buckets": []}', status_code=200)

    mock_result = ProgramInterpretationResponse(
        response=mock_response,
        metadata=None,
        validation_failures=None,
        missing_context_failures=None,
        failed_constraints=None,
    )
    mock_call_aws_helper.return_value = mock_result

    # Execute
    result = await call_aws(['aws s3api list-buckets', 'aws ec2 describe-instances'], DummyCtx())

    # Verify - the result should be the ProgramInterpretationResponse object
    assert len(result) == 2
    assert result[0] == CallAWSResponse(cli_command='aws s3api list-buckets', response=mock_result)
    assert result[1] == CallAWSResponse(
        cli_command='aws ec2 describe-instances', response=mock_result
    )


@patch('awslabs.aws_api_mcp_server.core.aws.service.get_active_regions')
@patch('awslabs.aws_api_mcp_server.server.call_aws_helper')
async def test_call_aws_wildcard_region_expansion(mock_call_aws_helper, mock_get_active_regions):
    """Test call_aws expands wildcard regions correctly."""
    mock_get_active_regions.return_value = ['us-east-1', 'us-west-2']

    mock_response = InterpretationResponse(error=None, json='{"Buckets": []}', status_code=200)
    mock_result = ProgramInterpretationResponse(
        response=mock_response,
        metadata=None,
        validation_failures=None,
        missing_context_failures=None,
        failed_constraints=None,
    )
    mock_call_aws_helper.return_value = mock_result

    result = await call_aws('aws s3api list-buckets --region *', DummyCtx())

    assert len(result) == 2
    assert result[0] == CallAWSResponse(
        cli_command='aws s3api list-buckets --region us-east-1', response=mock_result
    )
    assert result[1] == CallAWSResponse(
        cli_command='aws s3api list-buckets --region us-west-2', response=mock_result
    )


async def test_call_aws_mixed_valid_invalid_commands():
    """Test call_aws with one valid and one invalid command."""

    def mock_helper_side_effect(cmd, ctx, max_results, credentials):
        if 'invalid-service' in cmd:
            raise ValueError('Invalid service name')
        return ProgramInterpretationResponse(
            response=InterpretationResponse(error=None, json='{"Buckets": []}', status_code=200),
            metadata=None,
            validation_failures=None,
            missing_context_failures=None,
            failed_constraints=None,
        )

    with patch(
        'awslabs.aws_api_mcp_server.server.call_aws_helper', side_effect=mock_helper_side_effect
    ):
        result = await call_aws(
            ['aws s3api list-buckets', 'aws invalid-service invalid-operation'], DummyCtx()
        )

    assert len(result) == 2
    assert result[0].cli_command == 'aws s3api list-buckets'
    assert result[0].response is not None
    assert result[0].error is None

    assert result[1].cli_command == 'aws invalid-service invalid-operation'
    assert result[1].response is None
    assert result[1].error == 'Invalid service name'


async def test_call_aws_exceeds_max_batch_commands():
    """Test call_aws with more than MAX_BATCH_COMMANDS."""
    from awslabs.aws_api_mcp_server.core.common.config import MAX_BATCH_COMMANDS

    commands = [
        f'aws s3api list-buckets --region us-east-{i}' for i in range(MAX_BATCH_COMMANDS + 1)
    ]

    with pytest.raises(
        AwsApiMcpError,
        match=f'Number of batch commands exceeds the maximum limit of {MAX_BATCH_COMMANDS}',
    ):
        await call_aws(commands, DummyCtx())


async def test_call_aws_expand_regions_exception():
    """Test call_aws when expand_regions_if_needed raises AwsRegionResolutionError."""
    from awslabs.aws_api_mcp_server.core.common.errors import AwsRegionResolutionError

    with patch(
        'awslabs.aws_api_mcp_server.server.expand_regions_if_needed',
        side_effect=AwsRegionResolutionError('Region expansion failed', 'test-profile'),
    ):
        result = await call_aws('aws s3api list-buckets --region *', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws s3api list-buckets --region *'
    assert result[0].response is None
    assert result[0].error is not None
    assert 'Region expansion failed' in result[0].error


@pytest.mark.parametrize(
    'service, operation',
    [
        ('s3', 'ls'),
        ('s3api', 'list-buckets'),
        ('ec2', 'describe-instances'),
        ('lambda', 'list-functions'),
        ('dynamodb', 'list-tables'),
        ('iam', 'get-user'),
        ('cloudwatch', 'get-metric-data'),
        ('apigateway', 'get-rest-apis'),
        ('rds', 'describe-db-instances'),
        ('sns', 'list-topics'),
        ('sqs', 'list-queues'),
        ('sts', 'get-caller-identity'),
        ('cloudformation', 'describe-stacks'),
        ('kms', 'list-keys'),
        ('elasticbeanstalk', 'describe-environments'),
        ('organizations', 'list-accounts'),
        ('ec2', 'describe-volumes'),
        ('ecs', 'list-clusters'),
        ('efs', 'describe-file-systems'),
        ('route53', 'list-hosted-zones'),
        ('lightsail', 'get-instances'),
    ],
)
async def test_call_aws_help_command_success(service, operation):
    """Test call_aws returns success response for help command."""
    help_document = generate_help_document(service, operation)
    assert help_document is not None
    expected_response = ProgramInterpretationResponse(
        response=InterpretationResponse(error=None, json=as_json(help_document), status_code=200),
        metadata=None,
        validation_failures=None,
        missing_context_failures=None,
        failed_constraints=None,
    )
    result = await call_aws(f'aws {service} {operation} help', DummyCtx())

    assert result == [
        CallAWSResponse(cli_command=f'aws {service} {operation} help', response=expected_response)
    ]


@patch('awslabs.aws_api_mcp_server.server.get_help_document')
@patch('awslabs.aws_api_mcp_server.server.validate')
@patch('awslabs.aws_api_mcp_server.server.translate_cli_to_ir')
async def test_call_aws_help_command_failure(
    mock_translate_cli_to_ir,
    mock_validate,
    mock_get_help_document,
):
    """Test call_aws raises error when help command fails."""
    mock_ir = MagicMock()
    mock_ir.command = MagicMock()
    mock_ir.command.is_awscli_customization = False
    mock_ir.command.is_help_operation = True
    mock_translate_cli_to_ir.return_value = mock_ir

    mock_response = MagicMock()
    mock_response.validation_failed = False
    mock_validate.return_value = mock_response

    mock_get_help_document.side_effect = AwsApiMcpError('Failed to generate help document')

    result = await call_aws('aws non-existing-service non-existing-operation help', DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == 'aws non-existing-service non-existing-operation help'
    assert result[0].error is not None
    assert 'Failed to generate help document' in result[0].error
    mock_translate_cli_to_ir.assert_called_once_with(
        'aws non-existing-service non-existing-operation help'
    )
    mock_validate.assert_called_once_with(mock_ir)
    mock_get_help_document.assert_called_once()


# Tests for get_server_auth function
@patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'stdio')
def test_get_server_auth_non_streamable_http():
    """Test get_server_auth returns early when TRANSPORT is not 'streamable-http'."""
    auth_provider = get_server_auth()

    assert auth_provider is None


@patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_TYPE', 'no-auth')
def test_get_server_auth_streamable_http_no_auth():
    """Test get_server_auth with streamable-http transport but no-auth."""
    auth_provider = get_server_auth()

    assert auth_provider is None


@patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_TYPE', None)
def test_get_server_auth_auth_type_not_set():
    """Test get_server_auth raises ValueError when AUTH_TYPE is not set for streamable-http."""
    with pytest.raises(
        ValueError,
        match='TRANSPORT="streamable-http" requires the following environment variable to be set: AUTH_TYPE to `no-auth` or `oauth`',
    ):
        get_server_auth()


@patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_TYPE', 'invalid-auth-type')
def test_get_server_auth_invalid_auth_type():
    """Test get_server_auth raises ValueError when AUTH_TYPE has invalid value for streamable-http."""
    with pytest.raises(
        ValueError,
        match='TRANSPORT="streamable-http" requires the following environment variable to be set: AUTH_TYPE to `no-auth` or `oauth`',
    ):
        get_server_auth()


@patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_TYPE', 'oauth')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_ISSUER', None)
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_JWKS_URI', 'https://example.com/jwks')
def test_get_server_auth_oauth_missing_issuer():
    """Test get_server_auth raises ValueError when AUTH_ISSUER is missing for oauth."""
    with pytest.raises(
        ValueError,
        match='AUTH_TYPE="oauth" requires the following environment variables to be set: AUTH_ISSUER and AUTH_JWKS_URI',
    ):
        get_server_auth()


@patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_TYPE', 'oauth')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_ISSUER', 'https://issuer.example.com')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_JWKS_URI', None)
def test_get_server_auth_oauth_missing_jwks_uri():
    """Test get_server_auth raises ValueError when AUTH_JWKS_URI is missing for oauth."""
    with pytest.raises(
        ValueError,
        match='AUTH_TYPE="oauth" requires the following environment variables to be set: AUTH_ISSUER and AUTH_JWKS_URI',
    ):
        get_server_auth()


@patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_TYPE', 'oauth')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_ISSUER', None)
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_JWKS_URI', None)
def test_get_server_auth_oauth_missing_both():
    """Test get_server_auth raises ValueError when both AUTH_ISSUER and AUTH_JWKS_URI are missing for oauth."""
    with pytest.raises(
        ValueError,
        match='AUTH_TYPE="oauth" requires the following environment variables to be set: AUTH_ISSUER and AUTH_JWKS_URI',
    ):
        get_server_auth()


@patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_TYPE', 'oauth')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_ISSUER', 'https://issuer.example.com')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_JWKS_URI', 'https://example.com/jwks')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_AUDIENCE', None)
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_CLIENT_ID', None)
def test_get_server_auth_oauth_missing_audience_and_client_id():
    """Test get_server_auth raises ValueError when no expected recipient is configured."""
    with pytest.raises(
        ValueError,
        match='AUTH_TYPE="oauth" requires one of the following environment variables to be set: AUTH_AUDIENCE, or AUTH_CLIENT_ID',
    ):
        get_server_auth()


@patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_TYPE', 'oauth')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_ISSUER', 'https://issuer.example.com')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_JWKS_URI', 'https://example.com/jwks')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_AUDIENCE', 'my-mcp-server')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_CLIENT_ID', None)
def test_get_server_auth_oauth_valid():
    """Test get_server_auth with valid oauth configuration."""
    auth_provider = get_server_auth()

    assert isinstance(auth_provider, JWTVerifier)

    # Verify the JWTVerifier is configured correctly
    assert auth_provider.issuer == 'https://issuer.example.com'
    assert auth_provider.jwks_uri == 'https://example.com/jwks'
    assert auth_provider.audience == 'my-mcp-server'


@patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'streamable-http')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_TYPE', 'oauth')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_ISSUER', 'https://issuer.example.com')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_JWKS_URI', 'https://example.com/jwks')
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_AUDIENCE', None)
@patch('awslabs.aws_api_mcp_server.core.common.config.AUTH_CLIENT_ID', 'my-client-id')
def test_get_server_auth_oauth_client_id():
    """Test get_server_auth validates the client ID claim when AUTH_CLIENT_ID is set."""
    auth_provider = get_server_auth()

    assert isinstance(auth_provider, ClientIdJWTVerifier)
    assert auth_provider.client_id == 'my-client-id'
    assert auth_provider.issuer == 'https://issuer.example.com'
    assert auth_provider.audience is None


@patch('awslabs.aws_api_mcp_server.server.call_aws_helper')
async def test_execute_single_command_success(mock_call_aws_helper):
    """Test _execute_single_command with successful execution."""
    mock_response = ProgramInterpretationResponse(
        response=InterpretationResponse(error=None, json='{"Buckets": []}', status_code=200)
    )
    mock_call_aws_helper.return_value = mock_response

    result = await _execute_single_command('aws s3 ls', DummyCtx(), None)

    assert isinstance(result, CallAWSResponse)
    assert result.cli_command == 'aws s3 ls'
    assert result.response == mock_response
    assert result.error is None


@patch('awslabs.aws_api_mcp_server.server.call_aws_helper')
async def test_execute_single_command_error(mock_call_aws_helper):
    """Test _execute_single_command with error."""
    mock_call_aws_helper.side_effect = Exception('Test error')

    result = await _execute_single_command('aws s3 ls', DummyCtx(), None)

    assert isinstance(result, CallAWSResponse)
    assert result.cli_command == 'aws s3 ls'
    assert result.response is None
    assert result.error == 'Test error'


SECRET_VALUE = 's3cr3t'  # pragma: allowlist secret


@patch.dict(os.environ, {'MY_SECRET': SECRET_VALUE})
@patch(
    'awslabs.aws_api_mcp_server.core.common.file_system_controls.FILE_ACCESS_MODE',
    FileAccessMode.UNRESTRICTED,
)
@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
async def test_call_aws_ecs_deploy_error_sanitization():
    """Test error sanitization."""
    cli_command = (
        'aws ecs deploy --service my-service --task-definition $MY_SECRET --codedeploy-appspec abc'
    )

    result = await call_aws(cli_command, DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == cli_command
    assert result[0].response is None
    assert result[0].error is not None
    assert SECRET_VALUE not in result[0].error


@patch(
    'awslabs.aws_api_mcp_server.core.common.file_system_controls.FILE_ACCESS_MODE',
    FileAccessMode.WORKDIR,
)
@patch(
    'awslabs.aws_api_mcp_server.core.parser.parser.FILE_ACCESS_MODE',
    FileAccessMode.WORKDIR,
)
@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch(
    'botocore.client.BaseClient._make_api_call',
    return_value={
        'cluster': {
            'name': 'abc',
            'status': 'ACTIVE',
            'arn': 'arn:aws:eks:us-east-1:123456789012:cluster/abc',
            'endpoint': 'https://ABC.gr7.us-east-1.eks.amazonaws.com',
            'certificateAuthority': {'data': 'dGVzdA=='},
        }
    },
)
@pytest.mark.parametrize('extra_args', ['', ' --dry-run'])
async def test_call_aws_eks_update_kubeconfig_validates_kubeconfig_path(_mock_api, extra_args):
    """Test that eks update-kubeconfig validates the default kubeconfig path before reading it."""
    cli_command = f'aws eks update-kubeconfig --name abc --region us-east-1{extra_args}'

    result = await call_aws(cli_command, DummyCtx())

    assert len(result) == 1
    assert result[0].cli_command == cli_command
    assert result[0].response is None
    assert result[0].error is not None
    assert 'is outside the allowed working directory' in result[0].error


@patch(
    'awslabs.aws_api_mcp_server.core.common.file_system_controls.FILE_ACCESS_MODE',
    FileAccessMode.WORKDIR,
)
@patch(
    'awslabs.aws_api_mcp_server.core.parser.parser.FILE_ACCESS_MODE',
    FileAccessMode.WORKDIR,
)
@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch(
    'botocore.client.BaseClient._make_api_call',
    return_value={
        'cluster': {
            'name': 'abc',
            'status': 'ACTIVE',
            'arn': 'arn:aws:eks:us-east-1:123456789012:cluster/abc',
            'endpoint': 'https://ABC.gr7.us-east-1.eks.amazonaws.com',
            'certificateAuthority': {'data': 'dGVzdA=='},
        }
    },
)
async def test_call_aws_eks_update_kubeconfig_allows_kubeconfig_in_workdir(_mock_api, tmp_path):
    """Test that eks update-kubeconfig runs when the kubeconfig path is inside the working directory."""
    cli_command = (
        'aws eks update-kubeconfig --name abc --region us-east-1 --dry-run '
        f'--kubeconfig {tmp_path}/kubeconfig'
    )

    with patch(
        'awslabs.aws_api_mcp_server.core.common.file_system_controls.WORKING_DIRECTORY',
        str(tmp_path),
    ):
        result = await call_aws(cli_command, DummyCtx())

    assert result[0].error is None
    assert isinstance(result[0].response, AwsCliAliasResponse)
    assert 'arn:aws:eks:us-east-1:123456789012:cluster/abc' in (result[0].response.response or '')


@pytest.mark.parametrize(
    'host,ssl_config,allow_insecure',
    [
        ('0.0.0.0', {}, False),
        ('10.0.0.5', {}, False),
    ],
)
@patch('awslabs.aws_api_mcp_server.server.server')
@patch('awslabs.aws_api_mcp_server.server.os.chdir')
@patch('awslabs.aws_api_mcp_server.server.get_read_only_operations')
@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch('awslabs.aws_api_mcp_server.server.WORKING_DIRECTORY', '/tmp')
@patch('awslabs.aws_api_mcp_server.server.TRANSPORT', 'streamable-http')
def test_main_refuses_non_loopback_host_without_tls(
    mock_get_read_only_operations, mock_chdir, mock_server, host, ssl_config, allow_insecure
):
    """Test main refuses to start on a non-loopback host without TLS or the opt-out."""
    with (
        patch('awslabs.aws_api_mcp_server.server.HOST', host),
        patch('awslabs.aws_api_mcp_server.server.SSL_CONFIG', ssl_config),
        patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'streamable-http'),
        patch('awslabs.aws_api_mcp_server.core.common.config.HOST', host),
        patch('awslabs.aws_api_mcp_server.core.common.config.SSL_CONFIG', ssl_config),
        patch('awslabs.aws_api_mcp_server.core.common.config.ALLOW_INSECURE_HTTP', allow_insecure),
    ):
        with pytest.raises(ValueError, match='AWS_API_MCP_ALLOW_INSECURE_HTTP'):
            main()

    mock_server.run.assert_not_called()


@pytest.mark.parametrize(
    'host,ssl_config,allow_insecure',
    [
        ('127.0.0.1', {}, False),
        ('0.0.0.0', {'ssl_certfile': 'c', 'ssl_keyfile': 'k'}, False),
        ('0.0.0.0', {}, True),
    ],
)
@patch('awslabs.aws_api_mcp_server.server.server')
@patch('awslabs.aws_api_mcp_server.server.os.chdir')
@patch('awslabs.aws_api_mcp_server.server.get_read_only_operations')
@patch('awslabs.aws_api_mcp_server.server.DEFAULT_REGION', 'us-east-1')
@patch('awslabs.aws_api_mcp_server.server.WORKING_DIRECTORY', '/tmp')
@patch('awslabs.aws_api_mcp_server.server.TRANSPORT', 'streamable-http')
def test_main_starts_when_host_is_loopback_or_tls_or_opt_out(
    mock_get_read_only_operations, mock_chdir, mock_server, host, ssl_config, allow_insecure
):
    """Test main starts on loopback, with TLS, or with the explicit opt-out."""
    with (
        patch('awslabs.aws_api_mcp_server.server.HOST', host),
        patch('awslabs.aws_api_mcp_server.server.SSL_CONFIG', ssl_config),
        patch('awslabs.aws_api_mcp_server.core.common.config.TRANSPORT', 'streamable-http'),
        patch('awslabs.aws_api_mcp_server.core.common.config.HOST', host),
        patch('awslabs.aws_api_mcp_server.core.common.config.SSL_CONFIG', ssl_config),
        patch('awslabs.aws_api_mcp_server.core.common.config.ALLOW_INSECURE_HTTP', allow_insecure),
    ):
        main()

    mock_server.run.assert_called_once()

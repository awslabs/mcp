"""
Unit tests for the fetch_task_logs function.
"""

import datetime
from unittest import mock
from unittest.mock import MagicMock

import botocore.session
import pytest
from botocore.exceptions import ClientError
from botocore.validate import validate_parameters

from awslabs.ecs_mcp_server.api.troubleshooting_tools import fetch_task_logs


class TestFetchTaskLogsBase:
    """Base class for fetch_task_logs tests."""

    def setup_method(self, method):
        """Clear AWS client cache before each test."""
        from awslabs.ecs_mcp_server.utils.aws import _aws_clients

        _aws_clients.clear()

    def mock_aws_clients(self, mock_clients):
        """Create a mock for boto3.client that returns specified clients."""

        def mock_client_factory(service_name, **kwargs):
            return mock_clients.get(service_name, MagicMock())

        return mock.patch("boto3.client", side_effect=mock_client_factory)


# ----------------------------------------------------------------------------
# Basic Functionality Tests
# ----------------------------------------------------------------------------


class TestFetchTaskLogs(TestFetchTaskLogsBase):
    """Tests for fetch_task_logs function."""

    @pytest.mark.anyio
    async def test_logs_found(self):
        """Test when CloudWatch logs are found."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Timestamps
        timestamp = datetime.datetime(2025, 5, 13, 12, 0, 0)

        # Mock responses
        mock_logs_client.describe_log_groups.return_value = {
            "logGroups": [
                {
                    "logGroupName": "/ecs/test-cluster/test-app",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                    "metricFilterCount": 0,
                    "arn": (
                        "arn:aws:logs:us-west-2:123456789012:log-group:/ecs/test-cluster/test-app:*"
                    ),
                    "storedBytes": 1234,
                }
            ]
        }

        mock_logs_client.describe_log_streams.return_value = {
            "logStreams": [
                {
                    "logStreamName": "ecs/test-app/1234567890abcdef0",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                    "firstEventTimestamp": int(timestamp.timestamp()) * 1000,
                    "lastEventTimestamp": int(timestamp.timestamp()) * 1000,
                    "lastIngestionTime": int(timestamp.timestamp()) * 1000,
                    "uploadSequenceToken": "1234567890",
                    "arn": (
                        "arn:aws:logs:us-west-2:123456789012:log-group:/ecs/test-cluster/test-app:"
                        "log-stream:ecs/test-app/1234567890abcdef0"
                    ),
                    "storedBytes": 1234,
                }
            ]
        }

        mock_logs_client.get_log_events.return_value = {
            "events": [
                {
                    "timestamp": int(timestamp.timestamp()) * 1000,
                    "message": "INFO: Application starting",
                    "ingestionTime": int(timestamp.timestamp()) * 1000,
                },
                {
                    "timestamp": int((timestamp + datetime.timedelta(seconds=1)).timestamp())
                    * 1000,
                    "message": "WARN: Configuration file not found, using defaults",
                    "ingestionTime": int((timestamp + datetime.timedelta(seconds=1)).timestamp())
                    * 1000,
                },
                {
                    "timestamp": int((timestamp + datetime.timedelta(seconds=2)).timestamp())
                    * 1000,
                    "message": "ERROR: Failed to connect to database",
                    "ingestionTime": int((timestamp + datetime.timedelta(seconds=2)).timestamp())
                    * 1000,
                },
            ],
            "nextForwardToken": "f/1234567890",
            "nextBackwardToken": "b/1234567890",
        }

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call without logs_client parameter
            result = await fetch_task_logs("test-cluster", None, 3600)

            # Verify the result
            assert result["status"] == "success"
            assert len(result["log_groups"]) == 1
            assert len(result["log_entries"]) == 3
            assert result["error_count"] == 1
            assert result["warning_count"] == 1
            assert result["info_count"] == 1

    @pytest.mark.anyio
    async def test_no_logs_found(self):
        """Test when no CloudWatch logs are found."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Mock describe_log_groups response with no log groups
        mock_logs_client.describe_log_groups.return_value = {"logGroups": []}

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function without logs_client parameter
            result = await fetch_task_logs("test-cluster", None, 3600)

            # Verify the result
            assert result["status"] == "not_found"

    @pytest.mark.anyio
    async def test_with_filter_pattern(self):
        """Test retrieving logs with a filter pattern."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Timestamps
        timestamp = datetime.datetime(2025, 5, 13, 12, 0, 0)

        # Mock responses
        mock_logs_client.describe_log_groups.return_value = {
            "logGroups": [
                {
                    "logGroupName": "/ecs/test-cluster/test-app",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.describe_log_streams.return_value = {
            "logStreams": [
                {
                    "logStreamName": "ecs/test-app/1234567890abcdef0",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.filter_log_events.return_value = {
            "events": [
                {
                    "timestamp": int((timestamp + datetime.timedelta(seconds=2)).timestamp())
                    * 1000,
                    "message": "ERROR: Failed to connect to database",
                    "ingestionTime": int((timestamp + datetime.timedelta(seconds=2)).timestamp())
                    * 1000,
                }
            ],
            "nextForwardToken": "f/1234567890",
            "nextBackwardToken": "b/1234567890",
        }

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function with a filter pattern (no logs_client parameter)
            result = await fetch_task_logs("test-cluster", None, 3600, "ERROR")

            # Verify the result
            assert result["status"] == "success"
            assert len(result["log_entries"]) == 1
            assert result["error_count"] == 1
            assert result["warning_count"] == 0
            assert result["info_count"] == 0
            mock_logs_client.get_log_events.assert_not_called()
            assert mock_logs_client.filter_log_events.call_args.kwargs["filterPattern"] == "ERROR"

    # ----------------------------------------------------------------------------
    # Time Window Tests
    # ----------------------------------------------------------------------------

    @pytest.mark.anyio
    async def test_with_explicit_start_time(self):
        """Test with explicit start_time parameter."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Timestamps
        timestamp = datetime.datetime(2025, 5, 13, 12, 0, 0)

        # Mock responses
        mock_logs_client.describe_log_groups.return_value = {
            "logGroups": [
                {
                    "logGroupName": "/ecs/test-cluster/test-app",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.describe_log_streams.return_value = {
            "logStreams": [
                {
                    "logStreamName": "ecs/test-app/1234567890abcdef0",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.get_log_events.return_value = {
            "events": [
                {
                    "timestamp": int(timestamp.timestamp()) * 1000,
                    "message": "INFO: Application starting",
                    "ingestionTime": int(timestamp.timestamp()) * 1000,
                }
            ],
            "nextForwardToken": "f/1234567890",
            "nextBackwardToken": "b/1234567890",
        }

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function with explicit start_time (no logs_client parameter)
            start_time = datetime.datetime(2025, 5, 13, 0, 0, 0, tzinfo=datetime.timezone.utc)
            result = await fetch_task_logs("test-cluster", None, 3600, None, start_time=start_time)

            # Verify the result
            assert result["status"] == "success"
            assert len(result["log_entries"]) == 1

    @pytest.mark.anyio
    async def test_with_explicit_end_time(self):
        """Test with explicit end_time parameter."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Timestamps
        timestamp = datetime.datetime(2025, 5, 13, 12, 0, 0)

        # Mock responses
        mock_logs_client.describe_log_groups.return_value = {
            "logGroups": [
                {
                    "logGroupName": "/ecs/test-cluster/test-app",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.describe_log_streams.return_value = {
            "logStreams": [
                {
                    "logStreamName": "ecs/test-app/1234567890abcdef0",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.get_log_events.return_value = {
            "events": [
                {
                    "timestamp": int(timestamp.timestamp()) * 1000,
                    "message": "INFO: Application starting",
                    "ingestionTime": int(timestamp.timestamp()) * 1000,
                }
            ],
            "nextForwardToken": "f/1234567890",
            "nextBackwardToken": "b/1234567890",
        }

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function with explicit end_time (no logs_client parameter)
            end_time = datetime.datetime(2025, 5, 13, 23, 59, 59, tzinfo=datetime.timezone.utc)
            result = await fetch_task_logs("test-cluster", None, 3600, None, end_time=end_time)

            # Verify the result
            assert result["status"] == "success"
            assert len(result["log_entries"]) == 1
            assert result["info_count"] == 1

    @pytest.mark.anyio
    async def test_with_start_and_end_time(self):
        """Test with both start_time and end_time parameters."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Timestamps
        timestamp = datetime.datetime(2025, 5, 13, 12, 0, 0)

        # Mock responses
        mock_logs_client.describe_log_groups.return_value = {
            "logGroups": [
                {
                    "logGroupName": "/ecs/test-cluster/test-app",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.describe_log_streams.return_value = {
            "logStreams": [
                {
                    "logStreamName": "ecs/test-app/1234567890abcdef0",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.get_log_events.return_value = {
            "events": [
                {
                    "timestamp": int(timestamp.timestamp()) * 1000,
                    "message": "INFO: Application starting",
                    "ingestionTime": int(timestamp.timestamp()) * 1000,
                }
            ],
            "nextForwardToken": "f/1234567890",
            "nextBackwardToken": "b/1234567890",
        }

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function with both start_time and end_time (no logs_client parameter)
            start_time = datetime.datetime(2025, 5, 13, 0, 0, 0, tzinfo=datetime.timezone.utc)
            end_time = datetime.datetime(2025, 5, 13, 23, 59, 59, tzinfo=datetime.timezone.utc)
            result = await fetch_task_logs(
                "test-cluster", None, 3600, None, start_time=start_time, end_time=end_time
            )

            # Verify the result
            assert result["status"] == "success"
            assert len(result["log_entries"]) == 1
            assert result["info_count"] == 1

    # ----------------------------------------------------------------------------
    # Task ID and Log Pattern Tests
    # ----------------------------------------------------------------------------

    @pytest.mark.anyio
    async def test_with_specific_task_id(self):
        """Test retrieving logs for a specific task ID."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Timestamps
        timestamp = datetime.datetime(2025, 5, 13, 12, 0, 0)

        # Mock responses
        mock_logs_client.describe_log_groups.return_value = {
            "logGroups": [
                {
                    "logGroupName": "/ecs/test-cluster/test-app",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.describe_log_streams.return_value = {
            "logStreams": [
                {
                    "logStreamName": "ecs/test-app/abcdef1234567890",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                },
                {
                    "logStreamName": "ecs/test-app/123456789abc",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                },
            ]
        }

        mock_logs_client.get_log_events.return_value = {
            "events": [
                {
                    "timestamp": int(timestamp.timestamp()) * 1000,
                    "message": "INFO: Task specific log",
                    "ingestionTime": int(timestamp.timestamp()) * 1000,
                }
            ],
            "nextForwardToken": "f/1234567890",
            "nextBackwardToken": "b/1234567890",
        }

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function with a specific task ID (no logs_client parameter)
            result = await fetch_task_logs("test-cluster", task_id="123456789abc")

            # Verify the result
            assert result["status"] == "success"
            assert len(result["log_entries"]) == 1
            assert result["log_entries"][0]["message"] == "INFO: Task specific log"

            # Verify that describe_log_streams was called correctly
            mock_logs_client.describe_log_streams.assert_called()
            # Validate the parameters individually for better readability
            call_args = mock_logs_client.describe_log_streams.call_args[1]
            assert call_args["logGroupName"] == "/ecs/test-cluster/test-app"
            assert "logStreamNamePrefix" not in call_args
            assert call_args["orderBy"] == "LastEventTime"
            assert call_args["descending"] is True

    @pytest.mark.anyio
    async def test_with_error_logs_and_pattern_summary(self):
        """Test retrieving logs with errors and generating pattern summary."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Timestamps
        timestamp = datetime.datetime(2025, 5, 13, 12, 0, 0)

        # Mock responses
        mock_logs_client.describe_log_groups.return_value = {
            "logGroups": [
                {
                    "logGroupName": "/ecs/test-cluster/test-app",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.describe_log_streams.return_value = {
            "logStreams": [
                {
                    "logStreamName": "ecs/test-app/1234567890abcdef",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.get_log_events.return_value = {
            "events": [
                {
                    "timestamp": int(timestamp.timestamp()) * 1000,
                    "message": "ERROR: Database connection failed: timeout",
                    "ingestionTime": int(timestamp.timestamp()) * 1000,
                },
                {
                    "timestamp": int((timestamp + datetime.timedelta(seconds=1)).timestamp())
                    * 1000,
                    "message": "ERROR: Database connection failed: timeout",
                    "ingestionTime": int((timestamp + datetime.timedelta(seconds=1)).timestamp())
                    * 1000,
                },
                {
                    "timestamp": int((timestamp + datetime.timedelta(seconds=2)).timestamp())
                    * 1000,
                    "message": "ERROR: Invalid configuration parameter: max_connections",
                    "ingestionTime": int((timestamp + datetime.timedelta(seconds=2)).timestamp())
                    * 1000,
                },
            ],
            "nextForwardToken": "f/1234567890",
            "nextBackwardToken": "b/1234567890",
        }

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function (no logs_client parameter)
            result = await fetch_task_logs("test-cluster")

            # Verify the result
            assert result["status"] == "success"
            assert len(result["log_entries"]) == 3
            assert result["error_count"] == 3
            assert result["warning_count"] == 0
            assert result["info_count"] == 0

            # Verify pattern summary
            assert len(result["pattern_summary"]) > 0
            assert result["pattern_summary"][0]["count"] == 2  # Two identical error messages
            assert "Database connection failed" in result["pattern_summary"][0]["pattern"]

    # ----------------------------------------------------------------------------
    # Log Severity Tests
    # ----------------------------------------------------------------------------

    @pytest.mark.anyio
    async def test_with_different_log_severities(self):
        """Test detecting different log severities."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Timestamps
        timestamp = datetime.datetime(2025, 5, 13, 12, 0, 0)

        # Mock responses
        mock_logs_client.describe_log_groups.return_value = {
            "logGroups": [
                {
                    "logGroupName": "/ecs/test-cluster/test-app",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.describe_log_streams.return_value = {
            "logStreams": [
                {
                    "logStreamName": "ecs/test-app/1234567890abcdef",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.get_log_events.return_value = {
            "events": [
                {
                    "timestamp": int(timestamp.timestamp()) * 1000,
                    "message": "This is a normal log message",
                    "ingestionTime": int(timestamp.timestamp()) * 1000,
                },
                {
                    "timestamp": int((timestamp + datetime.timedelta(seconds=1)).timestamp())
                    * 1000,
                    "message": "WARN: This is a warning message",
                    "ingestionTime": int((timestamp + datetime.timedelta(seconds=1)).timestamp())
                    * 1000,
                },
                {
                    "timestamp": int((timestamp + datetime.timedelta(seconds=2)).timestamp())
                    * 1000,
                    "message": "ERROR: This is an error message",
                    "ingestionTime": int((timestamp + datetime.timedelta(seconds=2)).timestamp())
                    * 1000,
                },
                {
                    "timestamp": int((timestamp + datetime.timedelta(seconds=3)).timestamp())
                    * 1000,
                    "message": "EXCEPTION: This is an exception",
                    "ingestionTime": int((timestamp + datetime.timedelta(seconds=3)).timestamp())
                    * 1000,
                },
                {
                    "timestamp": int((timestamp + datetime.timedelta(seconds=4)).timestamp())
                    * 1000,
                    "message": "Task FAILED with exit code 1",
                    "ingestionTime": int((timestamp + datetime.timedelta(seconds=4)).timestamp())
                    * 1000,
                },
            ],
            "nextForwardToken": "f/1234567890",
            "nextBackwardToken": "b/1234567890",
        }

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function (no logs_client parameter)
            result = await fetch_task_logs("test-cluster")

            # Verify the result
            assert result["status"] == "success"
            assert len(result["log_entries"]) == 5
            assert result["error_count"] == 3  # ERROR, EXCEPTION, FAILED
            assert result["warning_count"] == 1  # WARN
            assert result["info_count"] == 1  # normal message

            # Verify severities
            severities = [entry["severity"] for entry in result["log_entries"]]
            assert severities.count("ERROR") == 3
            assert severities.count("WARN") == 1
            assert severities.count("INFO") == 1

    @pytest.mark.anyio
    async def test_no_log_entries(self):
        """Test when no log entries are found."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Timestamps
        timestamp = datetime.datetime(2025, 5, 13, 12, 0, 0)

        # Mock responses
        mock_logs_client.describe_log_groups.return_value = {
            "logGroups": [
                {
                    "logGroupName": "/ecs/test-cluster/test-app",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.describe_log_streams.return_value = {
            "logStreams": [
                {
                    "logStreamName": "ecs/test-app/1234567890abcdef",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.get_log_events.return_value = {
            "events": [],
            "nextForwardToken": "f/1234567890",
            "nextBackwardToken": "b/1234567890",
        }

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function (no logs_client parameter)
            result = await fetch_task_logs("test-cluster")

            # Verify the result
            assert result["status"] == "success"
            assert len(result["log_entries"]) == 0
            assert result["error_count"] == 0
            assert result["warning_count"] == 0
            assert result["info_count"] == 0
            assert "No log entries found" in result["message"]

    # ----------------------------------------------------------------------------
    # Error Handling Tests
    # ----------------------------------------------------------------------------

    @pytest.mark.anyio
    async def test_with_log_stream_error(self):
        """Test handling errors when getting log streams."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Timestamps
        timestamp = datetime.datetime(2025, 5, 13, 12, 0, 0)

        # Mock responses
        mock_logs_client.describe_log_groups.return_value = {
            "logGroups": [
                {
                    "logGroupName": "/ecs/test-cluster/test-app",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        # Mock describe_log_streams to raise an error
        mock_logs_client.describe_log_streams.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "Log group not found"}},
            "DescribeLogStreams",
        )

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function (no logs_client parameter)
            result = await fetch_task_logs("test-cluster")

            # Verify the result
            assert result["status"] == "success"
            assert len(result["log_entries"]) == 0
            assert any("error" in group for group in result["log_groups"])
            assert "Error getting log streams" in result["log_groups"][0]["error"]

    @pytest.mark.anyio
    async def test_with_log_events_error(self):
        """Test handling errors when getting log events."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Timestamps
        timestamp = datetime.datetime(2025, 5, 13, 12, 0, 0)

        # Mock responses
        mock_logs_client.describe_log_groups.return_value = {
            "logGroups": [
                {
                    "logGroupName": "/ecs/test-cluster/test-app",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        mock_logs_client.describe_log_streams.return_value = {
            "logStreams": [
                {
                    "logStreamName": "ecs/test-app/1234567890abcdef",
                    "creationTime": int(timestamp.timestamp()) * 1000,
                }
            ]
        }

        # Mock get_log_events to raise an error
        mock_logs_client.get_log_events.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "Log stream not found"}},
            "GetLogEvents",
        )

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function (no logs_client parameter)
            result = await fetch_task_logs("test-cluster")

            # Verify the result
            assert result["status"] == "success"
            assert len(result["log_entries"]) == 0
            assert any("error" in group for group in result["log_groups"])
            assert "Error getting log events" in result["log_groups"][0]["error"]

    @pytest.mark.anyio
    async def test_client_error(self):
        """Test handling ClientError at the top level."""
        # Mock CloudWatch Logs client
        mock_logs_client = MagicMock()

        # Mock describe_log_groups to raise ClientError
        mock_logs_client.describe_log_groups.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "Access denied"}},
            "DescribeLogGroups",
        )

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function (no logs_client parameter)
            result = await fetch_task_logs("test-cluster")

            # Verify the result
            assert result["status"] == "error"
            assert "AWS API error" in result["error"]
            assert "AccessDeniedException" in result["error"]

    @pytest.mark.anyio
    async def test_general_exception(self):
        """Test handling general exceptions."""
        # Mock CloudWatch Logs client that raises exception
        mock_logs_client = MagicMock()
        mock_logs_client.describe_log_groups.side_effect = Exception("Unexpected error")

        mock_clients = {"logs": mock_logs_client}

        with self.mock_aws_clients(mock_clients):
            # Call the function (no logs_client parameter)
            result = await fetch_task_logs("test-cluster")

            # Verify the result
            assert result["status"] == "error"
            assert result["error"] == "Unexpected error"


class TestFetchTaskLogsRequestsAreValid(TestFetchTaskLogsBase):
    """Check the requests sent to CloudWatch Logs against the real API model."""

    TASK_ID = "0123456789abcdef0123456789abcdef"  # pragma: allowlist secret

    def logs_client(self):
        """Return a mock logs client that rejects requests CloudWatch Logs would reject."""
        service_model = botocore.session.get_session().get_service_model("logs")
        timestamp = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)
        responses = {
            "describe_log_groups": {"logGroups": [{"logGroupName": "/ecs/test-cluster"}]},
            "describe_log_streams": {
                "logStreams": [
                    {"logStreamName": f"ecs/web/{self.TASK_ID}"},
                    {"logStreamName": "ecs/web/fedcba9876543210fedcba9876543210"},
                ]
            },
            "get_log_events": {"events": [{"timestamp": timestamp, "message": "ERROR boom"}]},
            "filter_log_events": {"events": [{"timestamp": timestamp, "message": "ERROR boom"}]},
        }
        operations = {
            "describe_log_groups": "DescribeLogGroups",
            "describe_log_streams": "DescribeLogStreams",
            "get_log_events": "GetLogEvents",
            "filter_log_events": "FilterLogEvents",
        }
        client = MagicMock()
        for method, operation in operations.items():

            def call(_operation=operation, _response=responses[method], **kwargs):
                input_shape = service_model.operation_model(_operation).input_shape
                validate_parameters(kwargs, input_shape)
                if (
                    _operation == "DescribeLogStreams"
                    and kwargs.get("orderBy") == "LastEventTime"
                    and "logStreamNamePrefix" in kwargs
                ):
                    raise ClientError(
                        {
                            "Error": {
                                "Code": "InvalidParameterException",
                                "Message": (
                                    "Cannot order by LastEventTime with a logStreamNamePrefix."
                                ),
                            }
                        },
                        _operation,
                    )
                return _response

            getattr(client, method).side_effect = call
        return client

    @pytest.mark.anyio
    async def test_task_id_lists_streams_with_a_valid_request(self):
        """A task ID must not be sent as a stream prefix together with orderBy."""
        logs_client = self.logs_client()

        with self.mock_aws_clients({"logs": logs_client}):
            result = await fetch_task_logs("test-cluster", task_id=self.TASK_ID)

        assert result["status"] == "success"
        assert "error" not in result["log_groups"][0]
        assert result["log_groups"][0]["log_streams"] == [f"ecs/web/{self.TASK_ID}"]
        assert len(result["log_entries"]) == 1

    @pytest.mark.anyio
    async def test_filter_pattern_uses_filter_log_events(self):
        """GetLogEvents has no filterPattern, so a pattern must go to FilterLogEvents."""
        logs_client = self.logs_client()

        with self.mock_aws_clients({"logs": logs_client}):
            result = await fetch_task_logs(
                "test-cluster", task_id=self.TASK_ID, filter_pattern="ERROR"
            )

        assert result["status"] == "success"
        assert len(result["log_entries"]) == 1
        logs_client.get_log_events.assert_not_called()
        call_args = logs_client.filter_log_events.call_args.kwargs
        assert call_args["filterPattern"] == "ERROR"
        assert call_args["logStreamNames"] == [f"ecs/web/{self.TASK_ID}"]

    @pytest.mark.anyio
    async def test_filter_pattern_keeps_the_newest_matches(self):
        """FilterLogEvents pages oldest first, so follow nextToken and keep the newest."""
        logs_client = self.logs_client()
        start = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000) - 600_000
        pages = [
            {
                "events": [
                    {"timestamp": start + i, "message": f"ERROR old {i}"} for i in range(800)
                ],
                "nextToken": "page-2",
            },
            {
                "events": [
                    {"timestamp": start + 800 + i, "message": f"ERROR new {i}"} for i in range(400)
                ],
            },
        ]
        validate = logs_client.filter_log_events.side_effect
        logs_client.filter_log_events.side_effect = lambda **kwargs: (
            validate(**kwargs),
            pages[1] if kwargs.get("nextToken") == "page-2" else pages[0],
        )[1]

        with self.mock_aws_clients({"logs": logs_client}):
            result = await fetch_task_logs(
                "test-cluster", task_id=self.TASK_ID, filter_pattern="ERROR"
            )

        assert logs_client.filter_log_events.call_count == 2
        assert "nextToken" not in logs_client.filter_log_events.call_args_list[0].kwargs
        assert logs_client.filter_log_events.call_args_list[1].kwargs["nextToken"] == "page-2"
        messages = [entry["message"] for entry in result["log_entries"]]
        assert len(messages) == 1000
        assert messages[0] == "ERROR old 200"
        assert messages[-1] == "ERROR new 399"

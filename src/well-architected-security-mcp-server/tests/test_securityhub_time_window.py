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

"""Tests for the default Security Hub findings time window."""

import datetime
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from awslabs.well_architected_security_mcp_server.util.security_services import (
    get_securityhub_findings,
)


@pytest.fixture
def local_time_behind_utc(monkeypatch):
    """Run with a local clock eight hours behind UTC."""
    monkeypatch.setenv("TZ", "Etc/GMT+8")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset")
async def test_default_findings_window_is_in_utc(local_time_behind_utc):
    client = MagicMock()
    client.get_findings.return_value = {"Findings": []}
    session = MagicMock()
    session.client.return_value = client
    module = "awslabs.well_architected_security_mcp_server.util.security_services"

    before = datetime.datetime.now(datetime.timezone.utc)
    with patch(f"{module}.check_security_hub", AsyncMock(return_value={"enabled": True})):
        await get_securityhub_findings("us-east-1", session, AsyncMock())
    after = datetime.datetime.now(datetime.timezone.utc)

    window = client.get_findings.call_args.kwargs["Filters"]["UpdatedAt"][0]
    start, end = (
        datetime.datetime.strptime(window[key], "%Y-%m-%dT%H:%M:%S.%f%z")
        for key in ("Start", "End")
    )
    assert before <= end <= after
    assert end - start == datetime.timedelta(days=30)

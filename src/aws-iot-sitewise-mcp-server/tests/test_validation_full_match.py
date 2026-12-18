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

"""Tests that validators check the whole value, not only its start.

In Python, ``$`` also matches just before a trailing newline, so ``re.match``
with a ``^...$`` pattern accepts a value that ends with a newline. An unanchored ``re.match``
accepts anything after the matched prefix.
"""

import pytest
import re
from awslabs.aws_iot_sitewise_mcp_server.models.computation_data_models import (
    InferencePayload,
)
from awslabs.aws_iot_sitewise_mcp_server.validation import (
    ValidationError,
    validate_computation_model_description,
    validate_computation_model_name,
    validate_property_alias,
    validate_region,
    validate_safe_identifier,
)
from awslabs.aws_iot_sitewise_mcp_server.validation_utils import (
    validate_action_type,
    validate_asset_or_model_id,
    validate_client_token,
    validate_control_characters,
    validate_expression_variable_name,
    validate_external_id,
    validate_iana_timezone,
    validate_iso8601_duration,
    validate_next_token,
    validate_regex_pattern,
    validate_retraining_frequency,
    validate_s3_bucket_name,
    validate_time_range,
    validate_variable_name,
)
from pydantic import ValidationError as PydanticValidationError


VALID_CLIENT_TOKEN = 'a' * 36

# (validator, valid value) for validators in validation_utils.py
UTILS_CASES = [
    (validate_asset_or_model_id, 'externalId:pump-1'),
    (validate_control_characters, 'Pump'),
    (validate_s3_bucket_name, 'my-bucket'),
    (validate_external_id, 'pump-1'),
    (validate_variable_name, '${temp}'),
    (validate_expression_variable_name, 'temp'),
    (validate_iso8601_duration, 'P30D'),
    (validate_iana_timezone, 'America/Chicago'),
    (validate_time_range, '08:00-17:00'),
    (validate_client_token, VALID_CLIENT_TOKEN),
    (validate_next_token, 'abc='),
    (validate_action_type, 'AWS/ACKNOWLEDGE'),
]

# (validator, valid value) for validators in validation.py
VALIDATION_CASES = [
    (validate_computation_model_name, 'model'),
    (validate_computation_model_description, 'description'),
    (validate_property_alias, '/plant/pump1'),
    (validate_region, 'us-east-1'),
    (validate_safe_identifier, 'my-bucket'),
]


@pytest.mark.parametrize('validator,value', UTILS_CASES + VALIDATION_CASES)
def test_valid_value_still_passes(validator, value):
    """A value without a trailing newline is still accepted."""
    validator(value)


@pytest.mark.parametrize('validator,value', UTILS_CASES)
def test_utils_validator_rejects_trailing_newline(validator, value):
    """Validators in validation_utils.py reject a value that ends with a newline."""
    with pytest.raises(ValueError):
        validator(value + '\n')


@pytest.mark.parametrize('validator,value', VALIDATION_CASES)
def test_validation_validator_rejects_trailing_newline(validator, value):
    """Validators in validation.py reject a value that ends with a newline."""
    with pytest.raises(ValidationError):
        validator(value + '\n')


def test_validate_regex_pattern_rejects_trailing_newline():
    """validate_regex_pattern checks the whole value against the pattern."""
    pattern = re.compile(r'^[a-z][a-z0-9_]*$')
    assert validate_regex_pattern('temp', pattern) == 'temp'
    with pytest.raises(ValueError):
        validate_regex_pattern('temp\n', pattern)


def test_client_token_rejects_whitespace_after_36_characters():
    """The client token pattern must cover the whole token, not only the first 36 characters."""
    with pytest.raises(ValueError, match='format is invalid'):
        validate_client_token(VALID_CLIENT_TOKEN + ' bad')


def test_retraining_frequency_trailing_newline_does_not_skip_minimum():
    """P5D plus a trailing newline is rejected instead of skipping the 30 day minimum."""
    with pytest.raises(ValueError, match='minimum is P30D'):
        validate_retraining_frequency('P5D')
    with pytest.raises(ValueError):
        validate_retraining_frequency('P5D\n')


def test_inference_payload_rejects_trailing_newline_in_time_range():
    """The weekly operating window time ranges are checked in full."""
    payload = InferencePayload(
        inferenceMode='START',
        dataUploadFrequency='PT1H',
        weeklyOperatingWindow={'monday': ['08:00-17:00']},
    )
    assert payload.weeklyOperatingWindow == {'monday': ['08:00-17:00']}
    with pytest.raises(PydanticValidationError, match='24-hour format'):
        InferencePayload(
            inferenceMode='START',
            dataUploadFrequency='PT1H',
            weeklyOperatingWindow={'monday': ['08:00-17:00\n']},
        )

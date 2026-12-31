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
"""Strict tool-argument validation for the AWS Documentation MCP server.

The MCP Python SDK builds a Pydantic arg model from each tool's function
signature with Pydantic's default ``extra="ignore"``, so a tool call like
``{"limits": 2}`` (misspelled ``limit``) silently drops the unknown key and
runs the tool with defaults. Agents never learn their argument was wrong.

``StrictMCPServer`` wraps every registered tool's argument validator so an
unknown key raises a Pydantic ``ValidationError`` naming the offending key,
listing the valid argument names, and suggesting the closest match. The MCP
SDK already converts that error to a ``ToolError`` whose message reaches the
caller — so a misspelled argument surfaces as a clear tool error instead of a
silent default.
"""

from __future__ import annotations

from difflib import get_close_matches
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError
from pydantic_core import InitErrorDetails, PydanticCustomError


def _allowed_names(arg_model: type) -> list[str]:
    """Return the set of accepted argument keys for a tool's Pydantic arg model.

    Both the field name and its alias (if set) are accepted, matching what
    ``FuncMetadata.pre_parse_json`` treats as valid keys.
    """
    names: list[str] = []
    for field_name, field_info in arg_model.model_fields.items():
        names.append(field_name)
        if field_info.alias:
            names.append(field_info.alias)
    return names


def _build_unknown_argument_error(
    tool_name: str,
    arg_model: type,
    unknown: dict[str, Any],
    allowed: list[str],
) -> ValidationError:
    """Build a Pydantic ValidationError describing every unknown argument."""
    details: list[InitErrorDetails] = []
    for key, value in unknown.items():
        suggestions = get_close_matches(key, allowed, n=1)
        suggestion = f" Did you mean: {suggestions[0]!r}?" if suggestions else ''
        message = (
            f"Unknown argument {key!r} for tool {tool_name!r}. "
            f"Valid arguments: {allowed}.{suggestion}"
        )
        details.append(
            InitErrorDetails(
                type=PydanticCustomError('extra_forbidden', message),
                loc=(key,),
                input=value,
            )
        )
    return ValidationError.from_exception_data(arg_model.__name__, details)


def _wrap_validate_arguments(tool) -> None:
    """Replace a tool's ``validate_arguments`` with a strict version.

    The strict version pre-checks for keys the arg model would silently drop
    and raises a ``ValidationError`` listing each unknown key, the valid
    names, and a nearest-match suggestion. Well-formed calls fall through to
    the SDK's original validator unchanged.
    """
    fn_metadata = tool.fn_metadata
    original: Callable[[dict[str, Any]], dict[str, Any]] = fn_metadata.validate_arguments
    allowed = _allowed_names(fn_metadata.arg_model)
    allowed_set = set(allowed)
    tool_name = tool.name

    def strict_validate_arguments(arguments_to_validate: dict[str, Any]) -> dict[str, Any]:
        unknown = {k: v for k, v in arguments_to_validate.items() if k not in allowed_set}
        if unknown:
            raise _build_unknown_argument_error(
                tool_name, fn_metadata.arg_model, unknown, allowed
            )
        return original(arguments_to_validate)

    # ``FuncMetadata`` is a Pydantic BaseModel; bypass field-validation on
    # attribute assignment to install a per-instance override of the method.
    object.__setattr__(fn_metadata, 'validate_arguments', strict_validate_arguments)


class StrictMCPServer(MCPServer):
    """``MCPServer`` that rejects tool calls with unknown argument names.

    Behavior for well-formed calls is identical to the base class. Any tool
    call carrying an argument name that is not declared on the tool's
    signature (nor an alias of a declared field) is rejected with a
    ``ValidationError`` that the SDK surfaces to the caller as a tool error.
    """

    def add_tool(self, fn, *args, **kwargs) -> None:  # type: ignore[override]
        super().add_tool(fn, *args, **kwargs)
        tool_name = kwargs.get('name') or fn.__name__
        tool = self._tool_manager.get_tool(tool_name)
        if tool is not None:
            _wrap_validate_arguments(tool)

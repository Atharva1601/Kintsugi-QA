"""Thin async MCP client wrapper for calling Kintsugi-QA MCP servers."""

from __future__ import annotations

import json
from typing import Any

from mcp import Client, StdioServerParameters
from mcp.server.mcpserver import MCPServer


# Parse a CallToolResult from mcp.Client into a plain Python dictionary.
def _extract_dict(result: Any) -> dict[str, Any]:
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        return structured
    for block in getattr(result, "content", []):
        text = getattr(block, "text", None)
        if isinstance(text, str):
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
    return {"ok": False, "error": "Empty MCP tool response"}


class McpToolClient:
    """Async client wrapper over `mcp.Client` supporting in-memory MCPServer or stdio servers."""

    # Store the target MCPServer or StdioServerParameters endpoint.
    def __init__(self, target: MCPServer | StdioServerParameters) -> None:
        self._target = target

    # List tool names exposed by the connected MCP server.
    async def list_tool_names(self) -> list[str]:
        async with Client(self._target) as client:
            res = await client.list_tools()
            return [t.name for t in res.tools]

    # Call a named MCP tool with typed arguments and return its JSON dictionary result.
    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        async with Client(self._target) as client:
            res = await client.call_tool(name, arguments or {})
            return _extract_dict(res)

"""Forward MCP discovery and calls to the role-scoped Pharos HTTP API."""
from __future__ import annotations

import json
import os

from anyio import to_thread
from mcp.types import CallToolResult, TextContent, Tool

from pharos._mcp import FastMCP
from pharos.client import Client, PharosHTTPError


class HTTPGateway(FastMCP):
    def __init__(self, client: Client):
        super().__init__('pharos')
        self.client = client

    async def list_tools(self) -> list[Tool]:
        definitions = await to_thread.run_sync(self.client.tools)
        result = []
        for item in definitions:
            schema = item.get('parameters')
            if not isinstance(schema, dict) or schema.get('type') != 'object':
                raise ValueError(f"Pharos tool {item.get('name')!r} needs an object input schema in 'parameters'")
            result.append(Tool.model_validate({
                'name': item['name'], 'description': item['description'],
                'inputSchema': schema, 'annotations': item.get('annotations'),
            }))
        return result

    async def call_tool(self, name: str, arguments: dict, context=None) -> CallToolResult:
        # HTTP applies its current role ceiling and validates arguments against
        # the same service definition. Preserve omitted arguments and defaults.
        try:
            value = await to_thread.run_sync(self.client.call, name, arguments)
        except (PharosHTTPError, ValueError) as exc:
            return CallToolResult.model_validate({
                'isError': True, 'content': [TextContent(type='text', text=str(exc))],
            })
        return CallToolResult.model_validate({
            'structuredContent': value,
            'content': [TextContent(type='text', text=json.dumps(value, ensure_ascii=False))],
        })


def build_app(role: str | None = None):
    endpoint = os.environ.get('PHAROS_API_URL', 'http://127.0.0.1:8765')
    role = role if role is not None else os.environ.get('PHAROS_ROLE', 'researcher')
    client = Client(endpoint, author=os.environ.get('PHAROS_AUTHOR', 'unknown'),
                    role=role, caller=os.environ.get('PHAROS_CALLER', 'unknown'))
    try:
        version = client.capabilities().get('api_version')
    except PharosHTTPError as exc:
        raise RuntimeError(
            'Cannot discover the Pharos HTTP API v2. Check PHAROS_API_URL, '
            'service status and access to /v2/capabilities. ' + str(exc)
        ) from exc
    if version != '2':
        raise ValueError(f'Unsupported Pharos HTTP API {version!r}. This gateway supports API '
                         "version '2'. Select a v2 service or install a matching gateway.")
    return HTTPGateway(client)

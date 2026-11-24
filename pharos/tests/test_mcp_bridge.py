"""Real stdio MCP -> loopback HTTP -> ResearchService, without model calls."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

import uvicorn
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from pharos.api import create_app
from pharos.client import Client
from pharos.core import GlobalMemory
from pharos.executors import model_api
from pharos.service import ResearchService
from pharos.tasks import TaskStore


@contextmanager
def serving(service, paths):
    app = create_app(service)

    @app.middleware("http")
    async def record_path(request, call_next):
        paths.append((request.method, request.url.path))
        return await call_next(request)

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    server = uvicorn.Server(uvicorn.Config(
        app, log_level="critical", access_log=False, proxy_headers=False,
        lifespan="off", ws="none",
    ))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    try:
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started, "The temporary HTTP service did not start"
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()
        assert not thread.is_alive(), "The temporary HTTP service did not stop"


def tool_data(result):
    """Read either structured or JSON-text tool output across MCP SDK versions."""
    payload = result.model_dump(mode="json", by_alias=True)
    assert not payload.get("isError", payload.get("is_error", False)), payload
    structured = payload.get("structuredContent", payload.get("structured_content"))
    if isinstance(structured, dict):
        return structured
    for block in payload.get("content", []):
        if block.get("type") == "text":
            value = json.loads(block["text"])
            if isinstance(value, dict):
                return value
    raise AssertionError(f"No JSON object in MCP tool response: {payload}")


def test_stdio_gateway_forwards_real_calls_to_common_http_service_without_models(tmp_path, monkeypatch):
    monkeypatch.delenv("PHAROS_HTTP_TOKEN", raising=False)
    model_calls = []

    def forbidden_model(*args, **kwargs):
        model_calls.append((args, kwargs))
        raise AssertionError("Discovery and memory/task preparation must not start a model")

    monkeypatch.setattr(model_api, "run", forbidden_model)
    service = ResearchService(tmp_path / "shared", config={"default_executor": "host_agent"})
    source = Path(__file__).resolve().parents[2]
    paths = []
    claim = "MCP 到 HTTP 的中文记录能完整往返。"
    evidence = "这只是本地传输验收记录，不是数学证明。"

    with serving(service, paths) as endpoint, (tmp_path / "gateway-stderr.log").open(
        "w+", encoding="utf-8", errors="replace"
    ) as stderr:
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-m", "pharos.gateway"],
            cwd=source,
            env={
                "PYTHONPATH": str(source), "PYTHONUTF8": "1",
                "PHAROS_API_URL": endpoint,
                "PHAROS_ROLE": "researcher", "PHAROS_AUTHOR": "桥接测试",
                "PHAROS_CALLER": "mcp-bridge-test", "PHAROS_HTTP_TOKEN": "",
            },
            encoding="utf-8",
        )

        async def exercise():
            async with stdio_client(parameters, errlog=stderr) as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=10) as session:
                    initialized = await session.initialize()
                    assert initialized is not None
                    listed = await session.list_tools()
                    names = {tool.name for tool in listed.tools}
                    assert {"gm_add", "gm_get", "task_create", "task_get",
                            "task_list", "task_start", "task_result", "task_cancel",
                            "task_continue", "task_resolve", "review_complete"} <= names

                    assert not {"project_create", "project_list", "project_context", "formal_search", "formal_get"} & names
                    for tool in listed.tools:
                        assert "project" not in tool.input_schema.get("properties", {})
                    added = tool_data(await session.call_tool("gm_add", {
                        "kind": "plan", "claim": claim, "evidence": evidence,
                    }))
                    fetched = tool_data(await session.call_tool("gm_get", {"entry_id": added["id"]}))
                    assert fetched["entry"]["claim"] == claim
                    assert fetched["entry"]["evidence"] == evidence
                    assert fetched["entry"]["author"] == "桥接测试"

                    task = tool_data(await session.call_tool("task_create", {
                        "goal": "Only prepare a native handoff; do not execute it", "executor": "host_agent",
                    }))
                    stored = tool_data(await session.call_tool("task_get", {"task_id": task["task_id"]}))
                    assert stored["status"] == "pending"
                    assert stored["attempt"] == 0 and stored["execution"] is None
                    assert stored["creator"] == {"author": "桥接测试", "caller": "mcp-bridge-test"}
                    listed_tasks = tool_data(await session.call_tool("task_list", {}))
                    assert [item["task_id"] for item in listed_tasks["tasks"]] == [task["task_id"]]
                    return added["id"], task["task_id"]

        try:
            entry_id, task_id = asyncio.run(asyncio.wait_for(exercise(), timeout=30))
        except Exception as exc:
            stderr.flush()
            stderr.seek(0)
            raise AssertionError("Real MCP bridge failed. Gateway stderr:\n" + stderr.read()[-6000:]) from exc

        # A separate HTTP client and the underlying stores see the very same data.
        fetched = Client(endpoint).call("gm_get", {"entry_id": entry_id})
        assert fetched["entry"]["claim"] == claim
        assert GlobalMemory(service.root).get(entry_id) == fetched["entry"]
        task = TaskStore(service.root).get(task_id)
        assert task["status"] == "pending" and task["execution"] is None

    assert ("GET", "/v2/tools") in paths
    for name in ("gm_add", "gm_get", "task_create", "task_get", "task_list"):
        assert ("POST", "/v2/tools/" + name) in paths
    assert model_calls == [] and service._threads == {}
    assert not (service.root / "paper").exists()


@pytest.mark.parametrize("entrypoint", ["module", "public_import"])
def test_shared_reads_without_selector_use_http_for_both_entrypoints(
    tmp_path, monkeypatch, entrypoint,
):
    monkeypatch.delenv("PHAROS_HTTP_TOKEN", raising=False)
    service = ResearchService(tmp_path / "shared")
    from pharos.gateway import server as published

    def remote_only(columns: list[Literal["fact_id", "statement"]]):
        """Service-only tool for testing schema discovery."""
        return {"columns": columns}

    def revised_remote_only(page: int = 7):
        """Revised service-only tool."""
        return {"page": page}

    service._extra["remote_only"] = remote_only
    monkeypatch.setitem(published._TOOL_ANNOTATIONS, "remote_only", {"readOnlyHint": True})
    paths = []
    source = Path(__file__).resolve().parents[2]
    args = (["-m", "pharos.gateway"] if entrypoint == "module" else ["-c",
            "import sys; sys.modules.update(dict.fromkeys(('pharos.service', 'pharos.gateway.roles', "
            "'pharos.gateway.server', 'pharos.integrations.lean'))); "
            "from pharos.gateway import build_app; build_app(role='researcher').run()"])
    with serving(service, paths) as endpoint, (tmp_path / "discovery-stderr.log").open(
        "w+", encoding="utf-8", errors="replace",
    ) as stderr:
        parameters = StdioServerParameters(
            command=sys.executable, args=args, cwd=source,
            env={"PYTHONPATH": str(source), "PYTHONUTF8": "1", "PHAROS_API_URL": endpoint,
                 "PHAROS_ROLE": "researcher", "PHAROS_HTTP_TOKEN": ""},
            encoding="utf-8",
        )

        async def exercise():
            async with stdio_client(parameters, errlog=stderr) as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=10) as session:
                    await session.initialize()
                    listed = {tool.name: tool for tool in (await session.list_tools()).tools}
                    assert listed["gm_search"].annotations.model_dump(by_alias=True)["readOnlyHint"] is True
                    assert listed["gm_add"].annotations.model_dump(by_alias=True)["destructiveHint"] is False
                    assert "fact_revoke" not in listed
                    assert not {"project_create", "project_list", "project_context"} & set(listed)
                    for tool in listed.values():
                        assert "project" not in tool.input_schema.get("properties", {})
                    remote = listed["remote_only"]
                    schema = next(item for item in Client(endpoint).tools() if item["name"] == "remote_only")
                    assert remote.input_schema == schema["parameters"]
                    assert remote.description == schema["description"]
                    assert remote.annotations.model_dump(by_alias=True, exclude_none=True) == schema["annotations"]
                    call = await session.call_tool("remote_only", {"columns": ["statement"]})
                    assert tool_data(call) == {"columns": ["statement"]}

                    # Replace the service definition while keeping the same MCP process.
                    service._extra["remote_only"] = revised_remote_only
                    service._schemas.clear()
                    del service._models["remote_only"]
                    remote = next(tool for tool in (await session.list_tools()).tools if tool.name == "remote_only")
                    assert set(remote.input_schema["properties"]) == {"page"}
                    assert remote.input_schema["properties"]["page"]["default"] == 7
                    assert tool_data(await session.call_tool("remote_only", {})) == {"page": 7}
                    old = await session.call_tool("remote_only", {"columns": ["statement"]})
                    assert old.model_dump(by_alias=True)["isError"]

                    del service._extra["remote_only"]
                    service._schemas.clear()
                    assert "remote_only" not in {tool.name for tool in (await session.list_tools()).tools}
                    retired = await session.call_tool("remote_only", {})
                    assert retired.model_dump(by_alias=True)["isError"]
                    found = tool_data(await session.call_tool("fact_search", {"query": "test"}))
                    assert found["results"] == []
        try:
            asyncio.run(asyncio.wait_for(exercise(), timeout=30))
        except Exception as exc:
            stderr.flush()
            stderr.seek(0)
            raise AssertionError("Shared discovery failed. Gateway stderr:\n" + stderr.read()[-6000:]) from exc
    assert ("POST", "/v2/tools/fact_search") in paths
    assert ("GET", "/v2/capabilities") in paths
    assert ("POST", "/v2/tools/remote_only") in paths
    assert service._threads == {}


@pytest.mark.parametrize("version", [None, "1", "3"])
def test_gateway_rejects_unsupported_api_before_tool_discovery(monkeypatch, version):
    from pharos.gateway import build_app

    monkeypatch.setattr(Client, "capabilities", lambda self: {"api_version": version})
    monkeypatch.setattr(Client, "tools", lambda self: pytest.fail("unsupported API"))
    with pytest.raises(ValueError, match="supports API version '2'"):
        build_app()


@pytest.mark.parametrize("method", ["__init__", "capabilities"])
def test_release_checks_the_client_needed_for_gateway_startup(monkeypatch, method):
    from pharos.resources import PROGRAM, module_specs, validate_release

    specs = module_specs()
    scope = {name: specs[name] for name in ("platform", "http_client", "mcp_gateway")}
    # An installed client can still import even when it no longer accepts a gateway call.
    def incompatible(self, required_extra_argument):
        pass
    monkeypatch.setattr(Client, method, incompatible)
    with pytest.raises(ValueError, match="mcp_gateway cannot call pharos.client:Client"):
        validate_release(PROGRAM, scope)

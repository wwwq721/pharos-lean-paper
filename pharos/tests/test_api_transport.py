"""Real loopback HTTP contract tests, with no model or MCP dependency."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from fastapi import FastAPI
from starlette.responses import PlainTextResponse, RedirectResponse
import pytest
import uvicorn

from pharos import api
from pharos import config as settings
from pharos.client import Client, PharosHTTPError


class StubService:
    def __init__(self):
        self.touched = []
        self.calls = []
        self.result = {"accepted": True, "value": "中文工具结果"}
        self.failure = None

    def capabilities(self):
        self.touched.append("capabilities")
        return {"api_version": 2, "models_started": False}

    def describe_tools(self, role="researcher"):
        self.touched.append(("describe_tools", role))
        names = {
            "reader": ("search",),
            "researcher": ("search", "write"),
            "main": ("search", "revoke"),
            "all": ("search", "write", "revoke"),
        }.get(role, ())
        return [{
            "type": "function", "name": name, "description": f"Tool {name}",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
        } for name in names]

    def call(self, name, arguments, *, author="unknown", role="researcher", caller="unknown"):
        self.calls.append({
            "name": name, "arguments": arguments,
            "author": author, "role": role, "caller": caller,
        })
        if self.failure is not None:
            raise self.failure
        return self.result


@pytest.fixture(autouse=True)
def no_inherited_http_token(monkeypatch):
    monkeypatch.delenv("PHAROS_HTTP_TOKEN", raising=False)


@contextmanager
def serving(app):
    # Pre-bind port zero instead of guessing a free port and racing another test.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = listener.getsockname()[1]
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
        assert server.started, "Loopback test server did not start"
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()
        assert not thread.is_alive(), "Loopback test server did not stop"


def request(base, path, *, data=None, headers=None, method=None):
    req = Request(base + path, data=data, headers=headers or {}, method=method)
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(req, timeout=5) as response:
            return response.status, json.loads(response.read())
    except HTTPError as exc:
        with exc:
            return exc.code, json.loads(exc.read())


def post(base, payload, *, headers=None):
    return request(
        base, "/v2/tools/write", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )


def test_tool_reports_when_normal_material_exceeds_request_limit(monkeypatch):
    monkeypatch.setattr(api, 'MAX_TOOL_REQUEST_BYTES', 256)
    service = StubService()
    with serving(api.create_app(service)) as base:
        status, result = post(base, {'arguments': {'query': 'study notes ' * 30}})
        assert status == 413 and result['error']['code'] == 'request_too_large'
        assert not service.calls
        assert post(base, {'arguments': {'query': 'short notes'}})[0] == 200


def test_health_discovery_and_tool_call_over_actual_http():
    service = StubService()
    with serving(api.create_app(service)) as base:
        client = Client(base, author="研究者", caller="transport-test")
        health = client.health()
        assert health["status"] == "ok" and health["pid"] > 0 and health["api_version"] == "2"
        assert service.touched == [] and service.calls == []
        assert client.capabilities() == {"api_version": 2, "models_started": False}
        assert [tool["name"] for tool in client.tools()] == ["search", "write"]
        assert client.describe_tools() == client.tools()
        arguments = {"query": "量词"}
        assert client.call("write", arguments) == service.result
        assert arguments == {"query": "量词"}
        assert service.calls == [{
            "name": "write", "arguments": {"query": "量词"},
            "author": "研究者", "role": "researcher", "caller": "transport-test",
        }]


def test_research_authorization_survives_parser_probe_timeout(tmp_path, monkeypatch):
    """Real native parsing after a failed diagnostic; no Lean/model is run."""
    from pharos.components import Components
    from pharos.service import ResearchService
    monkeypatch.setattr(Components, '_native_parser_status', staticmethod(
        lambda: {'available':False, 'reason':'probe_timeout after 5 seconds'}))
    monkeypatch.setenv('PHAROS_BLUEPRINT_PYTHON',sys.executable)
    service=ResearchService(tmp_path/'research')
    with serving(api.create_app(service)) as base:
        client=Client(base)
        names={t['name'] for t in client.tools()}
        assert {'blueprint_document_get','blueprint_check','lean_check'} <= names
        assert client.capabilities()['components']['blueprint_parser']['available'] is False
        created=client.call('blueprint_document_create',{'lean_name':'Demo.result'})
        first=client.call('blueprint_document_get',{'document':created['manifest_path']})
        assert first['nodes'] and not first['problems']
        service.components.status['blueprint_parser']={'available':True}
        second=client.call('blueprint_document_get',{'document':created['manifest_path']})
        assert first['document_revision']==second['document_revision']
        assert first['nodes'][0]['node_id']==second['nodes'][0]['node_id']
        with pytest.raises(PharosHTTPError) as rejected:
            Client(base,role='reader').call('file_write',{'path':'forbidden.txt','text':'no'})
        assert rejected.value.status_code==403 and rejected.value.code=='tool_not_allowed'
        assert not (service.root/'forbidden.txt').exists()


@pytest.mark.parametrize('failure,status,code',[
    (ModuleNotFoundError('Missing actual parser dependency'),503,'dependency_unavailable'),
    (RuntimeError('Native Blueprint parser failed: actual worker parse failure'),422,'blueprint_parse_failed'),
])
def test_actual_blueprint_failure_is_not_a_permission_denial(tmp_path, monkeypatch, failure,status,code):
    from pharos import blueprint
    from pharos.components import Components
    from pharos.service import ResearchService
    monkeypatch.setattr(Components,'_native_parser_status',staticmethod(lambda:{'available':False,'reason':'probe_timeout'}))
    def fail(*args,**kwargs):
        raise failure
    monkeypatch.setattr(blueprint,'parse_document',fail)
    service=ResearchService(tmp_path/'research')
    with serving(api.create_app(service)) as base:
        with pytest.raises(PharosHTTPError) as rejected:
            Client(base).call('blueprint_document_get',{'document':'existing.json'})
    assert rejected.value.status_code==status and rejected.value.code==code
    assert not (service.root/'formal/receipts').exists()


def test_native_worker_dependency_failure_reports_real_discovery_error(tmp_path,monkeypatch):
    """Run the actual document bridge; only its native process result is stubbed."""
    from pharos.components import Components
    from pharos.service import ResearchService
    from pharos.blueprint import document
    monkeypatch.setattr(Components,'_native_parser_status',staticmethod(lambda:{'available':False,'reason':'probe_timeout'}))
    service=ResearchService(tmp_path/'research')
    run=document.subprocess.run
    observed=[]
    def missing_dependency(command,*args,**kwargs):
        if len(command)>2 and str(command[1]).endswith('native.py') and '--discover' in command:
            observed.append(command)
            return subprocess.CompletedProcess(command,1,'','ModuleNotFoundError: No module named leanblueprint')
        return run(command,*args,**kwargs)
    monkeypatch.setattr(document.subprocess,'run',missing_dependency)
    with serving(api.create_app(service)) as base:
        client=Client(base)
        created=client.call('blueprint_document_create',{'lean_name':'Demo.result'})
        with pytest.raises(PharosHTTPError) as rejected:
            client.call('blueprint_document_get',{'document':created['manifest_path']})
    assert observed
    assert rejected.value.status_code==422 and rejected.value.code=='blueprint_parse_failed'
    assert 'ModuleNotFoundError' in rejected.value.error['message']
    assert not (service.root/'formal/receipts').exists()


def test_disabled_optional_model_stays_disabled_at_operation(tmp_path,monkeypatch):
    from pharos.components import Components
    from pharos.service import ResearchService
    from pharos.executors import model_api
    monkeypatch.setattr(Components,'_native_parser_status',staticmethod(lambda:{'available':False,'reason':'probe_timeout'}))
    def forbidden(*args,**kwargs):
        pytest.fail('A disabled optional model was started')
    monkeypatch.setattr(model_api,'run',forbidden)
    service=ResearchService(tmp_path/'research')
    service.components.status['model_api']={'available':False,'reason':'optional implementation disabled'}
    with serving(api.create_app(service)) as base:
        with pytest.raises(PharosHTTPError) as rejected:
            Client(base).call('task_create',{'goal':'do not run','executor':'model_api'})
    assert rejected.value.status_code==503 and rejected.value.code=='dependency_unavailable'
    assert not (service.root/'tasks').exists()


def test_source_tools_need_no_managed_installation_registration(tmp_path,monkeypatch):
    from pharos import components
    from pharos.service import ResearchService
    monkeypatch.setattr(components,'module_specs',lambda:{})
    monkeypatch.setattr(components.Components,'_native_parser_status',staticmethod(lambda:{'available':False,'reason':'not probed'}))
    service=ResearchService(tmp_path/'research')
    assert service.program_release['mode']!='managed'
    with serving(api.create_app(service)) as base:
        client=Client(base)
        assert 'file_write' in {t['name'] for t in client.tools()}
        client.call('file_write',{'path':'source-result.txt','text':'ordinary source mode'})
        assert 'ordinary source mode' in json.dumps(client.call('file_read',{'path':'source-result.txt'}))


def test_standalone_client_needs_only_its_modules_and_the_standard_library(tmp_path):
    program = Path(__file__).resolve().parents[2]
    specs = json.loads((program / "modules.json").read_bytes())["modules"]
    for name in ("platform", "http_client"):
        for relative in specs[name]["files"]:
            destination = tmp_path / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(program / relative, destination)
    # -I -S excludes the checkout, user paths and all third-party libraries.
    script = """
import sys
sys.path.insert(0, sys.argv[1])
from pharos.client import Client, PharosHTTPError
client = Client(sys.argv[2], role="reader")
assert client.health()["api_version"] == "2"
assert [item["name"] for item in client.tools()] == ["search"]
assert client.call("search", {"query": "读"})["value"] == "中文工具结果"
try:
    client.call("write", {})
except PharosHTTPError as exc:
    assert exc.status_code == 403 and exc.code == "tool_not_allowed"
else:
    raise AssertionError("Reader was allowed to write")
"""
    with serving(api.create_app(StubService())) as base:
        result = subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c", script,
                                 str(tmp_path), base], cwd=tmp_path, capture_output=True,
                                text=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("server_role,client_role,allowed,denied", [
    ("reader", "all", {"search"}, "write"),
    ("researcher", "main", {"search"}, "revoke"),
    ("researcher", "reader", {"search"}, "write"),
])
def test_requested_role_can_only_reduce_server_tools(server_role, client_role, allowed, denied):
    service = StubService()
    with serving(api.create_app(service, role=server_role)) as base:
        client = Client(base, role=client_role)
        assert {tool["name"] for tool in client.tools()} == allowed
        with pytest.raises(PharosHTTPError) as failure:
            client.call(denied, {})
        assert failure.value.status_code == 403
        assert failure.value.code == "tool_not_allowed"
        assert failure.value.payload["ok"] is False
        assert service.calls == []


@pytest.mark.parametrize("selector", ["demo", None])
def test_retired_project_selector_is_rejected(selector):
    service = StubService()
    with serving(api.create_app(service)) as base:
        status, envelope = post(base, {"project": selector, "arguments": {"query": "x"}})
    assert status == 400
    assert service.calls == []


def test_default_role_and_arguments_are_forwarded_once():
    service = StubService()
    with serving(api.create_app(service)) as base:
        status, envelope = post(base, {"arguments": {"query": "x"}})
    assert status == 200
    assert service.calls == [{"name": "write", "arguments": {"query": "x"},
                              "author": "unknown", "role": "researcher", "caller": "unknown"}]


@pytest.mark.parametrize("payload", [
    [], None, {"arguments": []}, {"project": 17},
    {"arguments": []},
    {"arguments": {"project": "other"}},
    {"role": []},
    {"author": ""},
    {"caller": None},
    {"argumnts": {}},
])
def test_invalid_payloads_are_rejected_before_service_call(payload):
    service = StubService()
    with serving(api.create_app(service)) as base:
        status, envelope = post(base, payload)
    assert status == 400
    assert envelope["ok"] is False and envelope["error"]["code"] == "invalid_request"
    assert service.calls == []


@pytest.mark.parametrize("body", [
    b"not json", b'{"project":"a","project":"b"}',
    b'{"project":"demo","arguments":{"value":NaN}}',
    b'{"project":"demo","arguments":{"value":1e9999}}', b'\xff',
])
def test_invalid_or_ambiguous_json_is_rejected(body):
    service = StubService()
    with serving(api.create_app(service)) as base:
        status, envelope = request(base, "/v2/tools/write", data=body, headers={"Content-Type": "application/json"})
    assert status == 400 and envelope["error"]["code"] == "invalid_json"
    assert service.calls == []


def test_plain_text_json_is_not_a_browser_write_backdoor():
    service = StubService()
    with serving(api.create_app(service)) as base:
        status, envelope = request(base, "/v2/tools/write", data=b'{"project":"demo"}', headers={"Content-Type": "text/plain"})
    assert status == 415 and envelope["error"]["code"] == "unsupported_media_type"
    assert service.calls == []


def test_client_rejects_retired_selector_without_sending_request():
    client = Client("http://127.0.0.1:1")
    with pytest.raises(ValueError, match="no longer supported"):
        client.call("write", {"project": "other"})


def test_tool_rejections_and_tool_errors_remain_tool_results():
    service = StubService()
    service.result = {"accepted": False, "error": "review_unavailable", "verdict": "unreviewed"}
    with serving(api.create_app(service)) as base:
        assert Client(base).call("write", {}) == service.result


@pytest.mark.parametrize("exception,status,code", [
    (ValueError("Invalid selector"), 400, "invalid_request"),
    (PermissionError("Read access only"), 403, "permission_denied"),
    (FileNotFoundError("Unknown material"), 404, "not_found"),
    (KeyError("missing"), 404, "not_found"),
    (RuntimeError("secret=NEVER-EXPOSE-THIS"), 500, "internal_error"),
])
def test_service_exceptions_have_explicit_http_errors(exception, status, code):
    service = StubService()
    service.failure = exception
    with serving(api.create_app(service)) as base:
        with pytest.raises(PharosHTTPError) as failure:
            Client(base).call("write", {})
    assert failure.value.status_code == status and failure.value.code == code
    assert "NEVER-EXPOSE-THIS" not in str(failure.value)


def test_bearer_token_is_required_for_all_endpoints_and_never_in_url(monkeypatch):
    secret = "test-only-token-DO-NOT-PRINT"
    monkeypatch.setenv("PHAROS_HTTP_TOKEN", secret)
    service = StubService()
    with serving(api.create_app(service)) as base:
        for path in ("/health", "/v2/capabilities", "/v2/tools", "/health?token=" + secret):
            status, envelope = request(base, path)
            assert status == 401 and envelope["error"]["code"] == "unauthorized"
            assert secret not in json.dumps(envelope)
        status, _ = request(base, "/health", headers={"Authorization": "Bearer wrong"})
        assert status == 401
        client = Client(base)
        assert client.health()["status"] == "ok"
        assert client.call("write", {}) == service.result
        assert secret not in repr(client) and secret not in client.base_url
        # Credentials are fetched afresh, so rotation does not leave a hidden cached token.
        monkeypatch.delenv("PHAROS_HTTP_TOKEN")
        with pytest.raises(PharosHTTPError) as failure:
            client.health()
        assert failure.value.status_code == 401


@pytest.mark.parametrize("headers,status,code", [
    ({"Host": "rebound.example"}, 403, "loopback_required"),
    ({"Host": "user@localhost"}, 400, "invalid_host"),
    ({"Origin": "https://unrelated.example"}, 403, "origin_not_allowed"),
    ({"Origin": "null"}, 403, "origin_not_allowed"),
])
def test_local_host_and_origin_checks(headers, status, code):
    with serving(api.create_app(StubService())) as base:
        actual_status, envelope = request(base, "/health", headers=headers)
    assert actual_status == status and envelope["error"]["code"] == code


def test_same_origin_requests_are_allowed():
    with serving(api.create_app(StubService())) as base:
        status, envelope = request(base, "/health", headers={"Origin": base})
    assert status == 200 and envelope["result"]["status"] == "ok"


def test_http_endpoint_errors_share_the_envelope():
    with serving(api.create_app(StubService())) as base:
        assert request(base, "/missing")[0:1] == (404,)
        status, envelope = request(base, "/v2/tools", data=b"{}", headers={"Content-Type": "application/json"})
    assert status == 405 and envelope["error"]["code"] == "method_not_allowed"


@pytest.mark.parametrize("base", [
    "http://remote.example", "ftp://localhost", "localhost:8765", "http://user:password@localhost",
    "https://user:password@remote.example", "http://127.0.0.1:99999",
    "http://127.0.0.1/?token=value", "https://remote.example/#fragment",
    "http://127.0.0.1\\@remote.example", "http://local host",
])
def test_client_requires_safe_base_url_without_url_credentials(base):
    with pytest.raises(ValueError):
        Client(base)


@pytest.mark.parametrize("base", ["http://localhost:8765", "http://127.0.0.1", "http://[::1]:8765", "https://remote.example/prefix"])
def test_client_accepts_loopback_http_and_remote_https(base):
    assert Client(base).base_url == base


def test_client_does_not_follow_redirects_or_echo_raw_server_text(monkeypatch):
    app = FastAPI()
    forwarded = []

    @app.get("/v2/capabilities")
    def redirect():
        return RedirectResponse("/capture", status_code=302)

    @app.get("/capture")
    def capture():
        forwarded.append(True)
        return {"ok": True, "result": {}}

    @app.get("/health")
    def non_json():
        return PlainTextResponse("NEVER-EXPOSE-RESPONSE-SECRET")

    monkeypatch.setenv("PHAROS_HTTP_TOKEN", "redirect-test-secret")
    with serving(app) as base:
        client = Client(base)
        with pytest.raises(PharosHTTPError) as failure:
            client.capabilities()
        assert failure.value.status_code == 302 and forwarded == []
        with pytest.raises(PharosHTTPError) as failure:
            client.health()
        assert "NEVER-EXPOSE" not in str(failure.value)


def test_launcher_requires_token_before_importing_service_for_remote_bind(monkeypatch, capsys):
    constructed = []
    monkeypatch.setitem(sys.modules, "pharos.service", SimpleNamespace(
        ResearchService=lambda *a, **kw: constructed.append((a, kw)),
    ))
    with pytest.raises(SystemExit) as failure:
        api.main(["--host", "0.0.0.0"])
    assert failure.value.code == 2 and constructed == []
    assert "requires PHAROS_HTTP_TOKEN" in capsys.readouterr().err


def test_launcher_passes_json_config_and_disables_proxy_headers(tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.json"
    config.write_text('{"backend":{"api_key":"DO-NOT-PRINT-CONFIG"}}', encoding="utf-8")
    constructed = []
    launched = []

    def service_factory(root, config=None):
        constructed.append((root, config))
        return StubService()

    monkeypatch.setitem(sys.modules, "pharos.service", SimpleNamespace(ResearchService=service_factory))
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: launched.append((app, kwargs)))
    monkeypatch.setenv("PHAROS_HTTP_TOKEN", "DO-NOT-PRINT-TOKEN")
    assert api.main(["--root", str(tmp_path), "--config", str(config), "--host", "0.0.0.0"]) == 0
    assert constructed == [(tmp_path.resolve(), {"backend": {"api_key": "DO-NOT-PRINT-CONFIG"},
                                               "data_root": str(tmp_path.resolve())})]
    assert launched[0][1] == {"host": "0.0.0.0", "port": 8765, "proxy_headers": False, "access_log": False}
    output = capsys.readouterr()
    assert "DO-NOT-PRINT" not in output.out + output.err


def test_launcher_rejects_bad_config_without_echoing_contents(tmp_path, capsys):
    config = tmp_path / "invalid.json"
    config.write_text('secret DO-NOT-PRINT-INVALID-CONFIG', encoding="utf-8")
    with pytest.raises(SystemExit):
        api.main(["--config", str(config)])
    assert "DO-NOT-PRINT" not in capsys.readouterr().err


@pytest.mark.parametrize("selection", ["explicit", "environment", "installed"])
def test_configuration_selection_and_failure_have_the_same_effect(tmp_path, monkeypatch, selection):
    installed = tmp_path / "example-install"
    config = installed / "config" / "pharos.json"
    config.parent.mkdir(parents=True)
    monkeypatch.setattr(settings, "__file__", str(installed / "pharos" / "config.py"))
    monkeypatch.delenv("PHAROS_CONFIG", raising=False)
    if selection == "environment":
        monkeypatch.setenv("PHAROS_CONFIG", str(config))
    explicit = config if selection == "explicit" else None
    monkeypatch.setenv("PHAROS_DATA_ROOT", str(tmp_path / "fallback"))
    variable = "PHAROS_LEAN_COMPONENT_TEST"
    monkeypatch.setenv(variable, "before")
    data_root = str(tmp_path / "研究")
    config.write_text(json.dumps({"data_root": data_root, "lean_environment": {variable: 7}}),
                      encoding="utf-8-sig")
    assert settings.load(explicit)["data_root"] == data_root
    assert settings.load(explicit, root=tmp_path)["data_root"] == str(tmp_path.resolve())
    assert os.environ[variable] == "7"
    config.write_text("{}", encoding="utf-8")
    assert settings.load(explicit)["data_root"] == str(tmp_path / "fallback")
    config.write_text('{"data_root":"first-root","data_root":"second-root"}', encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate JSON field"):
        settings.load(explicit)
    config.write_text(json.dumps({"lean_environment": {variable: 8, "OTHER": "unused"}}),
                      encoding="utf-8")
    with pytest.raises(ValueError, match="PHAROS_LEAN_"):
        settings.load(explicit)
    assert os.environ[variable] == "7"


@pytest.mark.parametrize("bad", [{"data_root": []}, {"model_api": []},
                                  {"model_api": {"api_key_env": []}}, {"review_executor": "other"}])
def test_invalid_site_setting_cannot_leave_partially_applied_lean_options(tmp_path, monkeypatch, bad):
    monkeypatch.delenv("PHAROS_DATA_ROOT", raising=False)
    monkeypatch.setenv("PHAROS_LEAN_COMPONENT_TEST", "before")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"data_root": str(tmp_path), "lean_environment": {
        "PHAROS_LEAN_COMPONENT_TEST": "after"}, **bad}), encoding="utf-8")
    with pytest.raises(ValueError):
        settings.load(config)
    assert os.environ["PHAROS_LEAN_COMPONENT_TEST"] == "before"


@pytest.mark.skipif(os.name != "nt", reason="Windows environment variable size limit")
def test_windows_environment_rejection_restores_earlier_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("PHAROS_LEAN_COMPONENT_TEST", "before")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"data_root": str(tmp_path), "lean_environment": {
        "PHAROS_LEAN_COMPONENT_TEST": "after", "PHAROS_LEAN_COMPONENT_LARGE": "a" * 32768}}),
        encoding="utf-8")
    with pytest.raises((OSError, ValueError)):
        settings.load(config)
    assert os.environ["PHAROS_LEAN_COMPONENT_TEST"] == "before"

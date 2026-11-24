"""Local HTTP contract tests: no provider access and only dummy API keys."""

from __future__ import annotations

import copy
import json
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from pharos.executors import model_api


KEY_ENV = "PHAROS_TEST_MODEL_API_KEY"
DUMMY_KEY = "dummy-local-api-key-do-not-use"
TOOLS = [{"type": "function", "name": "add", "description": "Add integers.",
          "parameters": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                         "required": ["a", "b"], "additionalProperties": False}, "strict": True}]
USER = [{"role": "user", "content": "请计算二加三。"}]
REASONING = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque-reasoning-do-not-drop"}
CALL = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "add", "arguments": '{"a":2,"b":3}', "status": "completed"}


def response(output, *, identifier="resp_1", status="completed", usage=None, **extra):
    return {"id": identifier, "status": status, "output": output,
            "usage": usage or {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13,
                               "input_tokens_details": {"cached_tokens": 2}}, **extra}


def final(text='{"answer":5}', **extra):
    return response([{"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                      "content": [{"type": "output_text", "text": text, "annotations": []}]}], **extra)


class Disconnect:
    pass


@contextmanager
def api_server(*replies):
    requests = []
    errors = []
    queue = list(replies)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with lock:
                    record = {"path": self.path, "body": body, "authorization": self.headers.get("Authorization")}
                    requests.append(record)
                    reply = queue.pop(0) if queue else (500, {"error": "Unexpected extra request"}, {})
                if callable(reply) and reply is not Disconnect:
                    reply = reply(record)
                if reply is Disconnect:
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                status, data, headers = reply if isinstance(reply, tuple) else (200, reply, {})
                encoded = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(encoded)
            except ConnectionError:
                pass
            except BaseException as exc:
                errors.append(exc)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not errors


@pytest.fixture(autouse=True)
def dummy_key(monkeypatch):
    monkeypatch.setenv(KEY_ENV, DUMMY_KEY)


def config(url="http://127.0.0.1:1/v1", **extra):
    return {"protocol": "openai_responses", "base_url": url, "api_key_env": KEY_ENV,
            "model": "explicit-test-model", "timeout": 2, "max_turns": 4, **extra}


def execute(settings, *, messages=None, tools=None, call_tool=None, emit=None, cancelled=None, deadline=None):
    return model_api.run(settings, USER if messages is None else messages, TOOLS if tools is None else tools,
                         call_tool or (lambda name, args: args["a"] + args["b"]),
                         emit or (lambda kind, payload: None), cancelled or (lambda: False), deadline)


def test_responses_real_tool_loop_preserves_reasoning_and_all_protocol_items():
    events = []
    messages = copy.deepcopy(USER)
    definitions = copy.deepcopy(TOOLS)
    with api_server(response([REASONING, CALL]), final(identifier="resp_final")) as (url, requests):
        result = execute(config(url, reasoning_effort="future-effort", max_output_tokens=200,
                                parameters={"temperature": 0.1, "reasoning": {"summary": "auto"}}),
                         messages=messages, tools=definitions, emit=lambda *args: events.append(args))
    assert result["status"] == "completed"
    assert result["text"] == '{"answer":5}'
    assert result["provider_response_id"] == "resp_final"
    assert result["usage"] == {"requests": 2, "input_tokens": 20, "output_tokens": 6, "total_tokens": 26,
                               "input_tokens_details": {"cached_tokens": 4}}
    assert len(requests) == 2
    assert requests[0]["path"] == "/v1/responses"
    assert requests[0]["authorization"] == "Bearer " + DUMMY_KEY
    body = requests[1]["body"]
    assert body["input"] == USER + [REASONING, CALL, {"type": "function_call_output", "call_id": "call_1", "output": "5"}]
    assert body["reasoning"] == {"summary": "auto", "effort": "future-effort"}
    assert body["max_output_tokens"] == 200
    assert body["tools"] == TOOLS
    assert body["stream"] is False
    assert messages == USER and definitions == TOOLS
    assert [kind for kind, _ in events] == ["model_request", "model_response", "tool_call", "tool_result", "model_request", "model_response"]
    assert DUMMY_KEY not in json.dumps(events)


def test_chat_tool_schema_and_protocol_loop():
    tool_message = {"role": "assistant", "content": None, "reasoning_content": "provider extension preserved",
                    "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "add", "arguments": CALL["arguments"]}}]}
    first = {"id": "chat_1", "choices": [{"finish_reason": "tool_calls", "message": tool_message}],
             "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}}
    last = {"id": "chat_2", "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": '{"answer":5}'}}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 4, "total_tokens": 19}}
    with api_server(first, last) as (url, requests):
        result = execute(config(url, protocol="openai_chat", reasoning_effort="custom-effort", max_output_tokens=123))
    assert result["status"] == "completed"
    assert result["provider_response_id"] == "chat_2"
    assert requests[0]["path"] == "/v1/chat/completions"
    body = requests[1]["body"]
    assert body["messages"] == USER + [tool_message, {"role": "tool", "tool_call_id": "call_1", "content": "5"}]
    assert body["tools"] == [{"type": "function", "function": {key: value for key, value in TOOLS[0].items() if key != "type"}}]
    assert body["reasoning_effort"] == "custom-effort"
    assert body["max_completion_tokens"] == 123
    assert result["usage"] == {"requests": 2, "prompt_tokens": 23, "completion_tokens": 6, "total_tokens": 29}


@pytest.mark.parametrize("protocol", ["openai_responses", "openai_chat"])
def test_explicit_continuation_only_executes_unfinished_call_ids(protocol):
    calls = []
    second = {**CALL, "id": "fc_2", "call_id": "call_2"}
    if protocol == "openai_responses":
        history = USER + [REASONING, CALL, second, {"type": "function_call_output", "call_id": "call_1", "output": "5"}]
        reply = final()
        input_key = "input"
    else:
        history = USER + [{"role": "assistant", "content": None, "tool_calls": [
            {"id": item["call_id"], "type": "function", "function": {"name": item["name"], "arguments": item["arguments"]}}
            for item in [CALL, second]]}, {"role": "tool", "tool_call_id": "call_1", "content": "5"}]
        reply = {"id": "chat_done", "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "done"}}]}
        input_key = "messages"
    original = copy.deepcopy(history)
    with api_server(reply) as (url, requests):
        result = execute(config(url, protocol=protocol), messages=history,
                         call_tool=lambda name, args: calls.append((name, args)) or 5)
    assert result["status"] == "completed"
    assert calls == [("add", {"a": 2, "b": 3})]
    assert len(requests) == 1
    assert requests[0]["body"][input_key][:-1] == original
    assert history == original


def test_max_turns_is_failure_and_can_be_explicitly_continued():
    calls = []
    with api_server(response([REASONING, CALL]), final()) as (url, requests):
        first = execute(config(url, max_turns=1), call_tool=lambda *args: calls.append(args) or 5)
        assert first["status"] == "failed"
        assert first["error"]["code"] == "max_turns_exceeded"
        assert len(requests) == 1
        second = execute(config(url, max_turns=1), messages=first["conversation"],
                         call_tool=lambda *args: pytest.fail("Completed tool must not be repeated"))
    assert second["status"] == "completed"
    assert len(calls) == 1 and len(requests) == 2
    assert requests[1]["body"]["input"] == first["conversation"]


@pytest.mark.parametrize("protocol", ["openai_responses", "openai_chat"])
def test_provider_schema_excludes_mcp_discovery_metadata(protocol):
    annotated = [{**TOOLS[0], "annotations": {"readOnlyHint": True}}]
    reply = final() if protocol == "openai_responses" else {
        "id": "local", "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}]}
    with api_server(reply) as (url, requests):
        assert execute(config(url, protocol=protocol), tools=annotated)["status"] == "completed"
    sent = requests[0]["body"]["tools"][0]
    if protocol == "openai_chat":
        sent = {"type": sent["type"], **sent["function"]}
    assert sent == TOOLS[0]
    assert annotated[0]["annotations"] == {"readOnlyHint": True}


def test_whitelist_is_checked_for_entire_batch_before_any_execution():
    unauthorized = {**CALL, "id": "fc_bad", "call_id": "call_bad", "name": "delete_everything"}
    with api_server(response([CALL, unauthorized])) as (url, requests):
        result = execute(config(url), call_tool=lambda *args: pytest.fail("No callback is authorized for this batch"))
    assert result["status"] == "failed"
    assert result["error"]["code"] == "unknown_tool"
    assert len(requests) == 1


@pytest.mark.parametrize("arguments", ["[]", "null", "not json", '{"a":NaN}', {"a": 2}])
def test_invalid_arguments_are_not_executed(arguments):
    with api_server(response([{**CALL, "arguments": arguments}])) as (url, _):
        result = execute(config(url), call_tool=lambda *args: pytest.fail("Invalid arguments must not execute"))
    assert result["status"] == "failed"
    assert result["error"]["code"] == "invalid_tool_arguments"


def test_tool_exception_is_recorded_redacted_and_not_replayed_on_continuation():
    events = []
    def bad_tool(*args):
        raise RuntimeError("Cannot finish; dummy credential " + DUMMY_KEY)
    with api_server(response([CALL]), final()) as (url, requests):
        first = execute(config(url), call_tool=bad_tool, emit=lambda *args: events.append(args))
        assert first["status"] == "failed"
        assert first["error"]["code"] == "tool_execution_error"
        output = json.loads(first["conversation"][-1]["output"])
        assert output["error"]["outcome_unknown"] is True
        second = execute(config(url), messages=first["conversation"],
                         call_tool=lambda *args: pytest.fail("The failed callback must not be replayed"))
    assert second["status"] == "completed"
    assert len(requests) == 2
    assert DUMMY_KEY not in json.dumps([first, events])


def test_non_json_tool_result_is_failure_and_not_silently_dropped():
    with api_server(response([CALL])) as (url, _):
        result = execute(config(url), call_tool=lambda *args: {1, 2})
    assert result["status"] == "failed"
    assert result["error"]["code"] == "tool_execution_error"
    assert result["conversation"][-1]["type"] == "function_call_output"


@pytest.mark.parametrize("http_status", [400, 401, 429, 500, 503])
def test_http_errors_are_explicit_redacted_and_never_retried(http_status):
    events = []
    with api_server((http_status, {"error": {"message": DUMMY_KEY}}, {})) as (url, requests):
        result = execute(config(url), emit=lambda *args: events.append(args))
    assert result["status"] == "failed"
    assert result["error"]["http_status"] == http_status
    assert len(requests) == 1
    assert DUMMY_KEY not in json.dumps([result, events])


def test_redirect_is_not_followed_or_forwarded_credentials():
    with api_server(final()) as (destination, destination_requests):
        with api_server((307, {"redirect": True}, {"Location": destination + "/responses"})) as (url, requests):
            result = execute(config(url))
    assert result["status"] == "failed"
    assert result["error"]["http_status"] == 307
    assert len(requests) == 1 and destination_requests == []


@pytest.mark.parametrize("reply", [Disconnect, (200, b"not JSON", {}), (200, b"[]", {})])
def test_unknown_network_result_is_never_retried(reply):
    with api_server(reply) as (url, requests):
        result = execute(config(url))
    assert result["status"] == "unknown"
    assert result["error"]["outcome_unknown"] is True
    assert len(requests) == 1


def test_http_timeout_is_unknown_and_no_tool_runs_after_return():
    release = threading.Event()
    finished = threading.Event()
    def slow_reply(_):
        release.wait(1)
        finished.set()
        return response([CALL])
    with api_server(slow_reply) as (url, requests):
        result = execute(config(url, timeout=0.06), call_tool=lambda *args: pytest.fail("Late response must not execute a tool"))
        release.set()
        assert finished.wait(1)
    assert result["status"] == "unknown"
    assert result["error"]["code"] in {"network_error", "request_timeout"}
    assert len(requests) == 1


def test_cancelled_before_start_makes_no_request_and_needs_no_key(monkeypatch):
    monkeypatch.delenv(KEY_ENV)
    with api_server(final()) as (url, requests):
        result = execute(config(url), cancelled=lambda: True)
    assert result["status"] == "cancelled"
    assert result["usage"]["requests"] == 0 and requests == []


def test_cancellation_during_post_is_cancelled_with_unknown_provider_outcome():
    received = threading.Event()
    release = threading.Event()
    def blocked_reply(_):
        received.set()
        release.wait(1)
        return response([CALL])
    with api_server(blocked_reply) as (url, requests):
        result = execute(config(url), cancelled=received.is_set,
                         call_tool=lambda *args: pytest.fail("Cancellation must prevent tool execution"))
        release.set()
    assert result["status"] == "cancelled"
    assert result["error"]["outcome_unknown"] is True
    assert len(requests) == 1


def test_cancel_after_model_turn_retains_pending_call_for_explicit_continuation():
    stop = threading.Event()
    def emit(kind, payload):
        if kind == "model_response":
            stop.set()
    with api_server(response([REASONING, CALL]), final()) as (url, requests):
        first = execute(config(url), emit=emit, cancelled=stop.is_set,
                        call_tool=lambda *args: pytest.fail("Tool must wait for explicit continuation"))
        assert first["status"] == "cancelled"
        assert first["conversation"] == USER + [REASONING, CALL]
        second = execute(config(url), messages=first["conversation"])
    assert second["status"] == "completed"
    assert len(requests) == 2


def test_cancel_during_callback_records_unknown_output_and_prevents_replay():
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    calls = []
    def blocked_tool(*args):
        calls.append(args)
        started.set()
        release.wait(1)
        finished.set()
        return 5
    with api_server(response([CALL]), final()) as (url, requests):
        first = execute(config(url), call_tool=blocked_tool, cancelled=started.is_set)
        assert first["status"] == "cancelled"
        assert first["error"]["outcome_unknown"] is True
        frozen = copy.deepcopy(first)
        release.set()
        assert finished.wait(1)
        second = execute(config(url), messages=first["conversation"],
                         call_tool=lambda *args: pytest.fail("Interrupted tool must not be replayed"))
    assert json.loads(first["conversation"][-1]["output"])["error"]["code"] == "tool_outcome_unknown"
    assert first == frozen
    assert second["status"] == "completed"
    assert len(calls) == 1 and len(requests) == 2


def test_expired_deadline_is_failure_before_any_request():
    with api_server(final()) as (url, requests):
        result = execute(config(url), deadline=time.monotonic() - 1)
    assert result["status"] == "failed"
    assert result["error"]["code"] == "deadline_exceeded"
    assert requests == []


def test_deadline_during_post_has_unknown_outcome(monkeypatch):
    received = threading.Event()
    release = threading.Event()
    deadline = time.monotonic() + 10
    # Cross the executor's deadline only once the loopback server has the request.
    clock = SimpleNamespace(monotonic=lambda: deadline if received.is_set() else time.monotonic())
    monkeypatch.setattr(model_api, "time", clock)
    def blocked_reply(_):
        received.set()
        release.wait(5)
        return final()
    with api_server(blocked_reply) as (url, requests):
        result = execute(config(url), deadline=deadline)
        release.set()
    assert result["status"] == "unknown"
    assert result["error"]["code"] == "deadline_exceeded"
    assert result["error"]["outcome_unknown"]
    assert len(requests) == 1


@pytest.mark.parametrize("status", ["incomplete", "failed", "cancelled", "in_progress", "queued"])
def test_unfinished_provider_turn_is_not_success_or_permission_to_run_tools(status):
    with api_server(response([REASONING, CALL], status=status), final()) as (url, requests):
        first = execute(config(url), call_tool=lambda *args: pytest.fail("Unfinished turn cannot execute a tool"))
        assert first["status"] == ("cancelled" if status == "cancelled" else "unknown" if status in {"queued", "in_progress"} else "failed")
        assert first["conversation"][1:3] == [REASONING, CALL]
        second = execute(config(url), messages=first["conversation"],
                         call_tool=lambda *args: pytest.fail("Unfinished call must remain unexecuted"))
    assert second["status"] == "completed"
    assert len(requests) == 2


@pytest.mark.parametrize("finish", ["length", "content_filter", None])
def test_chat_incomplete_finish_is_not_success(finish):
    reply = {"id": "chat_truncated", "choices": [{"finish_reason": finish, "message": {"role": "assistant", "content": "partial"}}]}
    with api_server(reply) as (url, requests):
        result = execute(config(url, protocol="openai_chat"))
    assert result["status"] == ("unknown" if finish is None else "failed")
    assert result["text"] == "partial" and len(requests) == 1


@pytest.mark.parametrize("changes,code", [
    ({"protocol": None}, "invalid_config"), ({"model": ""}, "missing_config"),
    ({"base_url": ""}, "missing_config"), ({"api_key_env": None}, "missing_config"),
    ({"api_key_env": "CODEX_ACCESS_TOKEN"}, "invalid_config"),
    ({"base_url": "http://example.com/v1"}, "insecure_endpoint"),
    ({"base_url": "http://localhost.example.com/v1"}, "insecure_endpoint"),
    ({"base_url": "ftp://example.com"}, "invalid_config"),
    ({"base_url": "https://name:password@example.com/v1"}, "invalid_config"),
    ({"base_url": "https://example.com/v1?key=secret"}, "invalid_config"),
    ({"base_url": "https://example.com/v1#fragment"}, "invalid_config"),
    ({"base_url": "https://example.com:99999/v1"}, "invalid_config"),
    ({"base_url": "https://example.com/v1/responses"}, "invalid_config"),
    ({"base_url": " https://example.com/v1"}, "invalid_config"),
    ({"timeout": 0}, "invalid_config"), ({"timeout": float("inf")}, "invalid_config"),
    ({"max_turns": 0}, "invalid_config"), ({"max_turns": 1.5}, "invalid_config"),
    ({"max_turns": True}, "invalid_config"), ({"max_output_tokens": -1}, "invalid_config"),
    ({"reasoning_effort": ""}, "invalid_config"),
    ({"parameters": {"tools": []}}, "invalid_config"),
    ({"parameters": {"previous_response_id": "remote_state"}}, "invalid_config"),
    ({"parameters": {"stream": True}}, "invalid_config"),
    ({"parameters": {"background": True}}, "invalid_config"),
    ({"parameters": {"n": 2}}, "invalid_config"),
    ({"parameters": {"temperature": float("nan")}}, "invalid_config"),
    ({"parameters": {"reasoning": "high"}}, "invalid_config"),
    ({"reasoning_effort": "high", "parameters": {"reasoning": {"effort": "low"}}}, "invalid_config"),
    ({"max_output_tokens": 30, "parameters": {"max_tokens": 10}}, "invalid_config"),
])
def test_invalid_configuration_fails_before_http(changes, code):
    result = execute(config(**changes))
    assert result["status"] == "failed"
    assert result["error"]["code"] == code
    assert result["usage"]["requests"] == 0


def test_missing_key_has_clear_error_and_does_not_fallback_to_other_credentials(monkeypatch):
    monkeypatch.delenv(KEY_ENV)
    result = execute(config())
    assert result["status"] == "failed"
    assert result["error"]["code"] == "missing_api_key"
    assert result["usage"]["requests"] == 0


def test_event_redaction_includes_nested_secrets_and_literal_credential_echoes():
    events = []
    payload = {"password": "private", "nested": {"Authorization": "Bearer other", "safe": DUMMY_KEY}}
    with api_server(final("provider echoed " + DUMMY_KEY)) as (url, requests):
        result = execute(config(url, parameters={"metadata": payload}), emit=lambda *args: events.append(args))
    request_body = [value for kind, value in events if kind == "model_request"][0]["body"]
    assert request_body["metadata"] == {"password": "[REDACTED]", "nested": {"Authorization": "[REDACTED]", "safe": "[REDACTED]"}}
    assert result["text"] == "provider echoed [REDACTED]"
    assert DUMMY_KEY not in json.dumps([events, result])
    assert requests[0]["body"]["metadata"] == payload


def test_failure_of_event_sink_prevents_an_unlogged_request():
    def broken_emit(*args):
        raise RuntimeError("unavailable")
    with api_server(final()) as (url, requests):
        result = execute(config(url), emit=broken_emit)
    assert result["status"] == "failed"
    assert result["error"]["code"] == "event_sink_failed"
    assert requests == []


def test_event_sink_failure_after_response_keeps_usable_protocol_history():
    def broken_response_emit(kind, payload):
        if kind == "model_response":
            raise RuntimeError("unavailable")
    with api_server(response([REASONING, CALL]), final()) as (url, requests):
        first = execute(config(url), emit=broken_response_emit,
                        call_tool=lambda *args: pytest.fail("Failed event sink must stop execution"))
        assert first["status"] == "failed"
        assert first["conversation"] == USER + [REASONING, CALL]
        second = execute(config(url), messages=first["conversation"])
    assert second["status"] == "completed"
    assert len(requests) == 2


def test_provider_error_preserves_available_output_but_does_not_execute_it():
    with api_server(response([REASONING, CALL], status="failed", error={"message": "provider failure"}), final()) as (url, requests):
        result = execute(config(url), call_tool=lambda *args: pytest.fail("Failed provider must not execute a tool"))
        continued = execute(config(url), messages=result["conversation"],
                            call_tool=lambda *args: pytest.fail("Failed provider cannot authorize a later tool execution"))
    assert result["status"] == "failed"
    assert result["error"]["code"] == "provider_error"
    assert result["conversation"][:3] == USER + [REASONING, CALL]
    assert continued["status"] == "completed"
    assert len(requests) == 2


def test_non_json_messages_fail_normally_instead_of_raising():
    result = execute(config(), messages=[{"role": "user", "content": threading.Lock()}])
    assert result["status"] == "failed"
    assert result["error"]["code"] == "invalid_config"
    assert result["usage"]["requests"] == 0

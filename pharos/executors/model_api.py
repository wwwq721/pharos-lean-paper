"""Direct, non-streaming model API execution using only the standard library.

``deadline`` is an absolute ``time.monotonic()`` value. ``timeout`` bounds each
HTTP operation; ``max_turns`` bounds HTTP requests, including tool follow-ups.
The returned conversation can be passed back as ``messages`` for an explicit
continuation with the same protocol. Completed tool call IDs are never replayed.

Only the explicitly named API-key environment variable is read. This module
does not inspect Codex/ChatGPT credentials, subscription tokens, or auth files.
Remote endpoints require HTTPS; plain HTTP is for loopback test servers only.
Redirects and automatic retries are disabled. A timed-out or disconnected POST
has an unknown outcome and must not be silently repeated.

Cancellation cannot recall a request already received by a provider or forcibly
interrupt a synchronous tool callback. Such operations may finish after ``run``
returns. Their uncertain outcome is recorded, and interrupted tool calls receive
an explicit error output so a continuation will not automatically execute them
again. Callers should also make their tools cooperative with cancellation.

Protocol reference (checked 2026-10-30):
https://developers.openai.com/api/docs/guides/function-calling
Responses output items, including reasoning items, are preserved verbatim and
replayed together with function_call_output items.
"""

from __future__ import annotations

import copy
import http.client
import ipaddress
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any


_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_PROTOCOLS = {"openai_responses": "responses", "openai_chat": "chat/completions"}
_RESERVED_PARAMETERS = {
    "model", "input", "messages", "tools", "stream", "stream_options",
    "background", "previous_response_id", "conversation",
}
_SECRET_KEYS = {
    "authorization", "proxy-authorization", "api_key", "apikey", "api-key",
    "access_token", "refresh_token", "password", "secret", "client_secret",
}


class _AdapterError(Exception):
    def __init__(self, status: str, code: str, message: str, **details: Any):
        super().__init__(message)
        self.status = status
        self.error = {"code": code, "message": message, **details}


class _Stopped(_AdapterError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the Authorization header or replay a POST to a redirect.
        return None


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _reject_constant(value: str):
    raise ValueError(f"Non-finite JSON constant: {value}")


def _loads(value: str | bytes) -> Any:
    return json.loads(value, parse_constant=_reject_constant)


def _redact(value: Any, secret: str, *, mask_keys: bool = True) -> Any:
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]") if secret else value
    if isinstance(value, dict):
        return {
            key: ("[REDACTED]" if mask_keys and str(key).lower() in _SECRET_KEYS
                  else _redact(item, secret, mask_keys=mask_keys))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item, secret, mask_keys=mask_keys) for item in value]
    return value


def _positive_number(value: Any, name: str, *, integer: bool = False) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _AdapterError("failed", "invalid_config", f"{name} must be a positive number.")
    if not math.isfinite(value) or value <= 0 or (integer and not isinstance(value, int)):
        raise _AdapterError("failed", "invalid_config", f"{name} must be a positive {'integer' if integer else 'number'}.")
    return value


def _endpoint(base_url: Any, protocol: str) -> str:
    if not isinstance(base_url, str) or not base_url.strip():
        raise _AdapterError("failed", "missing_config", "base_url must be explicitly configured.")
    if base_url != base_url.strip() or any(c.isspace() or ord(c) < 32 for c in base_url):
        raise _AdapterError("failed", "invalid_config", "base_url must not contain whitespace.")
    try:
        parts = urllib.parse.urlsplit(base_url)
        hostname = parts.hostname
        parts.port  # Validate a malformed or out-of-range port before sending anything.
    except ValueError as exc:
        raise _AdapterError("failed", "invalid_config", "base_url is not a valid URL.") from exc
    if (parts.scheme not in {"https", "http"} or not hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment or "\\" in base_url):
        raise _AdapterError("failed", "invalid_config", "base_url must be an HTTP(S) base URL without credentials, query, or fragment.")
    if parts.scheme == "http":
        try:
            loopback = ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            loopback = hostname.lower() == "localhost"
        if not loopback:
            raise _AdapterError("failed", "insecure_endpoint", "Remote model API endpoints require HTTPS; HTTP is allowed only on loopback.")
    path = parts.path.rstrip("/")
    if path.endswith(("/responses", "/chat/completions")):
        raise _AdapterError("failed", "invalid_config", "base_url must not include a model API endpoint.")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path + "/" + _PROTOCOLS[protocol], "", ""))


def _validate(config: dict, messages: list[dict], tools: list[dict], deadline: float | None) -> dict:
    if not isinstance(config, dict):
        raise _AdapterError("failed", "invalid_config", "config must be an object.")
    protocol = config.get("protocol")
    if not isinstance(protocol, str) or protocol not in _PROTOCOLS:
        raise _AdapterError("failed", "invalid_config", "protocol must be openai_responses or openai_chat.")
    endpoint = _endpoint(config.get("base_url"), protocol)
    model = config.get("model")
    if not isinstance(model, str) or not model.strip():
        raise _AdapterError("failed", "missing_config", "model must be explicitly configured.")
    key_env = config.get("api_key_env")
    if not isinstance(key_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env):
        raise _AdapterError("failed", "missing_config", "api_key_env must name an explicit API-key environment variable.")
    if key_env.upper().startswith(("CODEX_", "CHATGPT_")):
        raise _AdapterError("failed", "invalid_config", "Codex/ChatGPT subscription credential variables are not API-key sources.")
    timeout = _positive_number(config.get("timeout", 60.0), "timeout")
    max_turns = _positive_number(config.get("max_turns", 16), "max_turns", integer=True)
    max_output_tokens = config.get("max_output_tokens")
    if max_output_tokens is not None:
        _positive_number(max_output_tokens, "max_output_tokens", integer=True)
    if deadline is not None and (isinstance(deadline, bool) or not isinstance(deadline, (int, float)) or not math.isfinite(deadline)):
        raise _AdapterError("failed", "invalid_config", "deadline must be a finite absolute monotonic time.")
    effort = config.get("reasoning_effort")
    if effort is not None and (not isinstance(effort, str) or not effort.strip()):
        raise _AdapterError("failed", "invalid_config", "reasoning_effort must be a nonempty string when provided.")
    parameters = config.get("parameters", {})
    if not isinstance(parameters, dict) or any(not isinstance(key, str) for key in parameters):
        raise _AdapterError("failed", "invalid_config", "parameters must be an object with string keys.")
    conflicts = sorted(_RESERVED_PARAMETERS.intersection(parameters))
    if conflicts:
        raise _AdapterError("failed", "invalid_config", "parameters cannot override execution fields: " + ", ".join(conflicts))
    if parameters.get("n", 1) != 1:
        raise _AdapterError("failed", "invalid_config", "Only one completion per request is supported (n=1).")
    if max_output_tokens is not None and ("max_output_tokens" in parameters or "max_completion_tokens" in parameters or "max_tokens" in parameters):
        raise _AdapterError("failed", "invalid_config", "Configure the output token limit in one place, using max_output_tokens.")
    if effort is not None and ("reasoning_effort" in parameters or (isinstance(parameters.get("reasoning"), dict) and "effort" in parameters["reasoning"])):
        raise _AdapterError("failed", "invalid_config", "Configure reasoning effort in one place, using reasoning_effort.")
    if protocol == "openai_responses" and "reasoning" in parameters and not isinstance(parameters["reasoning"], dict):
        raise _AdapterError("failed", "invalid_config", "parameters.reasoning must be an object.")
    if not isinstance(messages, list) or any(not isinstance(item, dict) for item in messages):
        raise _AdapterError("failed", "invalid_conversation", "messages must be a list of protocol message objects.")
    if not isinstance(tools, list):
        raise _AdapterError("failed", "invalid_config", "tools must be a list of Responses function objects.")
    names: set[str] = set()
    for tool in tools:
        if (not isinstance(tool, dict) or tool.get("type") != "function"
                or not isinstance(tool.get("name"), str) or not tool["name"].strip()
                or not isinstance(tool.get("parameters"), dict)
                or not isinstance(tool.get("description", ""), str)):
            raise _AdapterError("failed", "invalid_config", "Each tool must be a Responses function object with name and parameters.")
        if tool["name"] in names:
            raise _AdapterError("failed", "invalid_config", "Tool names must be unique.")
        names.add(tool["name"])
    try:
        _json([parameters, messages, tools])
    except (TypeError, ValueError, OverflowError) as exc:
        raise _AdapterError("failed", "invalid_config", "Parameters, messages, and tools must contain finite JSON values.") from exc
    return {"protocol": protocol, "endpoint": endpoint, "model": model,
            "key_env": key_env, "timeout": float(timeout), "max_turns": int(max_turns),
            "max_output_tokens": max_output_tokens, "effort": effort,
            "parameters": copy.deepcopy(parameters), "tool_names": names}


def _checkpoint(cancelled: Callable[[], bool], deadline: float | None, *, in_flight: bool = False):
    try:
        stop = cancelled()
    except Exception as exc:
        raise _AdapterError("unknown" if in_flight else "failed", "cancellation_check_failed", "The cancellation callback failed.", outcome_unknown=in_flight) from exc
    if stop:
        raise _Stopped("cancelled", "cancelled", "Execution was cancelled.", outcome_unknown=in_flight)
    if deadline is not None and time.monotonic() >= deadline:
        raise _Stopped("unknown" if in_flight else "failed", "deadline_exceeded", "The execution deadline was reached.", outcome_unknown=in_flight)


def _invoke(action: Callable[[], Any], cancelled: Callable[[], bool], deadline: float | None,
            *, timeout: float | None = None) -> Any:
    _checkpoint(cancelled, deadline)
    done = threading.Event()
    outcome: list[tuple[bool, Any]] = []

    def worker():
        try:
            outcome.append((True, action()))
        except BaseException as exc:
            outcome.append((False, exc))
        finally:
            done.set()

    end = time.monotonic() + timeout if timeout is not None else None
    threading.Thread(target=worker, daemon=True, name="pharos-model-api-operation").start()
    while not done.wait(0.025):
        _checkpoint(cancelled, deadline, in_flight=True)
        if end is not None and time.monotonic() >= end:
            raise _Stopped("unknown", "request_timeout", "The HTTP request timed out; its provider outcome is unknown.", outcome_unknown=True)
    ok, value = outcome[0]
    if not ok:
        raise value
    return value


def _post(endpoint: str, key: str, body: bytes, timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(endpoint, data=body, method="POST", headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json", "Accept": "application/json",
    })
    # Plain HTTP is loopback-only; never send its key through an ambient proxy.
    handlers = [urllib.request.ProxyHandler({})] if endpoint.startswith("http:") else []
    opener = urllib.request.build_opener(*handlers, _NoRedirect())
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        data = response.read(_MAX_RESPONSE_BYTES + 1)
        status = response.status
    if len(data) > _MAX_RESPONSE_BYTES:
        raise _AdapterError("unknown", "response_too_large", "The provider response exceeded the local size limit.")
    return status, data


def _request_body(settings: dict, conversation: list[dict], tools: list[dict]) -> dict:
    body = copy.deepcopy(settings["parameters"])
    body["model"] = settings["model"]
    body["stream"] = False
    # Service discovery can also carry MCP metadata. Send only the model
    # provider's function fields across this transport boundary.
    functions = [{key: copy.deepcopy(tool[key]) for key in ("name", "description", "parameters", "strict")
                  if key in tool} for tool in tools]
    if settings["protocol"] == "openai_responses":
        body["input"] = copy.deepcopy(conversation)
        body["tools"] = [{"type": "function", **function} for function in functions]
        if settings["effort"] is not None:
            body.setdefault("reasoning", {})["effort"] = settings["effort"]
        if settings["max_output_tokens"] is not None:
            body["max_output_tokens"] = settings["max_output_tokens"]
    else:
        body["messages"] = copy.deepcopy(conversation)
        body["tools"] = [{"type": "function", "function": function} for function in functions]
        if settings["effort"] is not None:
            body["reasoning_effort"] = settings["effort"]
        if settings["max_output_tokens"] is not None:
            body["max_completion_tokens"] = settings["max_output_tokens"]
    return body


def _pending(conversation: list[dict], protocol: str) -> list[dict]:
    calls: dict[str, dict] = {}
    outputs: set[str] = set()
    for item in conversation:
        if protocol == "openai_responses":
            if item.get("type") == "function_call":
                candidates = [{"id": item.get("call_id"), "name": item.get("name"), "arguments": item.get("arguments")}]
            else:
                candidates = []
            if item.get("type") == "function_call_output":
                call_id = item.get("call_id")
                if isinstance(call_id, str):
                    outputs.add(call_id)
        else:
            candidates = []
            raw_calls = item.get("tool_calls", []) if item.get("role") == "assistant" else []
            if not isinstance(raw_calls, list):
                raise _AdapterError("failed", "invalid_conversation", "assistant.tool_calls must be a list.")
            for call in raw_calls:
                if not isinstance(call, dict) or call.get("type") != "function" or not isinstance(call.get("function"), dict):
                    raise _AdapterError("failed", "invalid_conversation", "Only function tool calls are supported.")
                function = call["function"]
                candidates.append({"id": call.get("id"), "name": function.get("name"), "arguments": function.get("arguments")})
            if item.get("role") == "tool" and isinstance(item.get("tool_call_id"), str):
                outputs.add(item["tool_call_id"])
        for call in candidates:
            call_id = call["id"]
            if not isinstance(call_id, str) or not call_id:
                raise _AdapterError("failed", "invalid_conversation", "A function call is missing its call ID.")
            if not isinstance(call["name"], str) or not call["name"]:
                raise _AdapterError("failed", "invalid_conversation", "A function call is missing its function name.")
            if call_id in calls and calls[call_id] != call:
                raise _AdapterError("failed", "invalid_conversation", "A function call ID was reused with different arguments.")
            calls[call_id] = call
    return [call for call_id, call in calls.items() if call_id not in outputs]


def _tool_output(protocol: str, call_id: str, output: str) -> dict:
    if protocol == "openai_responses":
        return {"type": "function_call_output", "call_id": call_id, "output": output}
    return {"role": "tool", "tool_call_id": call_id, "content": output}


def _add_usage(total: dict, usage: Any):
    if not isinstance(usage, dict):
        return
    for key, value in usage.items():
        if key == "requests":
            continue
        if isinstance(value, dict):
            if not isinstance(total.get(key), dict):
                total[key] = {}
            _add_usage(total[key], value)
        elif isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            total[key] = (total.get(key, 0) if isinstance(total.get(key, 0), (int, float)) else 0) + value


def _response_parts(response: dict, protocol: str) -> tuple[list[dict], str, str | None]:
    """Return protocol items, this turn's text, and a terminal error code."""
    if protocol == "openai_responses":
        output = response.get("output", [])
        if not isinstance(output, list) or any(not isinstance(item, dict) for item in output):
            raise _AdapterError("unknown", "invalid_response", "Responses output must be a list of objects.")
        parts = []
        for item in output:
            if item.get("type") != "message":
                continue
            content = item.get("content", [])
            if not isinstance(content, list):
                raise _AdapterError("unknown", "invalid_response", "Responses message content must be a list.")
            for part in content:
                if not isinstance(part, dict):
                    raise _AdapterError("unknown", "invalid_response", "Responses message content must contain objects.")
                value = part.get("text") if part.get("type") == "output_text" else part.get("refusal") if part.get("type") == "refusal" else None
                if isinstance(value, str):
                    parts.append(value)
        text = "".join(parts)
        status = response.get("status")
        return output, text, None if status == "completed" else "provider_" + str(status or "unknown")
    choices = response.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise _AdapterError("unknown", "invalid_response", "Chat Completions must return exactly one choice.")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise _AdapterError("unknown", "invalid_response", "Chat Completions is missing an assistant message.")
    content = message.get("content")
    text = content if isinstance(content, str) else "".join(
        part.get("text", "") for part in content
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    ) if isinstance(content, list) else ""
    finish = choice.get("finish_reason")
    if finish == "tool_calls" and not message.get("tool_calls"):
        raise _AdapterError("unknown", "invalid_response", "The provider ended with tool_calls but supplied no tool calls.")
    if finish == "stop" and message.get("tool_calls"):
        raise _AdapterError("unknown", "invalid_response", "The provider supplied tool calls with an inconsistent finish reason.")
    return [message], text, None if finish in {"stop", "tool_calls"} else "provider_" + str(finish or "unknown")


def run(config: dict, messages: list[dict], tools: list[dict],
        call_tool: Callable[[str, dict], Any], emit: Callable[[str, dict], None],
        cancelled: Callable[[], bool], deadline: float | None = None) -> dict:
    """Run an explicit Responses/Chat tool loop; never retry unknown outcomes.

    ``parameters`` accepts additional JSON request fields, but cannot replace
    model, tools, conversation, streaming, background, or continuation state.
    ``reasoning_effort`` is passed through without a fixed local enumeration.
    ``usage`` sums numeric fields across requests and includes ``requests``.
    Events are model_request/model_response/model_error/tool_call/tool_result/
    run_stopped. Event payloads never contain auth headers and redact the key.
    """
    conversation: list[dict] = []
    if isinstance(messages, list) and all(isinstance(item, dict) for item in messages):
        try:
            _json(messages)
            conversation = copy.deepcopy(messages)
        except (TypeError, ValueError, OverflowError):
            # Invalid caller data must still produce a normal failure result.
            pass
    usage: dict = {"requests": 0}
    response_id = None
    text = ""
    secret = ""

    def event(kind: str, payload: dict):
        try:
            emit(kind, _redact(payload, secret))
        except Exception as exc:
            raise _AdapterError("failed", "event_sink_failed", "The execution event callback failed.") from exc

    def result(status: str, error: dict | None = None) -> dict:
        value = {"status": status, "text": text, "conversation": conversation,
                 "usage": usage, "provider_response_id": response_id}
        if error is not None:
            value["error"] = error
            try:
                event("run_stopped", {"status": status, "error": error})
            except _AdapterError:
                pass
        # Keep protocol fields intact; redact only an actual credential echo.
        return _redact(value, secret, mask_keys=False)

    try:
        settings = _validate(config, messages, tools, deadline)
        _checkpoint(cancelled, deadline)
        secret = os.environ.get(settings["key_env"], "")
        if not secret or not secret.strip():
            raise _AdapterError("failed", "missing_api_key", "The configured API-key environment variable is empty or unset.")
        if "\r" in secret or "\n" in secret:
            raise _AdapterError("failed", "invalid_api_key", "The configured API key contains invalid header characters.")
        tool_definitions = copy.deepcopy(tools)

        while True:
            _checkpoint(cancelled, deadline)
            pending = _pending(conversation, settings["protocol"])
            validated = []
            for call in pending:
                if call["name"] not in settings["tool_names"]:
                    raise _AdapterError("failed", "unknown_tool", "The provider requested a tool outside the supplied whitelist.", tool_name=call["name"], call_id=call["id"])
                try:
                    args = _loads(call["arguments"]) if isinstance(call["arguments"], str) else None
                except (TypeError, ValueError) as exc:
                    raise _AdapterError("failed", "invalid_tool_arguments", "Tool arguments must be a JSON object.", tool_name=call["name"], call_id=call["id"]) from exc
                if not isinstance(args, dict):
                    raise _AdapterError("failed", "invalid_tool_arguments", "Tool arguments must be a JSON object.", tool_name=call["name"], call_id=call["id"])
                validated.append((call, args))
            for call, args in validated:
                _checkpoint(cancelled, deadline)
                event("tool_call", {"call_id": call["id"], "name": call["name"], "arguments": args})
                try:
                    value = _invoke(lambda: call_tool(call["name"], args), cancelled, deadline)
                    output = value if isinstance(value, str) else _json(value)
                except _AdapterError as exc:
                    if exc.error.get("outcome_unknown"):
                        output = _json({"error": {"code": "tool_outcome_unknown", "message": "The tool was interrupted. Its outcome is unknown; do not automatically replay this call."}})
                        conversation.append(_tool_output(settings["protocol"], call["id"], output))
                        event("tool_result", {"call_id": call["id"], "name": call["name"], "output": output, "outcome_unknown": True})
                    raise
                except BaseException as exc:
                    output = _json({"error": {"code": "tool_execution_error", "message": str(exc), "outcome_unknown": True}})
                    conversation.append(_tool_output(settings["protocol"], call["id"], output))
                    event("tool_result", {"call_id": call["id"], "name": call["name"], "output": output, "outcome_unknown": True})
                    raise _AdapterError("failed", "tool_execution_error", "The tool did not return a usable result; the call will not be replayed automatically.", tool_name=call["name"], call_id=call["id"], outcome_unknown=True) from exc
                conversation.append(_tool_output(settings["protocol"], call["id"], output))
                event("tool_result", {"call_id": call["id"], "name": call["name"], "output": output})
                _checkpoint(cancelled, deadline)

            if usage["requests"] >= settings["max_turns"]:
                raise _AdapterError("failed", "max_turns_exceeded", "The model request limit was reached; explicitly continue with the returned conversation.")
            _checkpoint(cancelled, deadline)
            body = _request_body(settings, conversation, tool_definitions)
            encoded = _json(body).encode("utf-8")
            event("model_request", {"protocol": settings["protocol"], "url": settings["endpoint"], "body": body, "turn": usage["requests"] + 1})
            _checkpoint(cancelled, deadline)
            usage["requests"] += 1
            timeout = settings["timeout"]
            if deadline is not None:
                timeout = min(timeout, max(0.001, deadline - time.monotonic()))
            try:
                status, raw = _invoke(lambda: _post(settings["endpoint"], secret, encoded, timeout),
                                      cancelled, deadline, timeout=timeout)
            except _AdapterError:
                raise
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                raise _AdapterError("unknown", "network_error", "The HTTP request failed and its provider outcome is unknown.", detail=str(exc), outcome_unknown=True) from exc
            if not 200 <= status < 300:
                detail = raw.decode("utf-8", errors="replace")[:4000]
                event("model_error", {"http_status": status, "body": detail})
                raise _AdapterError("failed", "http_error", "The model API returned an HTTP error; no automatic retry was attempted.", http_status=status, detail=detail)
            try:
                response = _loads(raw)
            except (ValueError, UnicodeDecodeError) as exc:
                raise _AdapterError("unknown", "invalid_response", "The model API returned invalid JSON; the request outcome cannot be reconstructed.", outcome_unknown=True) from exc
            if not isinstance(response, dict):
                raise _AdapterError("unknown", "invalid_response", "The model API response must be an object.", outcome_unknown=True)
            response_id = response.get("id") if isinstance(response.get("id"), str) else None
            _add_usage(usage, response.get("usage"))
            parse_error = None
            try:
                output, text, terminal_error = _response_parts(response, settings["protocol"])
            except _AdapterError as exc:
                parse_error = exc
            else:
                conversation.extend(copy.deepcopy(output))
            unexecuted = []
            if parse_error is None and (terminal_error or response.get("error")):
                # An unfinished turn cannot authorize execution on a later
                # continuation, even when the event sink also fails.
                for call in _pending(conversation, settings["protocol"]):
                    output = _json({"error": {"code": "provider_turn_unfinished", "message": "This tool was not executed because the provider turn did not complete."}})
                    conversation.append(_tool_output(settings["protocol"], call["id"], output))
                    unexecuted.append({"call_id": call["id"], "name": call["name"], "output": output, "executed": False})
            # Persist usable output before notifying the event sink: an event
            # callback failure must not lose a completed provider turn.
            event("model_response", {"http_status": status, "body": response})
            for payload in unexecuted:
                event("tool_result", payload)
            if response.get("error"):
                raise _AdapterError("failed", "provider_error", "The model API returned a provider error.", detail=response["error"])
            if parse_error is not None:
                raise parse_error
            _checkpoint(cancelled, deadline)
            if terminal_error:
                if terminal_error == "provider_cancelled":
                    status = "cancelled"
                elif terminal_error in {"provider_unknown", "provider_queued", "provider_in_progress"}:
                    status = "unknown"
                else:
                    status = "failed"
                raise _AdapterError(status, terminal_error, "The provider did not complete a usable model turn.", detail=response.get("incomplete_details"))
            if not _pending(conversation, settings["protocol"]):
                return result("completed")
    except _AdapterError as exc:
        return result(exc.status, exc.error)
    except Exception as exc:
        return result("failed", {"code": "adapter_error", "message": "The model adapter could not complete execution.", "detail": str(exc)})

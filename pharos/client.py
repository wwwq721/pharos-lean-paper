"""Independent standard-library client for the Pharos HTTP transport.

The client has no service, MCP, model SDK, or FastAPI dependency. Bearer tokens
are read from the configured environment variable for each request and are
never included in URLs or diagnostic messages. Redirects are rejected so an
unexpected redirect cannot forward credentials to another endpoint.
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class PharosHTTPError(RuntimeError):
    """A transport/API failure; normal tool error dictionaries are not raised.

    ``status_code`` is ``None`` for network/protocol failures. ``payload`` keeps
    a valid API error envelope, and ``error`` is its structured error object.
    """

    def __init__(
        self, code: str, message: str, *, status_code: int | None = None,
        payload: dict | None = None,
    ):
        self.code = code
        self.status_code = status_code
        self.payload = payload
        self.error = payload["error"] if payload and isinstance(payload.get("error"), dict) else {
            "code": code, "message": message,
        }
        prefix = f"HTTP {status_code}: " if status_code is not None else ""
        super().__init__(f"{prefix}{code}: {message}")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _loopback(host: str) -> bool:
    if host.lower().rstrip(".") == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
        mapped = getattr(address, "ipv4_mapped", None)
        return address.is_loopback or (mapped is not None and mapped.is_loopback)
    except ValueError:
        return False


def _nonempty(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


class Client:
    def __init__(
        self, base_url: str, *, author: str = "unknown",
        role: str = "researcher", caller: str = "unknown",
        token_env: str = "PHAROS_HTTP_TOKEN", timeout: float = 360,
    ):
        if not isinstance(base_url, str) or any(c.isspace() for c in base_url) or "\\" in base_url:
            raise ValueError("base_url must be an HTTPS URL or a loopback HTTP URL")
        try:
            parsed = urlsplit(base_url)
            valid = (
                parsed.scheme in {"http", "https"}
                and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and not parsed.query and not parsed.fragment
                and (parsed.scheme == "https" or _loopback(parsed.hostname))
            )
            port = parsed.port
            if not valid or (port is not None and not 1 <= port <= 65535):
                raise ValueError("Invalid base URL")
        except ValueError:
            raise ValueError("base_url must be an HTTPS URL or a loopback HTTP URL") from None
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        self.base_url = base_url.rstrip("/")
        self.author = _nonempty(author, "author")
        self.role = _nonempty(role, "role")
        self.caller = _nonempty(caller, "caller")
        self.token_env = _nonempty(token_env, "token_env")
        self.timeout = timeout
        handlers: list[Any] = [_NoRedirect()]
        # Local calls must stay local even when the host has a global HTTP proxy.
        if _loopback(parsed.hostname):
            handlers.append(ProxyHandler({}))
        self._opener = build_opener(*handlers)

    def _request(self, path: str, payload: dict | None = None) -> Any:
        headers = {"Accept": "application/json"}
        token = os.environ.get(self.token_env)
        if token:
            if any(not 33 <= ord(c) <= 126 for c in token):
                raise ValueError("The HTTP token must contain visible ASCII without whitespace")
            headers["Authorization"] = "Bearer " + token
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(self.base_url + path, data=data, headers=headers)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return self._decode(response.read(), response.status)
        except HTTPError as exc:
            with exc:
                body = exc.read()
                status = exc.code
            return self._decode(body, status)
        except (URLError, TimeoutError, OSError, HTTPException):
            # URLs, request headers and backend exception text need not be logged.
            raise PharosHTTPError("connection_error", "Could not reach the research API") from None

    @staticmethod
    def _decode(body: bytes, status: int) -> Any:
        try:
            envelope = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            code = "http_error" if status >= 300 else "invalid_response"
            raise PharosHTTPError(code, "The API did not return a JSON envelope", status_code=status) from None
        if not isinstance(envelope, dict) or type(envelope.get("ok")) is not bool:
            raise PharosHTTPError("invalid_response", "The API returned an invalid envelope", status_code=status)
        if not envelope["ok"]:
            error = envelope.get("error")
            if not isinstance(error, dict) or not isinstance(error.get("code"), str) or not isinstance(error.get("message"), str):
                raise PharosHTTPError("invalid_response", "The API returned an invalid error envelope", status_code=status)
            raise PharosHTTPError(error["code"], error["message"], status_code=status, payload=envelope)
        if not 200 <= status < 300:
            raise PharosHTTPError("http_error", "The API returned an HTTP error", status_code=status, payload=envelope)
        if "result" not in envelope:
            raise PharosHTTPError("invalid_response", "The API response has no result", status_code=status)
        return envelope["result"]

    def health(self) -> dict:
        result = self._request("/health")
        if not isinstance(result, dict):
            raise PharosHTTPError("invalid_response", "Health must be an object")
        return result

    def capabilities(self) -> dict:
        result = self._request("/v2/capabilities")
        if not isinstance(result, dict):
            raise PharosHTTPError("invalid_response", "Capabilities must be an object")
        return result

    def tools(self) -> list[dict]:
        result = self._request("/v2/tools?" + urlencode({"role": self.role}))
        if not isinstance(result, list) or any(not isinstance(tool, dict) for tool in result):
            raise PharosHTTPError("invalid_response", "Tools must be a list of objects")
        return result

    def describe_tools(self) -> list[dict]:
        """Service-compatible spelling of :meth:`tools`."""
        return self.tools()

    def call(self, name: str, arguments: dict) -> dict:
        name = _nonempty(name, "name")
        if any(not (c.isascii() and (c.isalnum() or c in "_-")) for c in name):
            raise ValueError("name must be a tool name containing letters, numbers, '_' or '-'")
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        arguments = dict(arguments)
        if "project" in arguments:
            raise ValueError("project is no longer supported; all tools use the shared data root")
        result = self._request("/v2/tools/" + quote(name, safe=""), {
            "arguments": arguments, "author": self.author,
            "role": self.role, "caller": self.caller,
        })
        if not isinstance(result, dict):
            raise PharosHTTPError("invalid_response", "Tool result must be an object")
        return result

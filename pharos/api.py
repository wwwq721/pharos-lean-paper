"""Small HTTP transport for :class:`pharos.service.ResearchService`.

Run ``python -m pharos.api --root PATH`` to serve on loopback. This module
does not construct a service or start a model when imported. A non-loopback
listener requires ``PHAROS_HTTP_TOKEN``; credentials are accepted only in an
``Authorization: Bearer`` header.

Successful responses are ``{"ok": true, "result": ...}``. Transport failures
use ``{"ok": false, "error": {"code": ..., "message": ...}}`` and an HTTP
error status. A tool's own result, including a rejection or tool error, stays
inside ``result`` without reinterpretation.
"""

from __future__ import annotations

import argparse
import hmac
import ipaddress
import os
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from pharos.core._util import decode_json
from pharos.maintenance import MaintenanceActive
from pharos.components import DependencyUnavailable

MAX_TOOL_REQUEST_BYTES = 16 * 1024 * 1024


class Service(Protocol):
    def capabilities(self) -> dict: ...

    def describe_tools(self, role: str = "researcher") -> list[dict]: ...

    def call(
        self,
        name: str,
        arguments: dict,
        *,
        author: str = "unknown",
        role: str = "researcher",
        caller: str = "unknown",
    ) -> dict: ...


def _is_loopback(host: str) -> bool:
    if host.lower().rstrip(".") == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
        mapped = getattr(address, "ipv4_mapped", None)
        return address.is_loopback or (mapped is not None and mapped.is_loopback)
    except ValueError:
        return False


def _validate_token(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or any(not 33 <= ord(c) <= 126 for c in value):
        raise ValueError("PHAROS_HTTP_TOKEN must contain visible ASCII without whitespace")
    return value


def _error(status: int, code: str, message: str, **headers: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"ok": False, "error": {"code": code, "message": message}},
        headers=headers or None,
    )


def _success(result: Any) -> JSONResponse:
    return JSONResponse({"ok": True, "result": result})


def _authority(value: str, scheme: str) -> tuple[str, int]:
    if not value or any(c.isspace() for c in value) or "\\" in value:
        raise ValueError("Invalid Host")
    parsed = urlsplit("//" + value)
    if (
        parsed.netloc != value
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or value.endswith(":")
    ):
        raise ValueError("Invalid Host")
    port = parsed.port
    return parsed.hostname.lower().rstrip("."), port or (443 if scheme == "https" else 80)


def _same_origin(origin: str, host: tuple[str, int], scheme: str) -> bool:
    try:
        parsed = urlsplit(origin)
        return (
            parsed.scheme == scheme
            and parsed.scheme in {"http", "https"}
            and parsed.path == ""
            and not parsed.query
            and not parsed.fragment
            and _authority(parsed.netloc, parsed.scheme) == host
        )
    except ValueError:
        return False


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def create_app(
    service: Service, *, role: str = "researcher", token: str | None = None
) -> FastAPI:
    """Wrap a service without widening the server's configured tool role.

    ``token=None`` reads ``PHAROS_HTTP_TOKEN`` at app construction. Roles,
    authors and callers are capability/source labels, not authenticated users.
    An anonymous app also rejects non-loopback peers and non-local Host headers
    if another launcher accidentally exposes its listener.
    """
    server_role = _text(role, "role")
    secret = _validate_token(os.environ.get("PHAROS_HTTP_TOKEN") if token is None else token)
    app = FastAPI(title="Pharos research API", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        try:
            if len(request.headers.getlist("host")) != 1:
                return _error(400, "invalid_host", "Exactly one Host header is required")
            host = _authority(request.headers["host"], request.url.scheme)
        except ValueError:
            return _error(400, "invalid_host", "Invalid Host header")

        if secret is None:
            peer = request.client.host if request.client is not None else ""
            if not _is_loopback(peer) or not _is_loopback(host[0]):
                return _error(403, "loopback_required", "Anonymous access requires loopback")
        else:
            authorization = request.headers.getlist("authorization")
            supplied = authorization[0] if len(authorization) == 1 else ""
            scheme, _, credential = supplied.partition(" ")
            if scheme.lower() != "bearer" or not hmac.compare_digest(
                credential.encode("utf-8"), secret.encode("ascii")
            ):
                return _error(
                    401, "unauthorized", "A valid Bearer token is required",
                    **{"WWW-Authenticate": "Bearer"},
                )

        origins = request.headers.getlist("origin")
        if origins and (len(origins) != 1 or not _same_origin(origins[0], host, request.url.scheme)):
            return _error(403, "origin_not_allowed", "Cross-origin requests are not allowed")
        access = getattr(service, "access", None)
        if request.url.path != "/health" and access and access.paused():
            return _error(503, "maintenance", "Pharos data maintenance is in progress")
        try:
            return await call_next(request)
        except Exception:
            # Do not include exception reprs: backend configuration may contain secrets.
            return _error(500, "internal_error", "The research service failed")

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException):
        if exc.status_code == 404:
            return _error(404, "not_found", "Unknown API endpoint")
        if exc.status_code == 405:
            return _error(405, "method_not_allowed", "Method not allowed", **(exc.headers or {}))
        return _error(exc.status_code, "http_error", "The request could not be completed")

    async def describe(requested_role: str) -> list[dict]:
        ceiling = await run_in_threadpool(service.describe_tools, server_role)
        selected = ceiling if requested_role == server_role else await run_in_threadpool(
            service.describe_tools, requested_role
        )
        if not isinstance(ceiling, list) or not isinstance(selected, list):
            raise TypeError("Invalid tool descriptions")
        if any(not isinstance(t, dict) or not isinstance(t.get("name"), str) for t in ceiling + selected):
            raise TypeError("Invalid tool descriptions")
        allowed = {tool["name"] for tool in ceiling}
        return [tool for tool in selected if tool["name"] in allowed]

    @app.get("/health")
    async def health():
        # Health is independent of service initialization, storage, and models.
        root = getattr(service, "root", None)
        access = getattr(service, "access", None)
        result = {"status": "maintenance" if access and access.paused() else "ok", "pid": os.getpid(), "api_version": "2",
                  "data_root": str(root) if root is not None else None}
        release = getattr(service, "program_release", None)
        if release is not None:
            result["program_release"] = {key: release[key] for key in ("mode", "head", "program_root")}
        return _success(result)

    @app.get("/v2/capabilities")
    async def capabilities():
        result = await run_in_threadpool(service.capabilities)
        if not isinstance(result, dict):
            raise TypeError("Invalid capabilities")
        return _success(result)

    @app.get("/v2/tools")
    async def tools(request: Request):
        try:
            requested_role = _text(request.query_params.get("role", server_role), "role")
            return _success(await describe(requested_role))
        except ValueError as exc:
            return _error(400, "invalid_request", str(exc))

    @app.post("/v2/tools/{name}")
    async def call_tool(name: str, request: Request):
        # Finish small requests before returning a structured error on Windows,
        # but count actual bytes before buffering an oversize request.
        body = bytearray()
        async for chunk in request.stream():
            if len(chunk) > MAX_TOOL_REQUEST_BYTES - len(body):
                return _error(413, 'request_too_large', 'Tool requests may contain at most 16 MiB. Pass saved materials by path.')
            body.extend(chunk)
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return _error(415, "unsupported_media_type", "Content-Type must be application/json")
        try:
            payload = decode_json(body)
        except (ValueError, UnicodeDecodeError):
            return _error(400, "invalid_json", "The body must be valid JSON without duplicate fields")
        try:
            if not isinstance(payload, dict):
                raise ValueError("The JSON body must be an object")
            if set(payload) - {"arguments", "author", "role", "caller"}:
                raise ValueError("Unexpected request fields")
            arguments = payload.get("arguments", {})
            if not isinstance(arguments, dict):
                raise ValueError("arguments must be an object")
            arguments = dict(arguments)
            if "project" in arguments:
                raise ValueError("project is no longer supported")
            author = _text(payload.get("author", "unknown"), "author")
            caller = _text(payload.get("caller", "unknown"), "caller")
            requested_role = _text(payload.get("role", server_role), "role")
            descriptions = await describe(requested_role)
            if name not in {tool["name"] for tool in descriptions}:
                return _error(403, "tool_not_allowed", "The tool is not available for this server and role")
            result = await run_in_threadpool(
                service.call, name, arguments, author=author,
                role=requested_role, caller=caller,
            )
            if not isinstance(result, dict):
                raise TypeError("Invalid tool result")
            return _success(result)
        except MaintenanceActive as exc:
            return _error(503, "maintenance", str(exc))
        except (DependencyUnavailable, ImportError) as exc:
            return _error(503, "dependency_unavailable", str(exc))
        except PermissionError as exc:
            return _error(403, "permission_denied", str(exc))
        except FileNotFoundError as exc:
            return _error(404, "not_found", str(exc))
        except KeyError:
            return _error(404, "not_found", "The requested resource was not found")
        except RuntimeError as exc:
            if str(exc).startswith(('Native Blueprint parser failed:', 'Native Blueprint input discovery failed:')):
                return _error(422, "blueprint_parse_failed", str(exc))
            raise
        except ValueError as exc:
            return _error(400, "invalid_request", str(exc))

    return app


def main(argv: list[str] | None = None) -> int:
    """Start the HTTP service; this is a launcher, not a business-command CLI."""
    parser = argparse.ArgumentParser(description="Serve the Pharos research HTTP API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--config", type=Path, help="UTF-8 JSON configuration object")
    parser.add_argument("--role", default="researcher", help="Server tool capability ceiling")
    args = parser.parse_args(argv)
    try:
        token = _validate_token(os.environ.get("PHAROS_HTTP_TOKEN"))
    except ValueError:
        parser.error("PHAROS_HTTP_TOKEN must contain visible ASCII without whitespace")
    if not args.host or not args.host.strip():
        parser.error("--host must be non-empty")
    if not _is_loopback(args.host) and token is None:
        parser.error("Non-loopback --host requires PHAROS_HTTP_TOKEN")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    from .config import load
    try:
        config = load(args.config, root=args.root)
    except (OSError, ValueError, UnicodeError):
        parser.error("Cannot read Pharos configuration; check the JSON settings and data root")
    try:
        # Import only after launcher validation; importing api has no service side effects.
        from .service import ResearchService
        service = ResearchService(Path(config['data_root']), config=config)
        app = create_app(service, role=args.role, token=token)
    except Exception:
        parser.error("Cannot initialize Pharos; check --root and configuration")
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False, access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

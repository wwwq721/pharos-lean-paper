"""HTTP-backed MCP entry point, shared by module launch and embedding hosts."""

from __future__ import annotations


def build_app(role: str | None = None):
    """Build the common HTTP adapter without importing the service eagerly."""
    from .adapter import build_app as build_http_app

    return build_http_app(role=role)


def __getattr__(name):
    # Keep existing service-side imports available without loading role policy
    # when only the remote gateway is installed.
    if name in {'ALL_TOOLS', 'ROLE_TOOLS', 'tools_for'}:
        from . import roles
        return getattr(roles, name)
    raise AttributeError(name)


__all__ = ["build_app", "tools_for", "ROLE_TOOLS", "ALL_TOOLS"]

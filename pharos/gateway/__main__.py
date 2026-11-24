"""Run the pharos gateway as a stdio MCP server: ``python -m pharos.gateway``.

Any stdio MCP host may launch this module. ``PHAROS_ROLE`` selects tools and
``PHAROS_API_URL`` selects the common service; no Codex-specific launcher is needed.
"""

from .adapter import build_app

if __name__ == "__main__":
    build_app().run()

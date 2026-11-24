"""External literature search services used by the gateway."""

from __future__ import annotations

def __getattr__(name):
    if name in {'search', 'RESULT_FIELDS'}:
        from . import matlas
        return getattr(matlas, name)
    raise AttributeError(name)

__all__ = ["search", "RESULT_FIELDS"]

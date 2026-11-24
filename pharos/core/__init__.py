"""Project stores, content addressing, and BM25 ranking.

``FactGraph`` holds verifier-accepted facts; ``GlobalMemory`` holds shared
findings that have not necessarily been verified.
"""

from __future__ import annotations

from importlib import import_module


def __getattr__(name):
    # A standalone process lock, text ranker or HTTP adapter has no dependency
    # on a fact store. Keep the original public names for existing callers.
    if name == 'bm25':
        return import_module('.bm25', __name__)
    if name in {'FactGraph', 'parse_frontmatter', 'serialize_fact', 'statement_of'}:
        return getattr(import_module('.factgraph', __name__), name)
    if name in {'EXTERNAL_REF_KEYS', 'GLOBAL_KINDS', 'Fact', 'clean_external_refs', 'compute_fact_id'}:
        return getattr(import_module('.schema', __name__), name)
    if name == 'GlobalMemory':
        return import_module('.global_memory', __name__).GlobalMemory
    raise AttributeError(name)


__all__ = [
    "FactGraph",
    "GlobalMemory",
    "Fact",
    "GLOBAL_KINDS",
    "EXTERNAL_REF_KEYS",
    "clean_external_refs",
    "compute_fact_id",
    "serialize_fact",
    "parse_frontmatter",
    "statement_of",
    "bm25",
]

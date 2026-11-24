"""Shared findings stored in one append-only JSONL file per kind, with BM25 search."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import bm25
from ._util import read_jsonl
from .journal import FindingJournal
from .schema import GLOBAL_KINDS


# path -> (bytes consumed, entries, tokens); per process, discardable.
_TAIL: Dict[Path, tuple] = {}


class GlobalMemory(FindingJournal):
    """Optional exploration tools over the shared append-only records."""

    def read(self, kind: str) -> List[Dict[str, Any]]:
        """All entries of a kind."""
        return read_jsonl(self._path(kind))

    def _tail(self, kind: str):
        """(entries, tokens) for one kind, extended from the file's unread tail."""
        path = self._path(kind)
        if not path.exists():
            return [], []
        size = path.stat().st_size
        offset, entries, tokens = _TAIL.get(path, (0, [], []))
        if size < offset:                                  # rewritten: start over
            offset, entries, tokens = 0, [], []
        if size > offset:
            with path.open("rb") as f:
                f.seek(offset)
                chunk = f.read()
            cut = chunk.rfind(b"\n") + 1                 # only complete lines
            for line in chunk[:cut].decode("utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                entries.append(entry)
                tokens.append(bm25.tokenize(json.dumps(entry, ensure_ascii=False)))
            _TAIL[path] = (offset + cut, entries, tokens)
        return entries, tokens

    def get(self, entry_id: str) -> Optional[Dict[str, Any]]:
        """One entry by id (any kind), from the cached tails."""
        for kind in GLOBAL_KINDS:
            for e in self._tail(kind)[0]:
                if e.get("id") == entry_id:
                    return e
        return None

    def search(
        self, query: str, kinds: Optional[List[str]] = None, limit_per_kind: int = 10
    ) -> Dict[str, Any]:
        """Rank findings from the chosen kinds (default: all) with BM25.

        Parsed entries and tokens are cached; each call reads the appended tail.
        """
        out: Dict[str, Any] = {}
        for kind in (kinds or list(GLOBAL_KINDS)):
            entries, docs = self._tail(kind)
            scores = bm25.bm25_scores(query, docs)
            ranked = []
            for e, s in sorted(zip(entries, scores), key=lambda p: -p[1]):
                if s <= 0 or len(ranked) >= limit_per_kind:
                    break
                ranked.append({"score": s, "entry": e})
            out[kind] = {"count": len(ranked), "results": ranked}
        return {"query": query, "results_by_kind": out}

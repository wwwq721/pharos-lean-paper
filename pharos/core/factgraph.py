"""Shared content-addressed fact DAG, derived search and revocation archive.

Each fact is a Markdown file with frontmatter and statement/proof sections.
The gateway verifies submissions before calling ``add``. This module handles
storage, search, and graph dependencies.
"""

from __future__ import annotations

import json
import hashlib
import shutil
from functools import wraps
from pathlib import Path
from typing import Dict, List, Optional

from .fact_files import (AmbiguousLegacyFact, FactFiles, fact_content_digest, parse_frontmatter, read_fact_content,
                         recorded_fact_id, search_text_and_statement, section_of, serialize_fact, statement_of)
from . import bm25
from ._util import append_jsonl, atomic_text, utc_now, utf8_text
from pharos.platform import file_lock
from .schema import Fact, clean_external_refs, compute_fact_id, canonical_fact_content, normalize_fact_text

# facts_dir -> {fact_id: (mtime_ns, size, tokens, statement)}; per process,
# discardable — the files remain the only truth.
_INDEX: Dict[Path, Dict[str, tuple]] = {}


def _locked_graph(operation):
    """Serialize operations on the graph resource, without owning a conversation."""
    @wraps(operation)
    def locked(self, *args, **kwargs):
        with file_lock(self.dir / ".write.lock"):
            return operation(self, *args, **kwargs)
    return locked


class FactGraph:
    """One data root; fact files retain their original IDs and definitions."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.files = FactFiles(self.root)
        self.dir = self.files.facts_dir.parent
        self.facts_dir = self.files.facts_dir
        self.revoked_dir = self.files.revoked_dir
        self.revocation_log = self.dir / "revocation_log.jsonl"
        self.verification_dir = self.files.verification_dir

    def _path(self, fact_id: str) -> Path:
        return self.files.fact_path(fact_id)

    @_locked_graph
    def add(
        self,
        *,
        author: str,
        statement: str,
        proof: str,
        predecessors: Optional[List[str]] = None,
        glossary_introduces: Optional[Dict[str, str]] = None,
        intuition: str = "",
        external_refs: Optional[List[Dict[str, object]]] = None,
        reviewed_predecessors: dict[str, str] | None = None,
        exact_reuse: bool = False,
    ) -> str:
        """Write a verified fact; return its content-addressed fact_id.

        Refuses a revoked predecessor (cascade integrity). Idempotent: identical
        content reuses its original ID without rewriting its file. ``external_refs`` is structured
        bibliography for cited external results; it does not affect the fact_id.
        A reviewed publication uses exact_reuse so it cannot bind a new verdict
        to an older rendering that only matches after whitespace or predecessor sorting.
        """
        predecessors = list(predecessors or [])
        glossary_introduces = dict(glossary_introduces or {})
        external_refs = clean_external_refs(external_refs)
        if reviewed_predecessors is not None and set(reviewed_predecessors) != set(predecessors):
            raise ValueError('Missing frozen review material for a declared predecessor')
        for pid in predecessors:
            if self.files.fact_path(pid, revoked=True).exists():
                raise ValueError(f"predecessor_revoked: {pid}")
            if not self.exists(pid):
                raise ValueError(f"predecessor_missing: {pid}")
            if reviewed_predecessors is not None and self.get_raw(pid) != reviewed_predecessors[pid]:
                raise ValueError(f'Reviewed predecessor changed before publication: {pid}')
        content = dict(
            predecessors=predecessors,
            glossary_introduces=glossary_introduces,
            statement=statement,
            proof=proof,
        )
        canonical = canonical_fact_content(**content)
        matches = {}
        for directory, revoked in ((self.facts_dir, False), (self.revoked_dir, True)):
            for path in directory.glob('*.md'):
                raw = path.read_text(encoding='utf-8')
                try:
                    existing = read_fact_content(raw)
                except AmbiguousLegacyFact as exc:
                    # Legacy Markdown contains the literal statement and proof. An unrelated
                    # damaged file cannot match. A possible match (including a revoked one)
                    # must be investigated rather than reused or reissued under another ID.
                    plain = normalize_fact_text(raw)
                    if canonical['statement'] in plain and canonical['proof'] in plain:
                        raise AmbiguousLegacyFact(f'{path.stem}: {exc}') from exc
                    continue
                if canonical_fact_content(**existing) == canonical:
                    if revoked:
                        raise ValueError('fact_content_revoked: ' + path.stem)
                    if recorded_fact_id(raw) != path.stem:
                        raise ValueError('Existing original does not identify ' + path.stem)
                    matches[path.stem] = [key for key in content if existing[key] != content[key]]
        if len(matches) > 1:
            raise ValueError('ambiguous_existing_facts: ' + ', '.join(sorted(matches)))
        if matches:
            existing_id, differences = next(iter(matches.items()))
            if exact_reuse and differences:
                raise ValueError(f"Existing fact {existing_id} differs from the reviewed fields: {', '.join(differences)}")
            return existing_id
        fact_id = compute_fact_id(**content)
        if self._path(fact_id).exists() or self.files.fact_path(fact_id, revoked=True).exists():
            raise ValueError('fact_id_collision: ' + fact_id)
        fact = Fact(
            fact_id=fact_id, author=author,
            predecessors=predecessors.copy(), statement=statement, proof=proof,
            glossary_introduces=glossary_introduces.copy(), intuition=intuition,
            external_refs=external_refs,
        )
        raw = serialize_fact(fact)
        restored = read_fact_content(raw)
        differences = [key for key in content if restored[key] != content[key]]
        if recorded_fact_id(raw) != fact_id:
            differences.append('fact_id')
        if differences:
            raise ValueError('Serialized fact differs from the reviewed submission: ' + ', '.join(differences))
        self.facts_dir.mkdir(parents=True, exist_ok=True)
        atomic_text(self._path(fact_id), raw)
        return fact_id

    def exists(self, fact_id: str) -> bool:
        return self._path(fact_id).exists()

    def list(self) -> List[str]:
        if not self.facts_dir.exists():
            return []
        return sorted(p.stem for p in self.facts_dir.glob("*.md"))

    def get_raw(self, fact_id: str) -> Optional[str]:
        """The fact's markdown (agents read markdown directly)."""
        record = self.files.current(fact_id)
        return record.text if record else None

    def verification_record(self, fact_id: str, *, strict: bool = False) -> dict | None:
        path = self.files.association_path(fact_id)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or not record:
                raise ValueError('Formal association must be a nonempty JSON object')
            return record
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            if strict:
                raise
            return None

    @_locked_graph
    def search(self, query: str, limit: Optional[int] = 10, *, formal_entries=None,
               fact_ids=None, include_facts=True, fact_terms=None,
               defer_empty_statements=False, unavailable=None) -> List[Dict[str, object]]:
        """Rank fact files with BM25, returning ``{fact_id, score, statement}``.

        The process-local cache tracks file timestamps and sizes, reading only
        new or changed files. Fact files remain the source of truth.
        """
        if limit is not None and limit <= 0:
            return []
        fids = self.list() if include_facts else []
        if fact_ids is not None:
            fids = [fid for fid in fids if fid in fact_ids]
        if defer_empty_statements and not query.strip():
            # Label-only browsing has no text corpus to rank. Read the statement
            # only for rows that survive filters, the page limit and projection.
            rows = [{'kind': 'fact', 'fact_id': fid, 'score': 0.0} for fid in fids]
            rows.extend({**entry, 'score': 0.0} for entry in formal_entries or ())
            rows.sort(key=lambda row: row.get('name', row.get('fact_id', '')))
            return rows if limit is None else rows[:limit]
        idx = _INDEX.setdefault(self.facts_dir, {})
        for gone in set(idx) - set(fids):
            del idx[gone]
        for fid in fids:
            st = self._path(fid).stat()
            key = (st.st_mtime_ns, st.st_size)
            if fid not in idx or idx[fid][:2] != key:
                raw = self.get_raw(fid) or ""
                try:
                    document, statement = search_text_and_statement(raw)
                except AmbiguousLegacyFact as exc:
                    idx.pop(fid, None)
                    if unavailable is not None:
                        unavailable.append({'fact_id': fid, 'reason': str(exc)})
                    continue
                idx[fid] = (*key, bm25.tokenize(document), statement)
        fids = [fid for fid in fids if fid in idx]
        rows = [{"kind": "fact", "fact_id": fid, "statement": idx[fid][3]} for fid in fids]
        # Exact associated formal names/types remain searchable after their
        # display is merged into the prose card. These terms are derived input.
        documents = [idx[f][2] + bm25.tokenize((fact_terms or {}).get(f, '')) for f in fids]
        for supplied in formal_entries or []:
            row = dict(supplied)
            search_text = row.pop('_search_text', row.get('name', '') + ' ' + row.get('statement', ''))
            rows.append(row)
            documents.append(bm25.tokenize(search_text))
        scores = bm25.bm25_scores(query, documents)
        ranked = [{**row, 'score': score} for row, score in zip(rows, scores)
                  if score > 0 or not query.strip()]
        ranked.sort(key=lambda row: (-row['score'], row.get('name', row.get('fact_id', ''))))
        return ranked if limit is None else ranked[:limit]

    def predecessors(self, fact_id: str) -> List[str]:
        raw = self.get_raw(fact_id) or ""
        return parse_frontmatter(raw)["predecessors"]  # type: ignore[return-value]

    def external_refs(self, fact_id: str) -> List[Dict[str, object]]:
        """The fact's structured external bibliography (``[]`` if none / absent)."""
        raw = self.get_raw(fact_id) or ""
        return parse_frontmatter(raw)["external_refs"]  # type: ignore[return-value]

    @_locked_graph
    def set_external_refs(self, fact_id: str, external_refs: List[Dict[str, object]]) -> List[Dict[str, object]]:
        """Replace a fact's ``external_refs`` in place — the reference auditor's
        write path. Touches only this mutable frontmatter line; the body and the
        content-addressed ``fact_id`` are unchanged (refs are not hashed). Returns
        the normalized refs written. Raises if the fact does not exist."""
        p = self._path(fact_id)
        if not p.exists():
            raise ValueError(f"unknown fact_id: {fact_id}")
        refs = clean_external_refs(external_refs)
        new_line = "external_refs: " + json.dumps(refs, ensure_ascii=False)
        lines = p.read_text(encoding="utf-8").split("\n")
        # frontmatter is between the first '---' (line 0) and the next '---'
        close = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if close is None:
            raise ValueError(f"malformed fact file (no frontmatter close): {fact_id}")
        idx = next((i for i in range(1, close) if lines[i].startswith("external_refs:")), None)
        if idx is not None:
            lines[idx] = new_line
        else:
            lines.insert(close, new_line)
        atomic_text(p, "\n".join(lines))
        return refs

    def descendants(self, fact_id: str) -> List[str]:
        """All facts that (transitively) depend on ``fact_id``."""
        out: List[str] = []
        seen = set()
        frontier = [fact_id]
        while frontier:
            cur = frontier.pop()
            for fid in self.list():
                if fid in seen:
                    continue
                if cur in self.predecessors(fid):
                    out.append(fid)
                    seen.add(fid)
                    frontier.append(fid)
        return out

    @_locked_graph
    def revoke(self, fact_id: str, reason: str) -> List[str]:
        """Cascade-revoke ``fact_id`` and everything depending on it. Moves the
        files into ``_revoked/`` and logs each. Returns the revoked ids."""
        if not self.exists(fact_id):
            raise ValueError(f"unknown fact_id: {fact_id}")
        to_revoke = [fact_id] + self.descendants(fact_id)
        self.revoked_dir.mkdir(parents=True, exist_ok=True)
        for fid in to_revoke:
            src = self._path(fid)
            if src.exists():
                shutil.move(str(src), str(self.files.fact_path(fid, revoked=True)))
            append_jsonl(
                self.revocation_log,
                {
                    "timestamp_utc": utc_now(),
                    "fact_id": fid,
                    "reason": reason,
                    "revoked_as_dependent_of": fid != fact_id and fact_id or None,
                },
            )
        return to_revoke

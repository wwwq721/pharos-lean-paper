"""Shared append-only records used by reviews and optional exploration tools."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Optional

from ._util import append_jsonl, utc_now
from .schema import GLOBAL_KINDS


class FindingJournal:
    """Append original findings and verification events in their existing on-disk format."""

    def __init__(self, root: Path) -> None:
        self.dir = Path(root) / "global_memory"

    def _path(self, kind: str) -> Path:
        if kind not in GLOBAL_KINDS:
            raise ValueError(f"unknown kind '{kind}'. Known: {sorted(GLOBAL_KINDS)}")
        return self.dir / f"{kind}.jsonl"

    def append(
        self,
        kind: str,
        claim: str,
        evidence: str,
        author: str,
        *,
        verifiable: Optional[bool] = None,
        links: Optional[Dict[str, Any]] = None,
        glossary: Optional[Dict[str, str]] = None,
        write_deadline: float | None = None,
        **extra: Any,
    ) -> str:
        """Publish a finding (claim + evidence). Returns its id.

        ``verifiable`` defaults to the kind's default; objectively-checkable
        kinds require non-empty ``evidence`` (a proof/construction). ``glossary``
        (symbol -> definition) is optional but encouraged: define your symbols
        and give the relevant definitions, so the finding stays readable and
        carries cleanly into a fact.
        """
        if kind not in GLOBAL_KINDS:
            raise ValueError(f"unknown kind '{kind}'. Known: {sorted(GLOBAL_KINDS)}")
        if verifiable is None:
            verifiable = GLOBAL_KINDS[kind]
        if verifiable and not (evidence or "").strip():
            raise ValueError(f"kind '{kind}' is verifiable and requires explicit evidence")
        ts = utc_now()
        entry_id = hashlib.sha256(
            json.dumps([kind, claim, author, ts], ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]
        append_jsonl(
            self._path(kind),
            {
                "id": entry_id,
                "timestamp_utc": ts,
                "author": author,
                "kind": kind,
                "claim": claim,
                "evidence": evidence,
                "verifiable": verifiable,
                "status": "unverified" if verifiable else "open",
                "fact_id": None,
                "links": links or {},
                "glossary": glossary or {},
                **extra,
            },
            deadline=write_deadline,
        )
        return entry_id

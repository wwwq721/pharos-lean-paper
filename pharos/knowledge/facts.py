"""Observable properties. Label definitions combine these observations in JSON."""
from __future__ import annotations

from pathlib import Path

from pharos.core import FactGraph
from .catalog import SIGNALS


class FactSignals:
    """Evaluate only the requested sources, scoped to one fact and one read."""

    def __init__(self, root: Path, fact_id: str, *, record: dict | None = None, raw=None):
        self.root = root
        self.fact_id = fact_id
        self.record = record
        self.raw = raw
        self._checks = {}

    def verification(self, *, include_review=True):
        if include_review not in self._checks:
            from .groups import fact_verification
            self._checks[include_review] = fact_verification(self.root, self.fact_id, include_review=include_review)
        return self._checks[include_review]

    def __call__(self, source: str):
        if source == 'fact.accepted':
            return FactGraph(self.root).exists(self.fact_id)
        if source not in SIGNALS or not source.startswith('verification.'):
            raise ValueError('Unknown fact observation: ' + source)
        field = source.split('.')[1]
        needs_review = field not in {'formalization_status', 'formal_proof_status'}
        if not needs_review and self._checks.get(True, {}).get('freshness') == 'valid':
            return self._checks[True][field]
        return self.verification(include_review=needs_review)[field]


def lean_signal(entry: dict, source: str):
    """A declaration has a kernel status but does not inherit a Chinese review."""
    if source not in SIGNALS or 'lean' not in SIGNALS[source].targets:
        raise ValueError('Unknown Lean declaration observation: ' + source)
    field = 'proof_status' if source == 'verification.formal_proof_status' else 'freshness'
    return entry['verification'][field]

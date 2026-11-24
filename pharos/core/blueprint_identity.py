"""Canonical identities; evidence receipts are deliberately not identities."""
from __future__ import annotations
import hashlib
import json
from urllib.parse import quote
from uuid import UUID


def canonical_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':')).encode('utf-8')


def node_id(document_id: str, revision: str, label: str) -> str:
    document_id = str(UUID(document_id))
    if len(revision) != 64 or any(c not in '0123456789abcdef' for c in revision):
        raise ValueError('document revision must be a lowercase SHA-256')
    if not isinstance(label, str) or not label:
        raise ValueError('node label is required')
    return f'bp/{document_id}/{revision}/{quote(label, safe="")}'


def correspondence_group_id(fact_id: str, fact_content_sha256: str, members: list[dict]) -> str:
    if not fact_id or len(fact_content_sha256) != 64 or any(
            c not in '0123456789abcdef' for c in fact_content_sha256):
        raise ValueError('a fact and its exact content SHA-256 are required')
    endpoints = {}
    for member in members:
        endpoint = {key: member.get(key) for key in ('module', 'name', 'revision')}
        if any(not isinstance(value, str) or not value for value in endpoint.values()):
            raise ValueError('unresolved declaration cannot form a correspondence group')
        revision = endpoint['revision']
        if len(revision) != 64 or any(c not in '0123456789abcdef' for c in revision):
            raise ValueError('declaration revision must be a lowercase SHA-256')
        endpoints[canonical_bytes(endpoint)] = endpoint
    if not endpoints:
        raise ValueError('at least one resolved declaration is required')
    payload = {'fact_id': fact_id, 'fact_content_sha256': fact_content_sha256,
               'members': [endpoints[key] for key in sorted(endpoints)]}
    return hashlib.sha256(canonical_bytes(payload)).hexdigest()

"""Derive registration inputs from the current Blueprint source, never a JSON draft."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import re

from pharos.core._util import atomic_text, data_path
from pharos.core.fact_files import FactFiles

_LITERAL = re.compile(r'\\textbackslash\{\}|\\textasciicircum\{\}|\\textasciitilde\{\}|\\[{}$%&#_]')
_INFRA = re.compile(r'\\(?:label|lean|uses)\s*\{[^{}]*\}|\\(?:leanok|mathlibok|notready)\b')
_MATH_FIELDS = {'contexts', 'assumptions', 'conclusion', 'statement', 'proof', 'uses', 'lean', 'reuse_fact_id',
                'deduplication', 'scope', 'uses_meaning', 'validated_examples'}
_ITEM_METADATA = {'blueprint_label', 'title', 'units', 'source_facts'}


def literal_text(text):
    inverse = {r'\textbackslash{}': '\\', r'\textasciicircum{}': '^', r'\textasciitilde{}': '~'}
    return _LITERAL.sub(lambda m: inverse.get(m[0], m[0][1:]), text)


def _body(root, source, *, proof=False):
    data = data_path(root, source['path']).read_bytes()[source['start']:source['end']]
    if hashlib.sha256(data).hexdigest() != source['content_sha256']:
        raise ValueError('Blueprint source changed while deriving the registration input')
    text = data.decode('utf-8')
    opening = re.match(r'\\begin\s*\{[^{}]+\}', text)
    if opening is None:
        raise ValueError('The mathematical source is not a complete located environment')
    text = text[opening.end():]
    if proof:
        target = re.match(r'\s*\{[^{}]+\}', text)
        if target is None:
            raise ValueError('A proof must have its explicit source target')
        text = text[target.end():]
    text = re.sub(r'\\end\s*\{[^{}]+\}\s*$', '', text)
    return literal_text(_INFRA.sub('', text).strip())


def thin_metadata(metadata, *, document_revision=None):
    """Keep identities/provenance and receipt-derived caches, not editable prose."""
    result = {k: v for k, v in metadata.items() if k not in _MATH_FIELDS and k != 'lemmas'}
    result['format'] = 2
    result['source_of_truth'] = 'Blueprint mathematical source and proof-stage uses; JSON contains metadata only'
    result['lemmas'] = {key: {k: v for k, v in item.items() if k in _ITEM_METADATA}
                        for key, item in metadata.get('lemmas', {}).items()}
    if document_revision:
        result['blueprint_document_revision'] = document_revision
    return result


def derive_catalogue(root, metadata, document_view):
    """Return an ephemeral view used by the existing independent fact review flow."""
    if document_view.get('problems'):
        raise ValueError('Resolve the Blueprint structural/reference problems before registering facts')
    result = thin_metadata(metadata, document_revision=document_view['document_revision'])
    source_nodes = document_view['nodes']
    by_label = {label: node for node in source_nodes for label in (node['label'], *node.get('aliases', []))}
    for node in source_nodes:
        if node['label'].startswith('lemma:'):
            key = node['label'][6:]
            result['lemmas'].setdefault(key, {'blueprint_label': node['label'], 'title': key, 'units': [], 'source_facts': []})
    keys_by_node = {}
    for key, item in result['lemmas'].items():
        node = by_label.get(item.get('blueprint_label', ''))
        if node is None:
            raise ValueError('A registered catalogue identity has no current Blueprint node: ' + key)
        keys_by_node[node['node_id']] = key
    for key, item in result['lemmas'].items():
        node = by_label[item['blueprint_label']]
        item.update(statement=_body(root, node['source']), proof='', uses=[],
                    lean=[c['name'] for c in node['lean_candidates']], node_id=node['node_id'])
        binding = node.get('fact_binding') or {}
        if (binding.get('fact_id') and binding.get('registration_source_sha256') ==
                hashlib.sha256(item['statement'].encode('utf-8')).hexdigest()):
            original = FactFiles(root).resolve_fact(binding['fact_id'])
            if original.revision == binding.get('fact_content_sha256'):
                item['reuse_fact_id'] = binding['fact_id']
        proofs = node.get('proofs', [])
        selected = document_view.get('manifest', {}).get('primary_proofs', {}).get(node['label'])
        if len(proofs) > 1 and not selected:
            raise ValueError('Choose primary_proofs in the manifest before registering a node with multiple proofs: ' + key)
        proof = next((p for p in proofs if p['proof_id'] == selected), None) if selected else (proofs[0] if proofs else None)
        if selected and proof is None:
            raise ValueError('The selected registration proof is absent from the current node')
        uses = list(node.get('statement_uses', []))
        if proof:
            item['proof'] = _body(root, proof['source'], proof=True)
            uses.extend(proof.get('uses', []))
            item['selected_proof_id'] = proof['proof_id']
            item['lean'].extend(c['name'] for c in proof.get('lean_candidates', []))
        for label in dict.fromkeys(uses):
            used = by_label.get(label)
            if used is None:
                # A versioned external use must first resolve to an exact fact
                # identity; never silently use today's document or label.
                raise ValueError('Registration predecessor is not resolved to an exact local fact/node: ' + label)
            predecessor = keys_by_node.get(used['node_id']) or (used.get('fact_binding') or {}).get('fact_id')
            if not predecessor:
                raise ValueError('The used node has no registered fact identity: ' + label)
            item['uses'].append(predecessor)
    return result


def refresh_catalogue(root, *, metadata_path='知识整理/引理登记.json', document_view=None):
    root = Path(root).resolve()
    path = data_path(root, metadata_path)
    metadata = json.loads(path.read_text(encoding='utf-8'))
    if document_view is None:
        from pharos.blueprint import parse_document
        document_view = parse_document(root, metadata['blueprint_document'])
    view = derive_catalogue(root, metadata, document_view)
    # Refresh only the disposable view/metadata. Mathematical source files and
    # the archived old JSON are never written or used as refresh inputs.
    atomic_text(path, json.dumps(thin_metadata(view, document_revision=view['blueprint_document_revision']),
                               ensure_ascii=False, indent=2) + '\n')
    return view


def upgrade_reader_source(text):
    """Move the maintained project's existing registration consumer to this view."""
    begin = text.index('def statement(doc, item):')
    end = text.index('\ndef same_text', begin)
    text = text[:begin] + 'def statement(doc, item):\n    return item["statement"]\n\n' + text[end:]
    needle = '    remote = client.call("file_read", {"path": PROGRESS})'
    if '    if doc.get("blueprint_document"):' in text:
        begin = text.index('    if doc.get("blueprint_document"):')
        end = text.index(needle, begin)
        text = text[:begin] + text[end:]
    injection = ('    from pharos.knowledge.lemma_catalogue import derive_catalogue\n'
                 '    source_view = client.call("blueprint_document_get", {"document":doc["blueprint_document"]})\n'
                 '    doc = derive_catalogue(ROOT, doc, source_view)\n'
                 '    items = doc["lemmas"]\n')
    if '    source_view = client.call("blueprint_document_get"' not in text:
        text = text.replace(needle, injection + needle, 1)
    return text

"""Read source-derived Blueprint nodes and relations without running a compiler."""
from __future__ import annotations
import base64
import hashlib
import json
from pathlib import Path
from pharos.core.blueprint_identity import canonical_bytes, node_id as make_node_id
from pharos.core.fact_files import FactFiles, statement_of
from pharos.core._util import data_path
from pharos.integrations import formal


def documents(root, document=None, document_id=None):
    from pharos.blueprint import parse_document
    from pharos.blueprint.registry import is_paper_document, legacy_paper_ids
    root = Path(root).resolve()
    selected = document is not None or document_id is not None
    paths = [data_path(root, document)] if document else sorted(root.rglob('*.tex.blueprint.json'))
    legacy_ids = legacy_paper_ids(root) if not selected else set()
    for path in paths:
        if not document:
            relative = path.relative_to(root)
            if any(part.casefold() in {'fact_graph', 'global_memory', 'tasks', 'formal'}
                   or part.casefold().startswith('.pharos-paper-') for part in relative.parts):
                continue
            # Avoid opening active paper sources in a default knowledge query.
            if not selected and is_paper_document(root, path, manifest={}, legacy_ids=legacy_ids):
                continue
            try:
                manifest = json.loads(path.read_bytes())
            except (OSError, ValueError):
                if not selected:
                    continue
                raise
            if not isinstance(manifest, dict) or not manifest.get('document_id'):
                continue
            if document_id and manifest['document_id'] != document_id:
                continue
            if not selected and is_paper_document(root, path, manifest=manifest, legacy_ids=legacy_ids):
                continue
        doc = parse_document(root, path)
        if document_id and doc['document_id'] != document_id:
            continue
        yield path.relative_to(root).as_posix(), doc


def nodes(root, *, document=None, document_id=None, document_revision=None, node_id=None, label=None):
    if not document_id and node_id:
        parts = node_id.split('/')
        if len(parts) == 4 and parts[0] == 'bp':
            document_id = parts[1]
    for path, doc in documents(root, document, document_id):
        if document_revision and doc['document_revision'] != document_revision:
            continue
        for node in doc['nodes']:
            if (node_id and node['node_id'] != node_id) or (label and label not in (node['label'], *node.get('aliases', []))):
                continue
            yield {'kind': 'blueprint_node', 'document': path, 'document_id': doc['document_id'],
                   'document_revision': doc['document_revision'], **node,
                   'unresolved': doc.get('unresolved', []), '_document': doc}


def _historical_node(root, requested, *, deadline=None):
    """Read only source snapshots bound to an actually adopted exact review."""
    from .groups import read_group_record
    root = Path(root).resolve()
    import time
    for path in sorted((root / 'formal/blueprint/groups').glob('*/*.json')):
        if deadline is not None and time.monotonic() >= deadline:
            from pharos.blueprint.document import BlueprintTimeout
            raise BlueprintTimeout('historical_resolution', 'Historical node resolution timed out')
        try:
            header = json.loads(path.read_bytes())
            if not any(scope.get('node_id') == requested for scope in header.get('source_scopes', [])):
                continue
            record = read_group_record(root, path.parent.name, path.stem)
            if not record.get('_review') or not formal._accepted(record['_review'].get('response')):
                continue
            for doc in record.get('source_documents', []):
                for node in doc.get('nodes', []):
                    if node.get('node_id') != requested or make_node_id(doc['document_id'], doc['document_revision'], node['label']) != requested:
                        continue
                    files = sorted([{'path':item['path'],'sha256':item['sha256']} for item in doc['files']], key=lambda x:x['path'])
                    editable = {k:v for k,v in doc['manifest'].items() if k not in
                        {'document_revision','nodes','node_id','build_projection','files','problems','unresolved'}}
                    computed = hashlib.sha256(canonical_bytes({'files':files,'parser':doc['parser'],'manifest':editable})).hexdigest()
                    if computed != doc['document_revision']:
                        raise ValueError('Historical document fingerprint differs from its frozen sources')
                    source = node['source']
                    original = next(item for item in doc['files'] if item['path'] == source['path'])
                    data = data_path(root, original['snapshot_path']).read_bytes()
                    if hashlib.sha256(data).hexdigest() != original['sha256']:
                        raise ValueError('Historical source snapshot changed')
                    fragment = data[source['start']:source['end']]
                    if hashlib.sha256(fragment).hexdigest() != source['content_sha256']:
                        raise ValueError('Historical node source range changed')
                    return {'kind':'blueprint_node', 'node_id':requested, 'label':node['label'],
                            'type':node['type'], 'document':doc['document'], 'document_id':doc['document_id'],
                            'document_revision':doc['document_revision'],
                            'source':{**source, 'snapshot_path':original['snapshot_path']},
                            'source_text':fragment.decode('utf-8'), 'status':'historical_snapshot',
                            'fact_binding':node.get('fact_binding'),
                            'review_scopes':[scope for scope in record['source_scopes'] if scope['node_id'] == requested],
                            'document_snapshot':{'manifest':doc['manifest'], 'parser':doc['parser'],
                                                 'files':doc['files']},
                            'unresolved':[{'kind':'historical_semantics',
                                'reason':'Original source is retained; derived dependencies require its exact parser version.'}]}
        except (OSError, ValueError, KeyError, TypeError, StopIteration):
            continue
    return None


def read_node(root, **selection):
    try:
        rows = list(nodes(root, **{k: v for k, v in selection.items() if v is not None}))
    except (ImportError, OSError, ValueError, RuntimeError):
        if not (selection.get('node_id') or all(selection.get(k) for k in ('document_id','document_revision','label'))):
            raise
        rows = []
    if len(rows) == 1:
        return {k: v for k, v in rows[0].items() if not k.startswith('_')}
    if len(rows) > 1:
        raise ValueError('Select exactly one Blueprint node and version')
    requested = selection.get('node_id')
    if not requested and all(selection.get(k) for k in ('document_id','document_revision','label')):
        requested = make_node_id(selection['document_id'], selection['document_revision'], selection['label'])
    if requested:
        historical = _historical_node(root, requested)
        if historical:
            return historical
    raise ValueError('Exact Blueprint node version is unavailable or unresolved')


def _endpoint(node):
    return {'kind': 'blueprint_node', **{k: node[k] for k in ('node_id', 'document_id', 'document_revision', 'label')}}


def _relation(kind, source, target, scope, document):
    binding = {'document': document, 'node_id': source['node_id'], 'type': kind,
               'target': target, **scope}
    encoded = base64.urlsafe_b64encode(canonical_bytes(binding)).decode('ascii').rstrip('=')
    return {'schema_version': '3', 'relation_id': f'3/{kind}/{encoded}', 'type': kind,
            'source': source, 'target': target, 'source_scope': scope}


def literal_tex(text):
    table = {'\\': r'\textbackslash{}', '{': r'\{', '}': r'\}', '$': r'\$', '%': r'\%',
             '&': r'\&', '#': r'\#', '_': r'\_', '^': r'\textasciicircum{}', '~': r'\textasciitilde{}'}
    return ''.join(table.get(c, c) for c in text)


def binding_confirmed(root, node, binding, raw):
    basis = binding.get('basis') or {}
    if not basis.get('path') or not basis.get('sha256'):
        return None
    data = data_path(root, basis['path']).read_bytes()
    if hashlib.sha256(data).hexdigest() != basis['sha256']:
        return None
    if binding.get('migration_origin') == 'verbatim_fact_statement':
        names = ','.join(c['name'] for c in node['lean_candidates'])
        expected = ('\\begin{declaration}\\label{' + node['label'] + '}\\lean{' + names + '}\n'
                    + literal_tex(statement_of(raw)) + '\n\\end{declaration}')
        src = node['source']
        content = data_path(root, src['path']).read_bytes()[src['start']:src['end']]
        return binding.get('coverage', 'unreviewed') if content == expected.encode('utf-8') else None
    from .groups import list_group_records, group_info
    coverages = set()
    for record in list_group_records(root, binding['fact_id']):
        if (record['fact_content_sha256'] == binding['fact_content_sha256'] and record.get('_review') and
                formal._accepted(record['_review'].get('response')) and
                any(scope['node_id'] == node['node_id'] and scope['stage'] == 'statement'
                    for scope in record['source_scopes'])):
            info = group_info(root, record)
            if info.get('freshness') == 'valid' and info.get('correspondence_status') == 'matched':
                coverages.add(info.get('coverage', 'unreviewed'))
    return next(iter(coverages)) if len(coverages) == 1 else ('unreviewed' if coverages else None)


def relations(root, kind, **selection):
    rows, unresolved = [], []
    fact_id = selection.pop('fact_id', None)
    for node in nodes(root, **{k: v for k, v in selection.items() if v is not None}):
        binding = node.get('fact_binding') or {}
        if fact_id and binding.get('fact_id') != fact_id:
            continue
        source = _endpoint(node)
        if kind == 'blueprint_fact':
            if not binding:
                continue
            try:
                original = FactFiles(root).resolve_fact(binding['fact_id'], binding['fact_content_sha256'])
                confirmation = binding_confirmed(root, node, binding, original.text)
            except (OSError, ValueError, KeyError):
                confirmation = None
            if confirmation is None:
                unresolved.append({'node_id': node['node_id'], 'code': 'unconfirmed_fact_binding', 'binding': binding})
                continue
            target = {'kind': 'fact', **{k: binding[k] for k in ('fact_id', 'fact_content_sha256')}}
            row = _relation(kind, source, target, {'stage': 'statement'}, node['document'])
            row['coverage'] = confirmation
            rows.append(row)
            continue
        stages = [('statement', None, node.get('statement_uses', []), node.get('lean_candidates', []))]
        stages += [('proof', p['proof_id'], p.get('uses', []), p.get('lean_candidates', [])) for p in node.get('proofs', [])]
        for stage, proof_id, uses, candidates in stages:
            scope = {'stage': stage, **({'proof_id': proof_id} if proof_id else {})}
            if kind == 'blueprint_uses':
                by_label = {label: n for n in node['_document']['nodes'] for label in (n['label'], *n.get('aliases', []))}
                for label in uses:
                    target_node = by_label.get(label)
                    if target_node:
                        target = _endpoint({**target_node, 'document_id': node['document_id'], 'document_revision': node['document_revision']})
                    else:
                        candidates = [edge for edge in node['_document'].get('build_projection', {}).get('external_dependencies', [])
                                      if edge['source_node_id'] == node['node_id'] and edge['label'] == label
                                      and edge['stage'] == stage and edge.get('proof_id') == proof_id]
                        if len(candidates) != 1:
                            unresolved.append({'node_id': node['node_id'], 'code': 'unresolved_uses', 'label': label, **scope})
                            continue
                        target = {'kind':'blueprint_node', **{k:v for k,v in candidates[0]['target'].items() if k != 'document'}}
                    rows.append(_relation(kind, source, target, scope, node['document']))
            elif kind == 'blueprint_lean':
                for candidate in candidates:
                    entries = formal.declaration_entries(Path(root), name=candidate['name'], include_internal=True)
                    if len(entries) != 1:
                        unresolved.append({'node_id': node['node_id'], 'code': 'unresolved_lean_candidate', **candidate, **scope})
                        continue
                    entry = formal.current_declaration(Path(root), {**entries[0], 'score': 0}, {}, include_stale=True)
                    if entry is None:
                        unresolved.append({'node_id': node['node_id'], 'code': 'unresolved_lean_candidate', **candidate, **scope})
                        continue
                    target = {'kind': 'lean', **{k: entry[k] for k in ('module', 'name', 'revision')}}
                    rows.append(_relation(kind, source, target, scope, node['document']))
            else:
                raise ValueError('Unknown Blueprint relation type')
    return rows, unresolved


def get_relation(root, relation_id):
    version, kind, encoded = relation_id.split('/')
    if version != '3':
        raise ValueError('Blueprint relations require knowledge schema 3')
    binding = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
    rows, _ = relations(root, kind, document=binding['document'], node_id=binding['node_id'])
    return next((r for r in rows if r['relation_id'] == relation_id), None)

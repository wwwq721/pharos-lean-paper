"""Version-bound paper claims: validate coverage and real evidence, not semantics.

The independent paper reviewer judges mathematical correspondence. This module
checks the review's precise scopes and resolves its selected kernel evidence.
It never compiles Lean and never promotes an older correspondence to a route audit.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from pharos.tasks import digest, paper_requirements as requirements

LEVELS = ('ordinary', 'statements', 'proof_route')
COMPARISONS = ('objects', 'quantifiers', 'norms', 'measures', 'constants', 'strictness', 'witnesses')
RECEIPT_BINDING = ('receipt_file', 'receipt_sha256', 'source', 'source_sha256')
PROOF_STATUS_TEXT = {
    'verified': '本证明已由 Lean 核验',
    'statement_only': '命题有 Lean 证明，本证明未核验',
    'unverified': '本证明未取得 Lean 核验',
}


def _source(source):
    return {key: source[key] for key in ('path', 'start', 'end', 'content_sha256')}


def inventory(document):
    """Every actual statement and displayed proof, including alternate proofs."""
    result = []
    for node in document['nodes']:
        result.append({'node_id': node['node_id'], 'stage': 'statement',
                       'type': node['type'],
                       'source': _source(node['source']), 'uses': node['statement_uses'],
                       'lean_candidates': sorted(c['name'] for c in node['lean_candidates'])})
        for proof in node['proofs']:
            result.append({'node_id': node['node_id'], 'stage': 'proof', 'proof_id': proof['proof_id'],
                           'type': node['type'],
                           'source': _source(proof['source']), 'uses': proof['uses'],
                           'lean_candidates': sorted(c['name'] for c in proof['lean_candidates'])})
    return result


def proof_statuses(document, level, supplied=None):
    proof_ids = {row['proof_id'] for row in inventory(document) if row['stage'] == 'proof'}
    supplied = {} if supplied is None else supplied
    if not isinstance(supplied, dict) or supplied.keys() - proof_ids:
        raise ValueError('Lean status must identify a proof in the current manuscript')
    if any(not isinstance(value, str) or value not in PROOF_STATUS_TEXT for value in supplied.values()):
        raise ValueError('Unknown proof Lean status')
    default = {'ordinary': 'unverified', 'statements': 'statement_only', 'proof_route': 'verified'}[level]
    return {key: supplied.get(key, default) for key in sorted(proof_ids)}


def dependency_inventory(root, snapshot):
    """Bind local stages and exact external result citations, not external proofs.

    Ordinary drafts remain buildable. A stronger claim is refused when this
    inventory cannot trace a dependency to the exact frozen version.
    """
    from pharos.blueprint import parse_document
    documents = {snapshot['document_id']: snapshot['blueprint']}
    selected = {n['node_id']: n for n in snapshot['blueprint']['nodes']}
    external = {x['target']['node_id']: x for x in snapshot.get('external_targets', [])}
    unresolved, todo = [], list(selected)
    frozen = {row['path']: row['raw_sha256'] for row in snapshot['files']}

    def target_document(target):
        ident = target['document_id']
        if ident in documents:
            doc = documents[ident]
            if doc['document_revision'] != target['document_revision']:
                raise ValueError('Conflicting cross-document versions in paper formalization')
            return doc
        if target.get('status') == 'historical_snapshot':
            raise ValueError('Historical external semantics need an exact proof-route review; old exact is component evidence only')
        doc = parse_document(root, target['document'])
        if (doc['document_revision'] != target['document_revision'] or doc.get('problems') or
                any(frozen.get(f['path']) != f['sha256'] for f in doc['files'])):
            raise ValueError('Cross-document dependency closure is not fully frozen in this build')
        documents[ident] = doc
        return doc

    for item in external.values():
        try:
            doc = target_document(item['target'])
            node = next(n for n in doc['nodes'] if n['node_id'] == item['target']['node_id'])
            selected[node['node_id']] = node
            todo.append(node['node_id'])
        except (OSError, ValueError, KeyError, StopIteration, RuntimeError) as exc:
            unresolved.append({'node_id': item['target']['node_id'], 'reason': str(exc)})
    rows = {}
    while todo:
        ident = todo.pop()
        if ident in rows:
            continue
        node = selected[ident]
        doc = documents[ident.split('/')[1]]
        local = {label: n for n in doc['nodes'] for label in [n['label'], *n.get('aliases', [])]}
        items = inventory({'nodes': [node]})
        if doc['document_id'] != snapshot['document_id']:
            items = [item for item in items if item['stage'] == 'statement']
            for row in items:
                row['reference_only'] = True
                row['dependencies'] = []
            rows[ident] = items
            continue
        rows[ident] = items
        for row in items:
            targets = []
            for label in row['uses']:
                if label in local:
                    other = local[label]
                else:
                    edges = [e for e in doc['build_projection'].get('external_dependencies', [])
                             if e['label'] == label and e['source_node_id'] == ident and
                             e['stage'] == row['stage'] and e.get('proof_id') == row.get('proof_id')]
                    try:
                        if len(edges) != 1:
                            raise ValueError('Dependency has no unique exact external target')
                        target = edges[0]['target']
                        target_doc = target_document(target)
                        other = next(n for n in target_doc['nodes'] if n['node_id'] == target['node_id'])
                    except (OSError, ValueError, KeyError, StopIteration, RuntimeError) as exc:
                        unresolved.append({'node_id': ident, 'stage': row['stage'], 'label': label, 'reason': str(exc)})
                        continue
                targets.append({'label': label, 'node_id': other['node_id']})
                if other['node_id'] not in selected:
                    selected[other['node_id']] = other
                    todo.append(other['node_id'])
            row['dependencies'] = targets
    return {'items': [row for ident in sorted(rows) for row in rows[ident]], 'unresolved': unresolved}


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Paper formalization needs a nonempty ' + name)


def _range(root, value, sources, parent=None):
    if not isinstance(value, dict) or set(value) != {'path', 'start', 'end', 'content_sha256'}:
        raise ValueError('Paper formalization needs an exact source byte range')
    path, start, end = value['path'], value['start'], value['end']
    if path not in sources or type(start) is not int or type(end) is not int:
        raise ValueError('Paper formalization source is not a built text input')
    raw = (Path(root) / path).read_bytes()
    if not 0 <= start < end <= len(raw) or hashlib.sha256(raw[start:end]).hexdigest() != value['content_sha256']:
        raise ValueError('Paper formalization source range changed')
    if parent and (path != parent['path'] or start < parent['start'] or end > parent['end']):
        raise ValueError('Paper route step is outside its actual proof')


def _semantic(audit, required=()):
    comparison = audit.get('comparison')
    if not isinstance(comparison, dict) or not comparison or set(comparison) - set(COMPARISONS):
        raise ValueError('Paper audit must compare the relevant mathematical objects and conditions')
    if not set(required) <= set(comparison):
        raise ValueError('Paper audit is missing required mathematical comparisons: ' + ', '.join(required))
    for key in comparison:
        _text(comparison[key], key + ' comparison')
    _text(audit.get('contribution'), 'evidence contribution')
    differences = audit.get('differences')
    if not isinstance(differences, list):
        raise ValueError('Paper audit must explicitly list mathematical differences')
    for item in differences:
        if not isinstance(item, dict) or item.get('status') != 'resolved':
            raise ValueError('Paper audit has an unresolved mathematical difference')
        for key in ('description', 'resolution'):
            _text(item.get(key), 'difference ' + key)


class Evidence:
    """Cache each actual receipt/export once within one acceptance attempt."""
    def __init__(self, root, materials, project_locks=None):
        self.root = Path(root)
        self.materials = {str(Path(m['path']).as_posix()): m for m in materials if m.get('path')}
        self.graphs, self.groups, self.resolved = {}, {}, {}
        self.bound_files = {}
        self.project_locks = project_locks
        self.projects = set()

    def _bound(self, path, sha):
        path = str(Path(path).as_posix())
        item = self.materials.get(path, {})
        if item.get('binding_kind') != 'raw_sha256' or item.get('raw_sha256') != sha:
            raise ValueError('Paper reviewer must freeze exact raw evidence material: ' + path)
        self.bound_files[path] = sha

    @staticmethod
    def closure(graph, root):
        cache = graph.setdefault('_paper_closures', {})
        if root not in cache:
            if '_paper_dependencies' not in graph:
                dependencies = {}
                for edge in graph['edges']:
                    if edge.get('kind') in {'type_reference', 'definition_reference', 'proof_reference'}:
                        dependencies.setdefault(edge['target'], []).append(edge['source'])
                graph['_paper_dependencies'] = dependencies
            seen, todo = set(), [root]
            while todo:
                current = todo.pop()
                if current not in seen:
                    seen.add(current)
                    todo.extend(graph['_paper_dependencies'].get(current, []))
            cache[root] = seen
        return cache[root]

    def member(self, choice, *, allow_definition=False, allow_index_fallback=False):
        from pharos.integrations import formal_records, lean_environment, lean_evidence
        keys = {'graph_id', 'name'}
        if not isinstance(choice, dict) or set(choice) not in (keys, keys | set(RECEIPT_BINDING)):
            raise ValueError('Select paper evidence by graph_id/name, with its exact receipt and source binding for a paper-only check, or by group_id/record_revision')
        hint = {field: choice[field] for field in RECEIPT_BINDING} if 'receipt_file' in choice else None
        key = (choice['graph_id'], choice['name'], allow_definition)
        gid = choice['graph_id']
        if gid not in self.graphs:
            if hint is not None and not allow_index_fallback:
                locator, original, receipt, graph = formal_records.read_exact_snapshot(self.root, gid, hint)
            else:
                from pharos.integrations.formal import read_snapshot
                locator, original, receipt, graph = read_snapshot(self.root, gid, locator_hint=hint)
            if self.project_locks is not None and receipt.get('project'):
                project = Path(receipt['project']).resolve()
                if project not in self.projects:
                    if not self.project_locks.enter_context(lean_environment.project_lock(project)):
                        raise ValueError('Lean sources are busy; retry strong paper acceptance')
                    self.projects.add(project)
            status = formal_records.snapshot_status(self.root, locator, receipt, original)
            if status['freshness'] != 'valid':
                raise ValueError('Paper evidence is not current: ' + str(status.get('reason', gid)))
            self._bound(locator['receipt_file'], locator['receipt_sha256'])
            self._bound(locator['source'], locator['source_sha256'])
            self.graphs[gid] = (locator, receipt, graph, status, lean_evidence.declaration_identity_context(receipt))
        locator, receipt, graph, status, identities = self.graphs[gid]
        if hint is not None and any(not isinstance(value, str) or
                value.replace('\\', '/') != locator[field].replace('\\', '/') for field, value in hint.items()):
            raise ValueError('Paper evidence differs from its selected receipt or source')
        if key in self.resolved:
            return self.resolved[key]
        matches = [n for n in graph['nodes'] if n.get('name') == choice['name']]
        if len(matches) != 1 or not formal_records.resolved_declaration(matches[0], graph, receipt):
            raise ValueError('Paper declaration is unresolved or only an external dependency boundary')
        node = matches[0]
        proof = formal_records.node_proof(node, status['status'])
        if allow_definition and (node.get('is_proposition') is False or node.get('is_statement_definition')):
            proof = 'definition_checked'
        else:
            if proof != 'verified':
                raise ValueError('Paper declaration has no verified proof: ' + choice['name'])
            if choice['name'] not in self.closure(graph, graph['root']):
                raise ValueError('Paper declaration lies outside the actual verified root dependency closure')
        module, revision = lean_evidence.declaration_identity(locator, receipt, node, identities)
        for owned in (receipt.get('owned_build') or {}).get('modules', []):
            if owned.get('module') == node.get('module') and owned.get('source'):
                source = Path(owned['source']).resolve().relative_to(self.root.resolve()).as_posix()
                self._bound(source, owned['source_sha256'])
        member = {'graph_id': gid, 'name': choice['name'], 'module': module, 'revision': revision,
                  'receipt_sha256': locator['receipt_sha256'], 'proof_status': proof,
                  'freshness': status['freshness']}
        self.resolved[key] = member
        return member

    def choices(self, choices, *, allow_definition=False):
        if not isinstance(choices, list) or not choices:
            raise ValueError('Paper formalization requires actual declaration evidence')
        members = []
        for choice in choices:
            if isinstance(choice, dict) and set(choice) == {'group_id', 'record_revision'}:
                from pharos.knowledge.groups import read_group_record, group_info
                key = (choice['group_id'], choice['record_revision'])
                if key not in self.groups:
                    group = read_group_record(self.root, *key)
                    info = group_info(self.root, group)
                    if info['freshness'] != 'valid':
                        raise ValueError('Paper correspondence group is not current')
                    self._bound(group['record_path'], group['record_revision'])
                    self.groups[key] = group
                for member in self.groups[key]['members']:
                    fields = ['graph_id', 'name']
                    if all(field in member for field in RECEIPT_BINDING):
                        fields.extend(RECEIPT_BINDING)
                    members.append(self.member({field: member[field] for field in fields},
                                               allow_definition=allow_definition, allow_index_fallback=True))
            else:
                members.append(self.member(choice, allow_definition=allow_definition))
        keys = [(m['module'], m['name'], m['revision']) for m in members]
        if len(keys) != len(set(keys)):
            raise ValueError('Duplicate paper declaration evidence')
        if len({m['name'] for m in members}) != len(members):
            raise ValueError('Choose one exact version for each paper declaration name')
        return sorted(members, key=lambda m: (m['module'], m['name'], m['revision']))

    def candidates(self, members, names):
        actual = {m['name'] for m in members}
        if not set(names) <= actual:
            raise ValueError('Paper evidence must cover the complete actual stage Lean candidates')
        for member in members:
            if names and member['name'] not in names:
                graph = self.graphs[member['graph_id']][2]
                if not any(candidate['graph_id'] == member['graph_id'] and candidate['name'] in names
                           and member['name'] in self.closure(graph, candidate['name']) for candidate in members):
                    raise ValueError('Additional paper evidence is outside the registered candidate dependency closure')

    def recheck(self):
        for path, sha in self.bound_files.items():
            if hashlib.sha256((self.root / path).read_bytes()).hexdigest() != sha:
                raise ValueError('Paper evidence changed during acceptance: ' + path)

    def compiled_source_locator(self, choice, members):
        if not isinstance(choice, dict) or set(choice) != {'graph_id', 'root', 'source'}:
            raise ValueError('A compiled source locator needs graph_id, actual checked root and an exact source range')
        member = next((m for m in members if m['graph_id'] == choice['graph_id'] and m['name'] == choice['root']), None)
        if member is None or member['proof_status'] != 'verified':
            raise ValueError('Local proof is not bound to a selected actually verified declaration')
        locator, receipt, graph, status, identities = self.graphs[choice['graph_id']]
        owned_sources = {}
        for owned in (receipt.get('owned_build') or {}).get('modules', []):
            if owned.get('source') and owned.get('source_sha256') and owned.get('returncode') == 0:
                path = Path(owned['source']).resolve()
                if path.is_relative_to(self.root.resolve()):
                    owned_sources[path.relative_to(self.root.resolve()).as_posix()] = owned['source_sha256']
        source = choice['source']
        declared = next(n for n in graph['nodes'] if n['name'] == choice['root'])
        actual_source = (self.root / (declared.get('source') or locator['source'])).resolve()
        if actual_source != (self.root / source.get('path', '')).resolve():
            raise ValueError('Local proof range is not in the actual selected declaration source')
        if (receipt.get('read_only_project') is True and declared.get('module') == '<current-source>'
                and choice['root'] == graph['root'] == receipt.get('theorem')
                and actual_source == (self.root / locator['source']).resolve()
                and actual_source.is_relative_to(self.root.resolve())):
            owned_sources[actual_source.relative_to(self.root.resolve()).as_posix()] = locator['source_sha256']
        _range(self.root, source, owned_sources)
        path = source['path']
        sha = owned_sources[path]
        if hashlib.sha256((self.root / path).read_bytes()).hexdigest() != sha:
            raise ValueError('Local proof source differs from the actual compiled owned source')
        self._bound(path, sha)
        return {'graph_id': choice['graph_id'], 'root': choice['root'], 'source': source,
                'source_sha256': sha, 'receipt_sha256': locator['receipt_sha256']}


def validate(root, task, record, report, review_materials, snapshot, *, project_locks=None):
    requested = requirements(task['input'].get('paper_requirements'))
    if record.get('paper_requirements') != requested or record.get('task_input_sha256') != task['input_sha256']:
        raise ValueError('Paper requirements differ from the frozen task and build')
    formalization = report.get('formalization')
    if not isinstance(formalization, dict):
        raise ValueError('Paper review must report its actual formalization claim')
    claim = formalization.get('manuscript_claim')
    if not isinstance(claim, dict) or claim.get('level') not in LEVELS:
        raise ValueError('Paper reviewer must identify the strongest manuscript claim')
    _text(claim.get('scope'), 'manuscript claim scope')
    sources = {s['path'] for s in record['sources'] if s['text_sha256'] is not None}
    if not isinstance(claim.get('sources'), list) or not claim['sources']:
        raise ValueError('Paper manuscript claim must cite actual built text ranges')
    for source in claim['sources']:
        _range(root, source, sources)
    effective = LEVELS[max(LEVELS.index(requested['level']), LEVELS.index(claim['level']))]
    actual = dependency_inventory(root, snapshot)
    if record.get('formalization_inventory') != actual:
        raise ValueError('Paper formalization inventory differs from its built nodes and proofs')
    actual_inventory = actual['items']
    all_proofs = [r for r in actual_inventory if r['stage'] == 'proof']
    labels = record.get('proof_statuses')
    if labels is not None:
        labels = proof_statuses(snapshot['blueprint'], requested['level'], labels)
        if labels != record['proof_statuses']:
            raise ValueError('Built Lean status must cover every displayed proof')
        if effective == 'proof_route' and any(value != 'verified' for value in labels.values()):
            raise ValueError('A whole-paper proof-route claim needs every proof marked verified in the build')
    labels = labels or {}
    positive_nodes = {row['node_id'] for row in all_proofs
                      if labels.get(row['proof_id'], 'unverified') != 'unverified'}
    if actual['unresolved'] and (effective != 'ordinary' or any(
            row.get('node_id') in positive_nodes for row in actual['unresolved'])):
        raise ValueError('Paper formalization dependency closure is incomplete: ' + str(actual['unresolved']))
    evidence = Evidence(root, review_materials, project_locks)
    resolved = []

    def differences(audit, members):
        for item in audit['differences']:
            names, local = item.get('declarations', []), item.get('compiled_source_locators', [])
            if (not isinstance(names, list) or not isinstance(local, list) or not names
                    or not set(names) <= {m['name'] for m in members}):
                raise ValueError('Resolved mathematical differences need selected actually checked evidence')
            for choice in local:
                evidence.compiled_source_locator(choice, members)

    def audit_rows(rows, expected, stage):
        if not isinstance(rows, list):
            raise ValueError('Paper formalization audits must be lists')
        keys = lambda row: (row.get('node_id'), row.get('proof_id'))
        if len(rows) != len(expected) or {keys(row) for row in rows if isinstance(row, dict)} != {keys(row) for row in expected}:
            raise ValueError('Paper reviewer must audit every built ' + stage + ' exactly once')
        for row in rows:
            bound = next(item for item in expected if keys(item) == keys(row))
            if any(row.get(k) != bound.get(k) for k in ('node_id', 'stage', 'proof_id', 'source', 'uses', 'dependencies')):
                raise ValueError('Paper audit does not bind actual stage, proof, source and dependencies')
            _semantic(row, COMPARISONS if stage == 'proof' else ('objects', 'quantifiers'))
            members = evidence.choices(row.get('members'), allow_definition=stage == 'statement' and bound['type'] == 'definition')
            evidence.candidates(members, bound['lean_candidates'])
            differences(row, members)
            resolved.append({**{k: v for k, v in bound.items() if k != 'lean_candidates'}, 'members': members})
            if stage == 'proof':
                if row.get('status') != 'matched' or row.get('complete') is not True:
                    raise ValueError('Paper reviewer must explicitly pass the complete actual proof route')
                steps = row.get('steps')
                if not isinstance(steps, list) or not steps:
                    raise ValueError('Paper proof route needs its substantive constructions and estimates')
                for step in steps:
                    if not isinstance(step, dict):
                        raise ValueError('Malformed paper route step')
                    _range(root, step.get('source'), sources, bound['source'])
                    _semantic(step)
                    differences(step, members)
                    names = step.get('declarations', [])
                    libraries = step.get('library_references', [])
                    local = step.get('compiled_source_locators', [])
                    if not isinstance(names, list) or not set(names) <= {m['name'] for m in members}:
                        raise ValueError('Paper route step uses an unselected or unverified declaration')
                    if not isinstance(libraries, list) or not isinstance(local, list) or not names:
                        raise ValueError('Paper route step needs actual declarations; compiled source locators and library prose are supplementary')
                    for choice in local:
                        evidence.compiled_source_locator(choice, members)
                    for library in libraries:
                        if not isinstance(library, dict):
                            raise ValueError('Malformed paper library reference')
                        for key in ('reference', 'statement', 'hypotheses', 'applicability'):
                            _text(library.get(key), 'library ' + key)

    statement_rows = formalization.get('statement_audits', [])
    route_rows = report.get('route_audits', [])
    statements = [r for r in actual_inventory if r['stage'] == 'statement']
    verified = [r for r in all_proofs if labels.get(r['proof_id']) == 'verified']
    if effective != 'ordinary':
        audit_rows(statement_rows, statements, 'statement')
    elif positive_nodes:
        audit_rows(statement_rows, [r for r in statements if r['node_id'] in positive_nodes], 'statement')
    elif statement_rows:
        raise ValueError('Ordinary paper must not silently claim stronger unvalidated formalization audits')
    if effective == 'proof_route':
        audit_rows(route_rows, all_proofs, 'proof')
    else:
        if verified or route_rows:
            if not verified:
                raise ValueError('Paper proof audits must identify proofs marked verified in the build')
            audit_rows(route_rows, verified, 'proof')
    evidence.recheck()
    scopes = {
        'ordinary': ('Independent paper review and PDF acceptance; no claim that all statements or proofs are Lean-verified'
                     if not positive_nodes else 'Independent paper review with Lean evidence for the marked statements and proofs'),
        'statements': ('All built statements correspond to current kernel evidence; displayed proof routes are not certified'
                       if not verified else 'All built statements correspond to Lean; only the marked proof routes were certified'),
        'proof_route': ('All built statements and displayed proof routes audited against current kernel evidence; '
                        'semantic correspondence judged by the independent reviewer'),
    }
    return {'requested_level': requested['level'], 'manuscript_claim': claim,
            'effective_level': effective, 'resolved_evidence': resolved, 'proof_statuses': labels,
            'evidence_files': [{'path': p, 'raw_sha256': sha} for p, sha in sorted(evidence.bound_files.items())],
            'review_sha256': digest({'formalization': formalization, 'route_audits': route_rows}),
            'scope': scopes[effective]}

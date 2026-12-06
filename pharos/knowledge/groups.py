"""Read immutable Blueprint correspondence reviews; never execute Lean.

Group identity describes mathematical endpoints. A record revision describes one
review, including its precise source scope, and is always the hash of its bytes.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pharos.core import FactGraph
from pharos.core.blueprint_identity import canonical_bytes, correspondence_group_id, node_id as blueprint_node_id
from pharos.core.factgraph import fact_content_digest
from pharos.core._util import checked_id, data_path
from pharos.integrations import formal


def _json(root, path, sha):
    checked_id(sha, 64, 'evidence SHA-256')
    data = data_path(root, path).read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError('Evidence bytes changed: ' + path)
    return json.loads(data)


def review_bindings(record):
    return {k: record[k] for k in ('group_id', 'fact_id', 'fact_content_sha256', 'members', 'source_scopes')}


def read_group_record(root, group_id, record_revision, *, _snapshots=None, include_review=True, include_members=True):
    root = Path(root).resolve()
    checked_id(group_id, 64, 'group_id')
    checked_id(record_revision, 64, 'record_revision')
    name = f'formal/blueprint/groups/{group_id}/{record_revision}.json'
    record = _json(root, name, record_revision)
    if record.get('record_format_version') != 1:
        raise ValueError('Unsupported Blueprint group record format')
    expected = correspondence_group_id(record['fact_id'], record['fact_content_sha256'], record['members'])
    if expected != group_id or record.get('group_id') != group_id:
        raise ValueError('Group identity differs from its exact endpoints')
    if len({(m['module'], m['name'], m['revision']) for m in record['members']}) != len(record['members']):
        raise ValueError('Duplicate declaration endpoint in the complete group')
    evidence, snapshots = [], {} if _snapshots is None else _snapshots
    for member in record['members'] if include_members else ():
        gid = member['graph_id']
        if gid not in snapshots:
            snapshots[gid] = formal.read_snapshot(root, gid, locator_hint=member)
        locator, original, receipt, graph = snapshots[gid]
        if locator['receipt_sha256'] != member['receipt_sha256']:
            raise ValueError('Member receipt differs from its snapshot')
        for key in ('receipt_file', 'source', 'source_sha256'):
            if key in member and str(member[key]).replace('\\', '/') != str(locator.get(key)).replace('\\', '/'):
                raise ValueError('Member evidence location differs from its snapshot: ' + key)
        node = next((n for n in graph['nodes'] if n['name'] == member['name']), None)
        if node is None:
            raise ValueError('Member is absent from its actual export')
        module, revision = formal._declaration_identity(root, locator, receipt, node)
        if (module, revision) != (member['module'], member['revision']):
            raise ValueError('Member endpoint differs from its actual export')
        evidence.append({'member': member, 'locator': locator, 'receipt': receipt, 'original': original, 'node': node})
    documents, scope_integrity = {}, {}
    for document in record.get('source_documents', []):
        if document.get('document') in documents:
            raise ValueError('Duplicate frozen document')
        documents[document['document']] = document
        frozen = {}
        for item in document['files']:
            data = data_path(root, item['snapshot_path']).read_bytes()
            if hashlib.sha256(data).hexdigest() != item['sha256']:
                raise ValueError('Frozen Blueprint source bytes changed')
            if item['path'] in frozen:
                raise ValueError('Duplicate frozen Blueprint file')
            frozen[item['path']] = data
        integrity = {'status': 'unresolved', 'reason': 'Historical parser/node snapshot is unavailable'}
        if 'parser' in document and 'manifest' in document:
            derived = {'document_revision', 'nodes', 'node_id', 'build_projection', 'files', 'problems', 'unresolved'}
            manifest = {k: v for k, v in document['manifest'].items() if k not in derived}
            payload = {'manifest': manifest, 'parser': document['parser'],
                       'files': sorted([{'path': x['path'], 'sha256': x['sha256']} for x in document['files']], key=lambda x:x['path'])}
            if (manifest.get('document_id') != document['document_id'] or
                    hashlib.sha256(canonical_bytes(payload)).hexdigest() != document['document_revision']):
                raise ValueError('Frozen Blueprint document revision differs from its manifest/parser/files')
            for node in document.get('nodes', []):
                if node['node_id'] != blueprint_node_id(document['document_id'], document['document_revision'], node['label']):
                    raise ValueError('Historical node identity differs from its exact document version')
                for located in [node['source'], *(p['source'] for p in node.get('proofs', []))]:
                    source = frozen[located['path']]
                    start, end = located['start'], located['end']
                    if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(source) or
                            hashlib.sha256(source[start:end]).hexdigest() != located['content_sha256']):
                        raise ValueError('Historical node/proof source range differs from its frozen bytes')
                if any(p['target_node_id'] != node['node_id'] for p in node.get('proofs', [])):
                    raise ValueError('Historical proof belongs to a different node')
            if 'nodes' in document:
                integrity = {'status': 'verified'}
        scope_integrity[document['document']] = integrity
    for scope in record['source_scopes']:
        if not scope.get('document') or not scope.get('node_id') or scope.get('stage') not in ('statement', 'proof'):
            raise ValueError('Incomplete Blueprint review scope')
        if scope['stage'] == 'proof' and not scope.get('proof_id'):
            raise ValueError('Proof review scope requires proof_id')
        document = documents.get(scope['document'])
        if not document or not scope['node_id'].startswith('bp/' + document['document_id'] + '/' + document['document_revision'] + '/'):
            raise ValueError('Source scope differs from its frozen document version')
        if scope['stage'] == 'statement' and scope.get('proof_id'):
            raise ValueError('Statement scope cannot select a proof')
    corr = record.get('correspondence', {})
    review = None
    if 'original_review_bindings' in record:
        if len(record['members']) != 1 or record['source_scopes'] or record.get('evidence_scope') != 'original_material':
            raise ValueError('An original review cannot authorize a new node or a different declaration group')
        member = record['members'][0]
        expected = {'fact_content_sha256': record['fact_content_sha256'], 'source_sha256': member['source_sha256'],
                    'receipt_sha256': member['receipt_sha256'], 'theorem': member['name']}
        if record['original_review_bindings'] != expected:
            raise ValueError('Original review applies to different mathematical material')
        origin = record['provenance']
        original = _json(root, origin['original_association'], origin['original_association_sha256'])
        if original.get('archive'):
            archive = original['archive']
            original = _json(root, archive['association_file'], archive['association_sha256'])
        if original.get('fact_id') != record['fact_id'] or any(original.get(k) != v for k, v in expected.items()):
            raise ValueError('Original association differs from the preserved review bindings')
    if include_review and corr.get('review_file'):
        review = _json(root, corr['review_file'], corr['review_sha256'])
        # Conversion preserves the original review verbatim and its original
        # bindings. It does not confer that verdict on the new TeX node.
        bindings = record.get('original_review_bindings') or review_bindings(record)
        if review.get('bindings') != bindings or review.get('coverage') != corr.get('coverage'):
            raise ValueError('Review differs from the frozen group and scope')
    return {**record, 'record_revision': record_revision, 'record_path': name,
            '_member_evidence': evidence, '_review': review, '_source_scope_integrity': scope_integrity}


def list_group_records(root, fact_id=None, *, unavailable=None, include_review=True, include_members=True,
                       record_revision=None):
    root = Path(root).resolve()
    records, snapshots = [], {}
    for path in sorted((root / 'formal/blueprint/groups').glob('*/*.json')):
        if record_revision is not None and path.stem != record_revision:
            continue
        try:
            # A small immutable header can filter before opening large receipts.
            header = json.loads(path.read_bytes())
            if fact_id is not None and header.get('fact_id') != fact_id:
                continue
            records.append(read_group_record(root, path.parent.name, path.stem, _snapshots=snapshots,
                                             include_review=include_review, include_members=include_members))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if unavailable is not None:
                unavailable.append({'path': path.relative_to(root).as_posix(), 'reason': str(exc)})
    return records


def group_info(root, record, *, source_node=None):
    """Summarize stored evidence. A caller may supply a node it has already read."""
    base = {'level': 'model_review', 'lean_status': 'not_checked', 'formalization_status': 'not_checked',
            'formal_proof_status': 'not_checked', 'proof_status': 'not_checked',
            'correspondence_status': 'not_reviewed', 'coverage': 'unreviewed', 'freshness': 'not_checked',
            'group_id': record['group_id'], 'record_revision': record['record_revision'], 'source_scopes': record['source_scopes']}
    try:
        raw = FactGraph(root).get_raw(record['fact_id'])
        if raw is None or fact_content_digest(raw) != record['fact_content_sha256']:
            raise ValueError('Fact content differs from the reviewed version')
        statuses, proofs = [], []
        for item in record['_member_evidence']:
            status = formal._formal_status(Path(root), item['locator'], item['receipt'], item['original'])
            statuses.append(status)
            if item['node'].get('is_proposition', True) or item['node'].get('is_statement_definition'):
                proofs.append(formal._node_proof(item['node'], status['status']))
        freshness = 'valid' if all(s['freshness'] == 'valid' for s in statuses) else (
            'untracked_legacy' if any(s['freshness'] == 'untracked_legacy' for s in statuses) else 'stale')
        proof = 'not_applicable' if not proofs else 'verified' if all(p == 'verified' for p in proofs) else (
            'unproved' if 'unproved' in proofs else 'not_applicable' if all(p == 'not_applicable' for p in proofs) else
            'not_checked' if freshness == 'valid' and all(p in ('not_checked', 'not_applicable', 'verified') for p in proofs) else 'stale')
        review = record.get('_review')
        corr = record.get('correspondence', {})
        accepted = bool(review and formal._accepted(review.get('response')))
        coverage = corr.get('coverage', 'unreviewed')
        scope_versions = []
        for scope in record['source_scopes']:
            state = {'scope': scope, 'status': 'not_checked',
                     'frozen_scope': record.get('_source_scope_integrity', {}).get(scope['document'], {'status': 'unresolved'})}
            if source_node is not None and scope['document'] == source_node['document']:
                state['status'] = 'historical'
                if scope['node_id'] == source_node['node_id'] and source_node.get('status') != 'historical_snapshot':
                    source = source_node
                    if scope['stage'] == 'proof':
                        source = next((p for p in source_node.get('proofs', []) if
                                       p['proof_id'] == scope['proof_id'] and p['target_node_id'] == source_node['node_id']), {})
                    names = {candidate['name'] for candidate in source.get('lean_candidates', [])}
                    state['status'] = 'current' if names == {m['name'] for m in record['members']} else 'not_confirmed'
            state['current_confirmation'] = bool(scope['stage'] == 'statement' and accepted and coverage == 'exact'
                                                 and freshness == 'valid' and state['status'] == 'current')
            scope_versions.append(state)
        base.update(freshness=freshness, formalization_status='checked' if freshness == 'valid' else 'stale',
                    formal_proof_status=proof, proof_status='unconfirmed' if proof == 'verified' else 'not_checked' if proof == 'not_applicable' else proof,
                    correspondence_status=('matched' if accepted else 'mismatch') if review else 'not_reviewed', coverage=coverage)
        if accepted and coverage == 'exact' and freshness == 'valid':
            base.update(level='lean', lean_status='matched', proof_status='not_checked' if proof == 'not_applicable' else proof)
        elif accepted and proof == 'verified':
            base['proof_status'] = 'conditional' if coverage == 'conditional' else 'partial'
        return {**base, 'group_id': record['group_id'], 'record_revision': record['record_revision'],
                'targets': [{k: m[k] for k in ('module', 'name', 'revision', 'graph_id', 'receipt_sha256')} for m in record['members']],
                'source_scopes': record['source_scopes'], 'source_scope_versions': scope_versions,
                'member_proofs': [{'module':item['member']['module'], 'name':item['member']['name'],
                    'revision':item['member']['revision'],
                    'proof_status':formal._node_proof(item['node'], status['status']),
                    'root_name':item['receipt'].get('theorem'), 'root_proof_status':item['receipt'].get('proof_status')}
                    for item, status in zip(record['_member_evidence'], statuses)],
                'evidence_scope': record.get('evidence_scope', 'blueprint')}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {**base, 'freshness': 'stale', 'formalization_status': 'stale', 'formal_proof_status': 'stale',
                'proof_status': 'stale', 'reason': str(exc)}


def fact_groups(root, fact_id):
    return _merge_infos([group_info(root, r) for r in list_group_records(root, fact_id)])


def _choose_review(rows):
    successful = [r for r in rows if r['freshness'] == 'valid' and r['coverage'] == 'exact' and r['correspondence_status'] == 'matched']
    chosen = successful[0] if successful else rows[0]
    if successful and any(r['group_id'] == chosen['group_id'] and
            r.get('source_scopes') == chosen.get('source_scopes') and
            r['correspondence_status'] == 'mismatch' for r in rows):
        return {**chosen, 'level': 'model_review', 'proof_status': 'unconfirmed',
                'correspondence_status': 'pending', 'reason': 'Conflicting review versions require explicit adoption'}
    return chosen


def _merge_infos(rows):
    by_group = {}
    for row in rows:
        by_group.setdefault(row['group_id'], []).append(row)
    result = []
    for gid, reviews in by_group.items():
        chosen = _choose_review(reviews)
        # The selected verdict authorizes only its own frozen scopes. Other
        # registrations remain separate review records, including unreviewed ones.
        result.append({**chosen, 'source_scopes': chosen.get('source_scopes', []),
                       'source_scope_reviews': [{k: r.get(k) for k in ('record_revision', 'source_scopes',
                           'correspondence_status', 'coverage', 'freshness', 'source_scope_versions')} for r in reviews],
                       'review_records': reviews})
    return result


def fact_verification(root, fact_id, *, include_review=True):
    unavailable = []
    records = list_group_records(root, fact_id, unavailable=unavailable, include_review=include_review)
    rows = [group_info(root, r) for r in records]
    if not rows:
        if unavailable:
            return {'level': 'model_review', 'lean_status': 'stale', 'formalization_status': 'stale',
                    'formal_proof_status': 'stale', 'proof_status': 'stale', 'correspondence_status': 'not_reviewed',
                    'coverage': 'unreviewed', 'freshness': 'stale', 'groups': [], 'unavailable': unavailable}
        return {'level': 'model_review', 'lean_status': 'not_checked', 'formalization_status': 'not_checked',
                'formal_proof_status': 'not_checked', 'proof_status': 'not_checked', 'correspondence_status': 'not_reviewed',
                'coverage': 'unreviewed', 'freshness': 'not_checked', 'groups': []}
    # Evidence time never chooses a verdict. Ambiguous review versions remain
    # visible, and no later review mutates an earlier relation ID.
    merged = _merge_infos(rows)
    chosen = _choose_review(merged)
    return {**chosen, 'groups': merged}

"""Separate formal statements, semantic correspondence and kernel proofs."""
from __future__ import annotations

from pharos.request import CURRENT, ReviewPending

import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Callable
from contextlib import contextmanager, ExitStack

from pharos.core import FactGraph
from pharos.core._util import atomic_text
from pharos.core.factgraph import fact_content_digest, section_of, parse_frontmatter
from pharos.integrations import lean_environment, lean_evidence
from pharos.integrations.formal_records import (association_record, check_receipt_binding, check_review_binding, data_path as _inside,
    graph_id as _graph_id, load_receipt_snapshot as _load_snapshot, node_proof as _node_proof,
    read_bound_json as _json_file, read_exact_snapshot, resolved_declaration as _resolved_declaration,
    review_bindings as _bindings, snapshot_status as _formal_status)


@contextmanager
def _publication_evidence_scope():
    """Reuse dependency reads only within this synchronous publication phase."""
    context = CURRENT.get()
    if not isinstance(context, dict):
        yield
        return
    key = 'readonly_evidence_cache'
    present, previous = key in context, context.get(key)
    context[key] = {}
    try:
        yield
    finally:
        current = context.pop(key, None)
        if isinstance(current, dict):
            current.clear()
        if present:
            # A nested review may have executed arbitrary reviewer work. Never
            # restore pre-review positive validations to its publishing caller.
            if isinstance(previous, dict):
                previous.clear()
            context[key] = previous


def _reset_evidence_reads(*, enabled=True):
    context = CURRENT.get()
    if isinstance(context, dict):
        previous = context.pop('readonly_evidence_cache', None)
        if isinstance(previous, dict):
            previous.clear()
        if enabled:
            context['readonly_evidence_cache'] = {}


def _digest(path: Path) -> str:
    from pharos.core._util import stream_fingerprint

    with path.open('rb') as stream:
        return stream_fingerprint(stream)[0]


def _accepted(response: Any) -> bool:
    if not isinstance(response, dict) or response.get('verdict') != 'correct':
        return False
    report = response.get('verification_report')
    return (isinstance(report, dict) and isinstance(report.get('summary'), str)
            and bool(report['summary'].strip()) and report.get('critical_errors') == []
            and report.get('gaps') == [])


def _association(root: Path, outer: dict[str, Any]):
    """Resolve a live association or a byte-preserved relocation wrapper."""
    record, files = association_record(root, outer)
    source = _inside(root, files['source'])
    receipt_path, receipt = _json_file(root, files['receipt_file'], record['receipt_sha256'])
    lean_evidence.require_publication(receipt, receipt_path=receipt_path, receipt_sha256=record['receipt_sha256'])
    check_receipt_binding(root, record, files, receipt)
    if _digest(source) != record['source_sha256']:
        raise ValueError('Lean source changed; recheck required')
    return record, source, receipt_path, receipt, files['review_file']


def verification_info(root: Path, fact_id: str, *, include_review: bool = True,
                      record: dict | None = None, raw: str | None = None) -> dict[str, Any]:
    """Validate one association. A caller may pin an archived record or omit review I/O."""
    root = Path(root).resolve()
    graph = FactGraph(root)
    if raw is None:
        raw = graph.get_raw(fact_id)
    base: dict[str, Any] = {'level': 'model_review', 'lean_status': 'not_checked',
        'formalization_status': 'not_checked', 'formal_proof_status': 'not_checked',
        'proof_status': 'not_checked', 'correspondence_status': 'not_reviewed',
        'coverage': 'unreviewed', 'freshness': 'not_checked'}
    if raw is None:
        return {**base, 'level': 'missing'}
    try:
        outer = graph.verification_record(fact_id, strict=True) if record is None else record
        if outer is None:
            return base
        base['formalization'] = outer
        record, source, receipt_file, receipt, review_name = _association(root, outer)
        if (record.get('fact_id') != fact_id
                or record.get('fact_content_sha256') != fact_content_digest(raw)):
            raise ValueError('Fact content no longer matches its formal evidence')
        base['formalization'] = {**record, 'source': str(source.relative_to(root)),
            'receipt_file': str(receipt_file.relative_to(root)),
            **({'archive': outer['archive']} if outer.get('archive') else {})}
        if review_name:
            base['formalization']['correspondence'] = {**record.get('correspondence', {}), 'review_file': review_name}
        if outer.get('archive'):
            base['historical_evidence'] = {'status': record.get('status'),
                'proof_status': receipt.get('proof_status'),
                'correspondence': record.get('correspondence', {}),
                'lean_version': record.get('lean_version'), 'environment': record.get('environment', {})}
        if record.get('schema_version') != 2 or receipt.get('schema_version') != 2:
            return {**base, 'lean_status': 'legacy_evidence', 'formal_proof_status': 'historically_recorded',
                    'correspondence_status': 'legacy_caller_reviewed', 'freshness': 'untracked_legacy',
                    'reason': 'Historical evidence retained; structured statement and import fingerprints require rechecking'}
        declaration = receipt.get('root_declaration', {})
        proved = declaration.get('has_proof') is True
        if receipt.get('status') != ('verified' if proved else 'formalized'):
            raise ValueError('No successful named formal statement check')
        if not proved and declaration.get('is_statement_definition') is not True:
            raise ValueError('Root is neither a proved proposition nor a proposition definition')
        lean_evidence.validate(receipt, receipt_path=receipt_file, receipt_sha256=record['receipt_sha256'])
        base.update(formalization_status='checked', lean_status='correspondence_pending', freshness='valid',
                    formal_proof_status='verified' if proved else 'unproved',
                    proof_status='unconfirmed' if proved else 'unproved', correspondence_status='pending')
        correspondence = record.get('correspondence', {})
        if not include_review or correspondence.get('method') != 'model_correspondence_review':
            return base
        if not review_name:
            raise ValueError('Missing correspondence review location')
        _, review = _json_file(root, review_name, correspondence['review_sha256'])
        check_review_binding(review, record)
        coverage = review.get('coverage', 'unreviewed')
        accepted = _accepted(review.get('response'))
        base.update(coverage=coverage, correspondence_status='matched' if accepted else 'mismatch',
                    lean_status='matched' if accepted and coverage == 'exact' else 'not_matched')
        if accepted and coverage == 'exact':
            base.update(level='lean', proof_status='verified' if proved else 'unproved')
        elif accepted and proved:
            base['proof_status'] = 'conditional' if coverage == 'conditional' else 'partial'
        return base
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        base.update(level='model_review', lean_status='stale', formalization_status='stale',
                    formal_proof_status='stale', proof_status='stale', freshness='stale', reason=str(exc))
    return base


def review_link(root: Path, *, fact_id: str, author: str,
                reviewer: Callable[[str, str], dict[str, Any]], coverage: str = 'exact') -> dict[str, Any]:
    """Retired single-declaration writer; historical reading remains available."""
    return {'status': 'unavailable', 'fact_id': fact_id, 'error': 'Use Blueprint group correspondence review'}


def check_and_link(root: Path, *, source: str, theorem: str, author: str,
                   fact_id: str | None = None, correspondence: str = '', timeout: float = 60,
                   mode: str = 'proof', reviewer: Callable | None = None) -> dict[str, Any]:
    """Retired independent writer; use the Blueprint node dispatcher."""
    return {'status': 'unavailable', 'linked': False, 'fact_id': fact_id, 'error': 'Use Blueprint node checking'}


def _source_materials(root: Path, receipt: dict[str, Any]) -> list[dict[str, str]]:
    """Freeze the actual owned imported sources, never a fresh unrelated read."""
    files = {}
    for imported in receipt.get('dependency_manifest', {}).get('imports', []):
        for item in imported.get('files', []):
            path = Path(item['path']).resolve()
            if path.suffix == '.lean' and path.is_relative_to(root):
                files[path] = item['sha256']
    for item in receipt.get('owned_build', {}).get('modules', []) if isinstance(receipt.get('owned_build'), dict) else []:
        if item.get('source') and item.get('source_sha256'):
            path = Path(item['source']).resolve()
            if path.is_relative_to(root):
                files[path] = item['source_sha256']
    result = []
    for path, expected in sorted(files.items(), key=lambda pair: str(pair[0])):
        if _digest(path) != expected:
            raise ValueError('Public source changed before correspondence review: ' + str(path))
        result.append({'path': str(path.relative_to(root)), 'sha256': expected,
                       'text': path.read_text(encoding='utf-8')})
    return result


def _graph_summary(graph):
    local = [node for node in graph['nodes'] if not node.get('external')]
    return {'root': graph['root'], 'local_declarations': len(local),
            'local_propositions': sum(bool(node.get('is_proposition')) for node in local),
            'local_proofs': sum(bool(node.get('has_proof')) for node in local),
            'root_has_proof': next(node.get('has_proof') for node in graph['nodes'] if node['name'] == graph['root']),
            'external_references': len(graph['nodes']) - len(local),
            'edges': len(graph['edges']), 'scope': graph['scope']}


def snapshot_records(root: Path, *, wanted=None):
    """Read small locators, recovering new ones from authoritative receipts."""
    seen = set()
    directory = root / 'fact_graph' / 'lean_dependencies'
    paths = [directory / (wanted + '.json')] if wanted else sorted(directory.glob('*.json'))
    indexed_receipts = {}
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
            if not re.fullmatch(r'[0-9a-f]{24}', record.get('graph_id', '')) or path.stem != record['graph_id']:
                continue
            sha = record.get('receipt_sha256')
            if not record.get('receipt_file') or not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{64}', sha) or _graph_id(sha) != record['graph_id']:
                continue
            receipt_path, receipt = _json_file(root, record['receipt_file'], sha)
            lean_evidence.require_publication(receipt, receipt_path=receipt_path, receipt_sha256=sha)
            indexed_receipts[receipt_path.resolve()] = sha
            seen.add(record['graph_id'])
            yield record
        except (OSError, ValueError, TypeError):
            continue
    for path in sorted((root / 'formal' / 'receipts').glob('*.json')):
        try:
            sha = _digest(path)
            if sha == indexed_receipts.get(path.resolve()):
                continue
            graph_id = _graph_id(sha)
            if graph_id in seen or (wanted and wanted != graph_id):
                continue
            receipt = json.loads(path.read_text(encoding='utf-8'))
            lean_evidence.require_publication(receipt, receipt_path=path, receipt_sha256=sha)
            if (not receipt.get('dependencies') or receipt['dependencies'].get('complete') is not True
                    or receipt.get('status') not in {'checked', 'verified', 'formalized'}
                    or (receipt.get('status') == 'checked' and
                        (receipt.get('mode') != 'declaration' or receipt.get('proof_status') != 'not_checked'))):
                continue
            seen.add(graph_id)
            yield {'schema_version': 3, 'origin': ('lean_declaration_export' if receipt.get('mode') == 'declaration' else 'lean_proof_term_export'), 'graph_id': graph_id,
                   **(receipt.get('pharos_binding') or {}), 'source': str(_inside(root, receipt['source']).relative_to(root)),
                   'source_sha256': receipt['source_sha256'], 'receipt_file': str(path.relative_to(root)),
                   'receipt_sha256': sha, 'theorem': receipt['theorem'], 'checked_at': receipt['checked_at']}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    # Original graph files remain authoritative historical evidence. Rebuilding
    # these locators reads their archived format, never an old active index.
    for path in sorted((root / 'formal' / 'history').glob('**/fact_graph/lean_dependencies/*.json')):
        if path.stem in seen or (wanted and path.stem != wanted):
            continue
        try:
            original = json.loads(path.read_text(encoding='utf-8'))
            graph_id = original['graph_id']
            if graph_id != path.stem or graph_id in seen or not re.fullmatch(r'[0-9a-f]{24}', graph_id):
                continue
            archive_root = path.parents[2]
            source = _inside(root, str(archive_root / original['source']))
            receipt_path, receipt = _json_file(root, str(archive_root / original['receipt_file']), original['receipt_sha256'])
            lean_evidence.require_publication(receipt, receipt_path=receipt_path, receipt_sha256=original['receipt_sha256'])
            origin = Path(receipt['result'])
            for _ in Path(original['receipt_file']).parts:
                origin = origin.parent
            record = {key: value for key, value in original.items() if key != 'graph'}
            record.update(schema_version=3, source=str(source.relative_to(root)),
                receipt_file=str(receipt_path.relative_to(root)),
                archive={'record_file': str(path.relative_to(root)), 'record_sha256': _digest(path),
                         'origin_root': str(origin)})
            seen.add(graph_id)
            yield record
        except (OSError, ValueError, KeyError, TypeError):
            continue


def read_snapshot(root: Path, graph_id: str, *, locator_hint=None, allow_index_fallback=True, view=False):
    """Read exact evidence; an untrusted hint may locate but never authenticate it."""
    root = Path(root).resolve()
    if not re.fullmatch(r'[0-9a-f]{24}', graph_id):
        raise ValueError('Invalid graph_id')
    if not allow_index_fallback:
        return read_exact_snapshot(root, graph_id, locator_hint, view=view)
    if isinstance(locator_hint, dict):
        try:
            return read_exact_snapshot(root, graph_id, locator_hint, view=view)
        except ValueError:
            # A historical relocation may have a small explicit wrapper. A
            # bad hint must never trigger a full scan of unrelated receipts.
            index = root / 'fact_graph' / 'lean_dependencies' / (graph_id + '.json')
            if not index.is_file():
                raise
            locator = json.loads(index.read_text(encoding='utf-8'))
            if locator.get('graph_id') != graph_id:
                raise ValueError('Historical locator identity differs from requested graph')
            original, receipt, graph = _load_snapshot(root, locator, view=view)
            return locator, original, receipt, graph
    # Prefer the exact small index; _load_snapshot hashes and qualifies the one
    # selected original once, without walking unrelated receipt files.
    index = root / 'fact_graph' / 'lean_dependencies' / (graph_id + '.json')
    if index.is_file():
        try:
            locator = json.loads(index.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            locator = None
        if isinstance(locator, dict) and locator.get('graph_id') == graph_id:
            original, receipt, graph = _load_snapshot(root, locator, view=view)
            return locator, original, receipt, graph
    locator = next(snapshot_records(root, wanted=graph_id), None)
    if locator is None:
        raise ValueError('Unknown graph_id: ' + graph_id)
    original, receipt, graph = _load_snapshot(root, locator, view=view)
    return locator, original, receipt, graph


def _identity_context(locator, receipt):
    return lean_evidence.declaration_identity_context(receipt)


def _declaration_identity(root, locator, receipt, node, context=None):
    return lean_evidence.declaration_identity(locator, receipt, node, context)


def declaration_entries(root: Path, *, include_internal=False, include_stale=False,
                        module=None, name=None, revision=None, defer_validation=False):
    """Group recorded declarations by version. Search can defer checking freshness until a hit."""
    root = Path(root).resolve()
    groups = {}
    for locator in snapshot_records(root):
        try:
            if module and module.startswith('source:') and module != 'source:' + locator['source']:
                continue
            original, receipt, graph = _load_snapshot(root, locator)
            nodes = [node for node in graph['nodes'] if _resolved_declaration(node, graph, receipt)
                     and (name is None or node['name'] == name)
                     and (module is None or node.get('module') == module
                          or node.get('module') == '<current-source>' and module == 'source:' + locator['source'])]
            if not nodes:
                continue
            status = None
            identities = _identity_context(locator, receipt)
            for node in nodes:
                if not include_internal and any(part.startswith('_') for part in node['name'].split('.')):
                    continue
                actual_module, actual_revision = _declaration_identity(root, locator, receipt, node, identities)
                if revision is not None and actual_revision != revision:
                    continue
                key = (actual_module, node['name'], actual_revision)
                check = {'graph_id': locator['graph_id'], 'checked_at': locator['checked_at'],
                         'receipt_file': locator['receipt_file'], 'receipt_sha256': locator['receipt_sha256']}
                view = {**node, 'kind': 'lean', 'declaration_kind': node.get('kind'),
                        'module': actual_module, 'revision': actual_revision, 'graph_id': locator['graph_id'],
                        'source': locator['source'], 'checked_at': locator['checked_at']}
                if defer_validation:
                    group = groups.setdefault(key, {**view, 'checks': []})
                    group['checks'].append({**check, '_locator': locator, '_node': node})
                    continue
                if status is None:
                    status = _formal_status(root, locator, receipt, original)
                check['verification'] = status
                view['verification'] = {**status, 'proof_status': _node_proof(node, status['status'])}
                if key not in groups:
                    groups[key] = {**view, 'checks': []}
                entry = groups[key]
                entry['checks'].append(check)
                chosen = (entry['verification']['freshness'] == 'valid', entry['checked_at'])
                incoming = (status['freshness'] == 'valid', locator['checked_at'])
                if incoming > chosen:
                    entry.update(view)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return [entry for entry in groups.values()
            if defer_validation or include_stale or entry['verification']['freshness'] == 'valid']


def current_declaration(root, candidate, statuses, *, include_checks=True, include_stale=False):
    """Validate a ranked candidate and retain only data from its chosen exact check."""
    checks = []
    chosen = None
    records = candidate['checks']
    if not include_checks:
        records = sorted(records, key=lambda check: check['checked_at'], reverse=True)
    for record in records:
        locator, node = record['_locator'], record['_node']
        graph_id = locator['graph_id']
        if graph_id not in statuses:
            try:
                original, receipt, _ = _load_snapshot(root, locator)
                statuses[graph_id] = _formal_status(root, locator, receipt, original)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                statuses[graph_id] = {'status': 'unavailable', 'reason': str(exc)}
        status = statuses[graph_id]
        if include_checks:
            check = {k: v for k, v in record.items() if not k.startswith('_')}
            checks.append({**check, 'verification': status})
        if status['status'] == 'unavailable':
            continue
        valid = status.get('freshness') == 'valid'
        if not valid and not include_stale:
            continue
        rank = (valid, locator['checked_at'])
        if chosen is None or rank > (chosen['verification'].get('freshness') == 'valid', chosen['checked_at']):
            chosen = {**node, 'kind': 'lean', 'declaration_kind': node.get('kind'),
                      'name': candidate['name'], 'module': candidate['module'], 'revision': candidate['revision'],
                      'graph_id': graph_id, 'source': locator['source'], 'checked_at': locator['checked_at'],
                      'verification': {**status, 'proof_status': _node_proof(node, status['status'])}}
            if valid and not include_checks:
                break
    if chosen is not None:
        return {**chosen, 'score': candidate['score'], 'checks': checks}
    return None


def snapshot_get(root: Path, graph_id: str, name='', *, offset=0, limit=100, fields=None):
    """The exact historical check, or one node and its direct references."""
    if not re.fullmatch(r'[0-9a-f]{24}', graph_id or ''):
        return {'error': 'Invalid graph_id'}
    if offset < 0 or not 1 <= limit <= 200:
        return {'error': 'Use offset >= 0 and a limit between 1 and 200'}
    root = Path(root).resolve()
    try:
        locator, original, receipt, graph = read_snapshot(root, graph_id)
        def wants(*keys):
            return fields is None or not fields.isdisjoint(keys)
        status = (_formal_status(root, locator, receipt, original)
                  if wants('verification', 'node', 'nodes', 'edges', 'dependencies', 'used_by') else None)
        identities = _identity_context(locator, receipt) if wants('revision', 'node', 'nodes', 'usage', 'fact_ids') else None
        def node_view(node):
            view = dict(node)
            if identities is not None:
                view['module'], view['revision'] = _declaration_identity(root, locator, receipt, node, identities)
            elif node.get('module', '<current-source>') == '<current-source>':
                view['module'] = 'source:' + locator['source']
            if status is not None:
                view['verification'] = {**status, 'proof_status': _node_proof(node, status['status'])}
            return view
        def edge_view(edge):
            return {**edge, 'verification': {'level': status['level'], 'status': status['status'],
                    'origin': 'lean_expression', 'scope': edge['kind']}}
        base = {'kind': 'lean', 'graph_id': graph_id, 'source': locator['source'],
                'receipt_file': locator['receipt_file'], 'receipt_sha256': locator['receipt_sha256'],
                'checked_at': locator['checked_at']}
        if status is not None:
            base['verification'] = status
        if wants('root', 'local_declarations', 'local_propositions', 'local_proofs', 'root_has_proof',
                 'external_references', 'edges', 'scope'):
            base.update(_graph_summary(graph))
        if not name:
            if wants('nodes'):
                base['nodes'] = [node_view(n) for n in graph['nodes'][offset:offset + limit]]
            if wants('edges'):
                base['edges'] = [edge_view(e) for e in graph['edges'][offset:offset + limit]]
            if wants('page'):
                base['page'] = {'offset': offset, 'limit': limit, 'nodes_total': len(graph['nodes']),
                                'edges_total': len(graph['edges'])}
            return base
        node = next((node for node in graph['nodes'] if node['name'] == name), None)
        if node is None:
            return {'error': 'Unknown formal declaration: ' + name}
        base['node'] = node_view(node)
        page = {'offset': offset, 'limit': limit}
        for field, endpoint in (('dependencies', 'target'), ('used_by', 'source')):
            if wants(field, 'page'):
                edges = [edge for edge in graph['edges'] if edge[endpoint] == name]
                page[field + '_total'] = len(edges)
                if wants(field):
                    base[field] = [edge_view(e) for e in edges[offset:offset + limit]]
        if wants('page'):
            base['page'] = page
        return base
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {'error': str(exc)}


def declaration_get(root: Path, module: str, name: str, revision: str | None = None, *, offset=0, limit=100, fields=None):
    value_fields = {'kind', 'module', 'name', 'revision', 'statement', 'is_proposition', 'has_proof',
                    'is_statement_definition', 'definition_body', 'declaration_kind', 'expanded_statement',
                    'external', 'selection_required'}
    values_only = fields is not None and fields <= value_fields
    matches = declaration_entries(root, include_internal=True, include_stale=True, module=module,
                                  name=name, revision=revision, defer_validation=values_only)
    if not matches:
        return {'error': 'Unknown declaration revision'}
    if revision is None:
        out = {'kind': 'lean', 'module': module, 'name': name, 'selection_required': True}
        if not values_only:
            out['versions'] = sorted(matches, key=lambda entry: entry['revision'])
        return out
    entry = matches[0]
    if values_only:
        node = {k: entry[k] for k in value_fields if k in entry}
        node['kind'] = entry['declaration_kind']
        return {'kind': 'lean', 'module': module, 'revision': revision, 'node': node}
    return {**snapshot_get(root, entry['graph_id'], name, offset=offset, limit=limit, fields=fields),
            'module': module, 'revision': revision, 'checks': entry['checks']}


def check_blueprint_node(root: Path, *, document, node_id: str | None, source: str, theorem: str,
                         stage: str = 'statement', proof_id: str | None = None,
                         mode: str = 'proof', timeout: float = 180,
                         deadline: float | None = None, publish_declaration: bool = False) -> dict[str, Any]:
    """Keep the original research and paper check entry point."""
    from pharos.blueprint.checks import check_blueprint_node as check

    return check(root, document=document, node_id=node_id, source=source, theorem=theorem,
                 stage=stage, proof_id=proof_id, mode=mode, timeout=timeout, deadline=deadline,
                 publish_declaration=publish_declaration, publisher=publish_declaration_check)


def publish_declaration_check(root: Path, result: dict, deadline: float) -> None:
    """Register one successful research check for discovery in the shared catalog."""
    from pharos.integrations import lean_check

    if Path(result['receipt_file']).parts[:2] != ('formal', 'receipts'):
        raise ValueError('Only a research receipt can enter the declaration catalog')
    lean_check.confirm_check_inputs(root, result, deadline)
    receipt = result['receipt']
    locator = {key: result[key] for key in ('graph_id', 'source', 'source_sha256', 'receipt_file', 'receipt_sha256')}
    locator.update(schema_version=3,
        origin='lean_declaration_export' if receipt['mode'] == 'declaration' else 'lean_proof_term_export',
        theorem=receipt['theorem'], checked_at=receipt['checked_at'])
    lean_evidence.require_publication(receipt, receipt_path=_inside(root, locator['receipt_file']),
                                      receipt_sha256=locator['receipt_sha256'])
    lean_check.check_deadline(deadline, 'locator_publication')
    atomic_text(root / 'fact_graph' / 'lean_dependencies' / (locator['graph_id'] + '.json'),
                json.dumps(locator, ensure_ascii=False, separators=(',', ':')))


def _immutable_bytes(root: Path, folder: str, data: bytes) -> tuple[str, str]:
    """Publish content-addressed evidence without modifying existing bytes."""
    import tempfile
    sha = hashlib.sha256(data).hexdigest()
    directory = root / folder
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / sha
    if target.exists():
        if _digest(target) != sha:
            raise ValueError('Content-addressed evidence was modified')
    else:
        fd, temp = tempfile.mkstemp(prefix='.pending-', dir=directory)
        try:
            with os.fdopen(fd, 'wb') as out:
                out.write(data)
            # Concurrent identical writes have identical bytes and identity.
            os.replace(temp, target)
        finally:
            Path(temp).unlink(missing_ok=True)
    return str(target.relative_to(root)).replace('\\', '/'), sha


def prepare_blueprint_group(root: Path, *, fact_id: str, source_scopes: list[dict],
                            members: list[dict], explanation: str, coverage: str) -> dict:
    """Resolve exact source scopes and every member from real, current receipts."""
    from pharos.blueprint import parse_document
    from pharos.core.blueprint_identity import canonical_bytes, correspondence_group_id
    root = Path(root).resolve()
    if coverage not in {'exact', 'partial', 'direction', 'conditional'} or not explanation.strip():
        raise ValueError('Provide a coverage and an explanation of the complete group')
    if not source_scopes or not members:
        raise ValueError('A correspondence requires source scopes and resolved members')
    graph = FactGraph(root)
    raw = graph.get_raw(fact_id)
    if raw is None:
        raise ValueError('Unknown or revoked fact')
    fact_sha = fact_content_digest(raw)
    original_fact = graph.files.resolve_fact(fact_id)
    actual_fact = original_fact.path.resolve()
    actual_fact_sha = _digest(actual_fact)
    resolved, evidence, owned_paths = [], [], set()
    inline_definition_budget = [65536]
    member_fields = {'graph_id', 'name'}
    receipt_fields = {'receipt_file', 'receipt_sha256', 'source', 'source_sha256'}
    with _publication_evidence_scope():
        for choice in members:
            fields = set(choice)
            if fields not in (member_fields, member_fields | receipt_fields):
                raise ValueError('Select each member by graph_id and name, with the full receipt locator if needed')
            if fields == member_fields:
                locator, original, receipt, dependency = read_snapshot(root, choice['graph_id'])
            else:
                locator, original, receipt, dependency = read_snapshot(root, choice['graph_id'],
                    locator_hint=choice, allow_index_fallback=False)
            matches = [n for n in dependency['nodes'] if n.get('name') == choice['name']]
            if len(matches) != 1 or not _resolved_declaration(matches[0], dependency, receipt):
                raise ValueError('Declaration is unresolved or is only an external dependency boundary')
            status = _formal_status(root, locator, receipt, original)
            if status['freshness'] != 'valid':
                raise ValueError('Member evidence is not current: ' + choice['name'])
            module, revision = _declaration_identity(root, locator, receipt, matches[0])
            member = {'module':module, 'name':choice['name'], 'revision':revision,
                      'graph_id':locator['graph_id'], 'receipt_file':locator['receipt_file'].replace('\\', '/'),
                      'receipt_sha256':locator['receipt_sha256'], 'source':locator['source'].replace('\\', '/'),
                      'source_sha256':locator['source_sha256']}
            resolved.append(member)
            def compact(node):
                fields = ('name','module','kind','statement','expanded_statement','definition_body',
                          'is_proposition','is_statement_definition','has_proof')
                result = {key:node[key] for key in fields if key in node}
                for key in ('statement','expanded_statement','definition_body'):
                    value = result.get(key)
                    if isinstance(value, str):
                        limit = min(8000, inline_definition_budget[0])
                        inline_definition_budget[0] -= min(len(value), limit)
                        if len(value) > limit:
                            result[key] = {'preview':value[:limit], 'length':len(value),
                                'sha256':hashlib.sha256(value.encode('utf-8')).hexdigest(),
                                'lookup':{'tool':'fact_get','graph_id':locator['graph_id'], 'name':node['name']}}
                return result
            # Include actual owned definitions in the type/definition closure.
            by_name = {node['name']:node for node in dependency.get('nodes', [])}
            edges_by_source = {}
            for edge in dependency.get('edges', []):
                if edge.get('kind') in {'type_reference','definition_reference'}:
                    edges_by_source.setdefault(edge.get('source'), []).append(edge.get('target'))
            needed, todo = set(), [choice['name']]
            while todo:
                current = todo.pop()
                for target in edges_by_source.get(current, ()):
                    node = by_name.get(target)
                    if node and target not in needed and not node.get('external') and node.get('definition_body'):
                        needed.add(target); todo.append(target)
            definitions = [compact(by_name[name]) for name in sorted(needed)]
            for owned in (receipt.get('owned_build') or {}).get('modules', []):
                if owned.get('source'):
                    path = Path(owned['source']).resolve()
                    if path.is_relative_to(root):
                        owned_paths.add(path.relative_to(root).as_posix())
            evidence.append({'member':member, 'declaration':compact(matches[0]),
                             'owned_definitions':definitions,
                             'receipt_status':receipt['status'], 'proof_status':_node_proof(matches[0], status['status']),
                             'root_name':receipt.get('theorem'), 'root_status':receipt.get('proof_status'),
                             'checked_at':receipt['checked_at']})
    resolved.sort(key=canonical_bytes)
    evidence.sort(key=lambda item: canonical_bytes(item['member']))
    if len({(m['module'], m['name'], m['revision']) for m in resolved}) != len(resolved):
        raise ValueError('Duplicate declaration version in the group')
    names = [m['name'] for m in resolved]
    if len(set(names)) != len(names):
        raise ValueError('Same declaration name has multiple versions; choose one exact endpoint')
    group_id = correspondence_group_id(fact_id, fact_sha, resolved)
    docs, scopes, source_texts = {}, [], []
    for requested in source_scopes:
        if set(requested) - {'document', 'node_id', 'stage', 'proof_id'}:
            raise ValueError('Unexpected source scope fields')
        document = requested.get('document')
        if not isinstance(document, str):
            raise ValueError('A registered document path is required')
        path = _inside(root, document)
        document = path.relative_to(root).as_posix()
        view = docs.get(document)
        if view is None:
            view = docs[document] = parse_document(root, document)
        if view['problems'] or any(item.get('kind') == 'cross_document_uses' for item in view.get('unresolved', [])):
            raise ValueError('Source document contains unresolved structural or cross-document dependencies')
        node = next((n for n in view['nodes'] if n['node_id'] == requested.get('node_id')), None)
        if node is None:
            raise ValueError('Unknown or stale node scope')
        binding = node.get('fact_binding') or {}
        basis = binding.get('basis') or {}
        if (binding.get('status') not in {'candidate', 'confirmed'} or binding.get('fact_id') != fact_id
                or binding.get('fact_content_sha256') != fact_sha
                or not basis.get('path') or _inside(root, basis['path']) != actual_fact
                or basis.get('sha256') != actual_fact_sha):
            raise ValueError('Node does not have an exact, source-backed fact binding')
        stage = requested.get('stage')
        scope = {'document':document, 'node_id':node['node_id'], 'stage':stage}
        if stage == 'statement':
            if requested.get('proof_id'):
                raise ValueError('Statement scope cannot select a proof')
            candidates = node['lean_candidates']
            source = node['source']
        elif stage == 'proof':
            proof = next((p for p in node['proofs'] if p['proof_id'] == requested.get('proof_id')), None)
            if proof is None:
                raise ValueError('Proof scope does not belong to this exact node')
            scope['proof_id'] = proof['proof_id']
            candidates, source = proof['lean_candidates'], proof['source']
        else:
            raise ValueError('Scope stage must be statement or proof')
        if set(c['name'] for c in candidates) != set(names):
            raise ValueError('Every scope must match the complete registered declaration group')
        data = _inside(root, source['path']).read_bytes()
        fragment = data[source['start']:source['end']]
        if hashlib.sha256(fragment).hexdigest() != source['content_sha256']:
            raise ValueError('Source scope no longer matches its exact bytes')
        source_text = fragment.decode('utf-8')
        if len(source_text) > 16000:
            source_texts.append({'scope':scope, 'preview':source_text[:16000],
                'length':len(source_text), 'source':source,
                'lookup':{'tool':'file_read','path':source['path'],
                          'expected_sha256':_digest(_inside(root, source['path']))}})
        else:
            source_texts.append({'scope':scope, 'text':source_text})
        scopes.append(scope)
    scopes.sort(key=canonical_bytes)
    if len({canonical_bytes(scope) for scope in scopes}) != len(scopes):
        raise ValueError('Duplicate review scope')
    source_texts.sort(key=lambda item: canonical_bytes(item['scope']))
    documents, material_paths = [], set()
    for document, view in sorted(docs.items()):
        frozen_files = []
        for item in view['files']:
            path = _inside(root, item['path'])
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != item['sha256']:
                raise ValueError('Source changed during group freeze')
            snap, sha = _immutable_bytes(root, 'formal/blueprint/snapshots', data)
            frozen_files.append({**item, 'snapshot_path':snap})
            try:
                data.decode('utf-8-sig')
            except UnicodeDecodeError:
                pass
            else:
                material_paths.add(item['path'])
        documents.append({'document':document, 'document_id':view['document_id'],
                          'document_revision':view['document_revision'], 'manifest':view['manifest'],
                          'parser':view.get('parser'), 'nodes':view['nodes'], 'files':frozen_files})
    for member in resolved:
        material_paths.add(member['source'])
    material_paths.update(owned_paths)
    bound_receipts = [{'path':member['receipt_file'], 'binding_kind':'raw_sha256',
                       'raw_sha256':member['receipt_sha256'], 'graph_id':member['graph_id'],
                       'name':member['name']} for member in resolved]
    record = {'record_format_version':1, 'group_id':group_id, 'fact_id':fact_id,
              'fact_content_sha256':fact_sha, 'members':resolved, 'source_scopes':scopes,
              'source_documents':documents, 'evidence_scope':'blueprint'}
    message = json.dumps({'bindings': {k:record[k] for k in ('group_id','fact_id','fact_content_sha256','members','source_scopes')},
                          'fact_statement':section_of(raw, 'statement'), 'sources':source_texts,
                          'member_evidence':evidence, 'coverage':coverage, 'explanation':explanation},
                         ensure_ascii=False, sort_keys=True)
    return {'record':record, 'statement':section_of(raw, 'statement'), 'proof':message,
            'material_paths':sorted(material_paths), 'bound_receipts':bound_receipts,
            'fact_path':str(actual_fact.relative_to(root)),
            'fact_raw_sha256':actual_fact_sha}


def review_blueprint_group(root: Path, *, fact_id: str, source_scopes: list[dict],
                           members: list[dict], explanation: str, coverage: str,
                           reviewer: Callable[[str, str], dict]) -> dict:
    """Request independent group review, then publish the exact reviewed record."""
    from pharos.platform import file_lock
    from pharos.core.blueprint_identity import canonical_bytes
    root = Path(root).resolve()
    prepared = prepare_blueprint_group(root, fact_id=fact_id, source_scopes=source_scopes,
                                       members=members, explanation=explanation, coverage=coverage)
    context = CURRENT.get()
    if not isinstance(context, dict):
        raise ValueError('An independent service review context is required')
    previous = context.get('blueprint_review_materials')
    previous_receipts = context.get('blueprint_review_receipts')
    context['blueprint_review_materials'] = prepared['material_paths']
    context['blueprint_review_receipts'] = prepared['bound_receipts']
    try:
        response = reviewer(prepared['statement'], prepared['proof'])
    finally:
        if previous is None:
            context.pop('blueprint_review_materials', None)
        else:
            context['blueprint_review_materials'] = previous
        if previous_receipts is None:
            context.pop('blueprint_review_receipts', None)
        else:
            context['blueprint_review_receipts'] = previous_receipts
    task = context.get('review_task')
    if not isinstance(task, dict) or task.get('status') != 'completed' or not task.get('provenance'):
        raise ValueError('The review must come from a completed independent execution')
    accepted = _accepted(response)
    if accepted:
        report = response['verification_report']
        member_checks = report.get('member_coverage')
        if not isinstance(member_checks, list):
            raise ValueError('The independent review must explain the contribution of each group member')
        expected = {(m['module'], m['name'], m['revision']) for m in prepared['record']['members']}
        actual = set()
        for item in member_checks:
            if (not isinstance(item, dict) or not all(isinstance(item.get(k), str) and item[k].strip()
                    for k in ('module', 'name', 'revision', 'contribution'))):
                raise ValueError('Malformed member coverage explanation')
            actual.add((item['module'], item['name'], item['revision']))
        if actual != expected or len(member_checks) != len(expected):
            raise ValueError('Independent review does not cover the complete exact group')
        if not isinstance(report.get('scope_explanation'), str) or not report['scope_explanation'].strip():
            raise ValueError('Independent review must explain assumptions, missing directions and overall coverage')
    # Reconstruct from actual inputs after the independent execution. The
    # service also checks that the review request hash is byte-for-byte the same.
    after = prepare_blueprint_group(root, fact_id=fact_id, source_scopes=source_scopes,
                                    members=members, explanation=explanation, coverage=coverage)
    if after['record'] != prepared['record'] or after['proof'] != prepared['proof']:
        raise ValueError('Group, source scope or evidence changed during review')
    record = after['record']
    bindings = {k:record[k] for k in ('group_id', 'fact_id', 'fact_content_sha256', 'members', 'source_scopes')}
    provenance = {'task_id':task['task_id'], 'execution':task.get('execution'),
                  'provenance':task['provenance'], 'result_sha256':task.get('result_sha256')}
    review = {'record_format_version':1, 'bindings':bindings, 'coverage':coverage,
              'response':response, 'provenance':provenance}
    review_bytes = canonical_bytes(review)
    explicit_receipts = {(member['graph_id'], member['name'])
                         for member in members if 'receipt_file' in member}
    # Lock ordering: Blueprint -> fact graph -> Lean source/build -> group.
    # No lock is held across the independent execution.
    lean_root = root / 'lean'
    project = lean_environment.configured_project((CURRENT.get() or {}).get('config', {})) or lean_root
    with file_lock(root / '.blueprint.lock'):
        with file_lock(FactGraph(root).dir / '.write.lock'):
            with ExitStack() as project_locks:
                acquired = project_locks.enter_context(lean_environment.project_lock(project, source_root=lean_root))
                if not acquired:
                    raise ValueError('Lean sources are busy; retry review publication')
                locked_projects = {Path(project).resolve()}
                if _digest(_inside(root, after['fact_path'])) != after['fact_raw_sha256']:
                    raise ValueError('Fact changed before review publication')
                for doc in record['source_documents']:
                    for item in doc['files']:
                        if _digest(_inside(root, item['path'])) != item['sha256']:
                            raise ValueError('Blueprint source changed before review publication')
                        if _digest(_inside(root, item['snapshot_path'])) != item['sha256']:
                            raise ValueError('Frozen Blueprint source bytes changed')
                with _publication_evidence_scope():
                    for member in record['members']:
                        if (member['graph_id'], member['name']) in explicit_receipts:
                            locator, original, receipt, _ = read_snapshot(root, member['graph_id'],
                                locator_hint=member, allow_index_fallback=False)
                        else:
                            locator, original, receipt, _ = read_snapshot(root, member['graph_id'])
                        if locator['receipt_sha256'] != member['receipt_sha256']:
                            raise ValueError('Member receipt changed before review publication')
                        if receipt.get('project'):
                            selected_project = Path(receipt['project']).resolve()
                            if selected_project not in locked_projects:
                                locked = project_locks.enter_context(lean_environment.project_lock(selected_project))
                                if not locked:
                                    raise ValueError('Lean sources are busy; retry review publication')
                                locked_projects.add(selected_project)
                        if _formal_status(root, locator, receipt, original)['freshness'] != 'valid':
                            raise ValueError('Member evidence changed before review publication')
                with file_lock(root / 'formal' / 'blueprint' / '.groups.lock'):
                    review_path, review_sha = _immutable_bytes(root, 'formal/blueprint/reviews', review_bytes)
                    record['correspondence'] = {'status':'matched' if accepted else 'mismatch',
                        'coverage':coverage, 'review_file':review_path, 'review_sha256':review_sha}
                    record['provenance'] = provenance
                    data = canonical_bytes(record)
                    revision = hashlib.sha256(data).hexdigest()
                    target = root / 'formal' / 'blueprint' / 'groups' / record['group_id'] / (revision + '.json')
                    if target.exists():
                        if _digest(target) != revision:
                            raise ValueError('Immutable group record was modified')
                    else:
                        atomic_text(target, data.decode('utf-8'))
                        if _digest(target) != revision:
                            raise ValueError('Published group bytes differ from the record revision')
    return {'status':'reviewed', 'accepted':accepted, 'fact_id':fact_id, 'group_id':record['group_id'],
            'record_revision':revision, 'review_file':review_path, 'coverage':coverage,
            'relation_id':'3/lean_correspondence/' + record['group_id'] + '/' + revision}

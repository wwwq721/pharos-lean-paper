"""Read directed, versioned relations from the records that actually assert them."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pharos.core import FactGraph
from pharos.core.fact_files import AmbiguousLegacyFact, FactFiles, parse_frontmatter
from .evidence import (EVIDENCE_PROVIDERS, checked_id,
                       evidence_definition, get_fact_evidence, page_size, read_evidence)
from .task_inputs import input_at, scan_inputs


@dataclass
class Edge:
    key: tuple                 # Each component comes from an exact original record.
    source: dict
    target: dict
    context: dict              # Material used only for the requested labels or evidence.


def _predecessor(root, dependent, predecessor, dependent_revision=None, predecessor_revision=None,
                 *, source_file=None):
    files = FactFiles(root)
    original = source_file or files.resolve_fact(dependent, dependent_revision, allow_revoked=True)
    predecessors = parse_frontmatter(original.text)['predecessors']
    if predecessor not in predecessors:
        raise ValueError('Predecessor is absent from this exact source fact')
    revision = original.revision
    target = {'kind': 'fact', 'fact_id': checked_id(predecessor, 16, 'predecessor')}
    if predecessor_revision != '-':
        try:
            other = files.resolve_fact(predecessor, predecessor_revision, allow_revoked=True)
            target['fact_content_sha256'] = other.revision
        except ValueError:
            if predecessor_revision is not None:
                raise
    if 'fact_content_sha256' not in target:
        target['revision_status'] = 'unavailable'
    source = {'kind': 'fact', 'fact_id': dependent, 'fact_content_sha256': revision}
    locator = {'path': original.path.relative_to(root).as_posix(), 'fact_content_sha256': revision,
               'field': 'predecessors', 'index': predecessors.index(predecessor)}
    entry = {'locator': locator, 'value': predecessor, 'summary': predecessor}
    return Edge((dependent, predecessor, revision, target.get('fact_content_sha256', '-')),
                source, target, {'entry': entry})


def _predecessors(root, fact_id, include_history, unavailable):
    graph = FactGraph(root)
    original = graph.files.resolve_fact(fact_id)
    for predecessor in dict.fromkeys(parse_frontmatter(original.text)['predecessors']):
        yield _predecessor(root, fact_id, predecessor, source_file=original)
    # Reverse lookup is needed only for a requested predecessor relation. A single ID reads two endpoints.
    for dependent in graph.list():
        if dependent != fact_id:
            original = graph.files.resolve_fact(dependent)
            try:
                if fact_id in parse_frontmatter(original.text)['predecessors']:
                    yield _predecessor(root, dependent, fact_id, source_file=original)
            except AmbiguousLegacyFact as exc:
                unavailable.append({'fact_id': dependent, 'reason': str(exc)})


def _correspondence(root, fact_id, revision):
    if len(fact_id) == 64:
        from .groups import read_group_record
        record = read_group_record(root, fact_id, revision)
        return _group_edge(root, record)
    raise ValueError('Use the exact schema 3 group and review revision')


def _group_edge(root, record, *, describe_only=False):
    from .groups import group_info
    info = ({'coverage': record.get('correspondence', {}).get('coverage', 'unreviewed'),
             'freshness': 'not_checked', 'correspondence_status': 'not_checked'}
            if describe_only else group_info(root, record))
    source = {'kind': 'fact', 'fact_id': record['fact_id'], 'fact_content_sha256': record['fact_content_sha256']}
    targets = [{'kind': 'lean', **{k: m[k] for k in ('module', 'name', 'revision', 'graph_id', 'receipt_sha256')}} for m in record['members']]
    return Edge((record['group_id'], record['record_revision']), source, {}, {'group': record, 'info': info, 'targets': targets})


def _correspondences(root, fact_id, include_history, unavailable):
    from .groups import list_group_records
    for record in list_group_records(root, fact_id, unavailable=unavailable):
        yield _group_edge(root, record)


def _task_edge(frozen):
    task_id = frozen.task['task_id']
    revision = frozen.task['input_sha256']
    index = frozen.index
    source = {'kind': 'task', 'task_id': task_id, 'input_sha256': revision, 'material_index': index}
    locator = {'path': f'tasks/{task_id}/task.json', 'input_sha256': revision, 'pointer': f'/input/materials/{index}'}
    if frozen.text_digest:
        locator['material_text_sha256'] = frozen.text_digest
    summary = {key: frozen.item[key] for key in ('path', 'fact_id', 'sha256') if key in frozen.item}
    entry = {'locator': locator, 'value': frozen.item, 'summary': summary}
    return Edge((task_id, revision, str(index)), source, frozen.target, {'entry': entry})


def _task_input(root, task_id, revision, index):
    if not re.fullmatch(r'0|[1-9][0-9]{0,9}', index):
        raise ValueError('Invalid frozen material index')
    return _task_edge(input_at(root, task_id, revision, int(index)))


def _task_inputs(root, fact_id, include_history, unavailable):
    for frozen in scan_inputs(root, {fact_id}, unavailable):
        yield _task_edge(frozen)


@dataclass(frozen=True)
class RelationReader:
    list_edges: Callable
    resolve: Callable
    arity: int
    endpoints: tuple[str, str]
    has_history: bool = False


RELATION_PROVIDERS = {
    'declared_predecessor': RelationReader(_predecessors, _predecessor, 4, ('fact', 'fact')),
    'lean_correspondence': RelationReader(_correspondences, _correspondence, 2, ('fact', 'lean'), has_history=True),
    'task_input': RelationReader(_task_inputs, _task_input, 3, ('task', 'fact')),
}


def list_blueprint_relations(root, relation_type, *, offset=0, limit=20, **selection):
    from .blueprint import relations
    page_size(offset, limit, 100)
    rows, unresolved = relations(root, relation_type, **selection)
    return {'schema_version': '3', 'relation_type': relation_type, 'offset': offset, 'limit': limit,
            'results': rows[offset:offset + limit],
            'next_offset': offset + limit if offset + limit < len(rows) else None,
            'unresolved': unresolved}


def _blueprint_get(root, locator):
    from .blueprint import get_relation
    return get_relation(root, locator)


for _kind, _target in [('blueprint_fact', 'fact'), ('blueprint_lean', 'lean'), ('blueprint_uses', 'blueprint_node')]:
    RELATION_PROVIDERS[_kind] = RelationReader(list_blueprint_relations, _blueprint_get, 1,
                                              ('blueprint_node', _target))


def _provider(catalog, relation_type):
    definition = catalog.relations.get(relation_type)
    if not definition:
        raise ValueError(f'Unknown relation type {relation_type!r} in knowledge schema {catalog.version}')
    name = definition['provider']
    if name not in RELATION_PROVIDERS:
        raise ValueError(f'Relation reader {name!r} unavailable for schema {catalog.version}')
    return name


def _reader(root, provider, edge):
    def read(source):
        if source == 'relation.provider':
            return provider
        if 'info' in edge.context:
            return edge.context['info'].get(source.split('.')[-1])
        return None

    return read


def _view(catalog, relation_type, edge, labels, read):
    relation_id = '/'.join((catalog.version, relation_type, *edge.key))
    row = {'schema_version': catalog.version, 'relation_id': relation_id, 'type': relation_type,
           'source': edge.source, 'target': edge.target}
    if 'group' in edge.context:
        record = edge.context['group']
        row.pop('target')
        row.update(targets=edge.context['targets'], group_id=record['group_id'],
                   record_revision=record['record_revision'], source_scopes=record['source_scopes'],
                   source_scope_versions=edge.context['info'].get('source_scope_versions', []),
                   **{k: edge.context['info'][k] for k in ('coverage', 'correspondence_status', 'freshness')})
    if labels is not None:
        target = 'relation:' + _provider(catalog, relation_type)
        row['labels'] = catalog.project(target, labels, read)
    return row


def list_relations(root, fact_id=None, relation_type='lean_correspondence', *, labels=None, filters=None, offset=0, limit=20,
                   schema_version=None, include_history=False, group_id=None, module=None, name=None, revision=None,
                   node_id=None, document=None, document_id=None, document_revision=None, label=None):
    from .catalog import get_catalog

    catalog = get_catalog(schema_version)
    if relation_type.startswith('blueprint_'):
        return list_blueprint_relations(root, relation_type, fact_id=fact_id, offset=offset, limit=limit,
            node_id=node_id, document=document, document_id=document_id, document_revision=document_revision, label=label)
    provider = _provider(catalog, relation_type)
    reader = RELATION_PROVIDERS[provider]
    if include_history and not reader.has_history:
        raise ValueError(f'include_history is not supported for {relation_type}')
    target = 'relation:' + provider
    condition = catalog.relations[relation_type].get('where')
    catalog.check_selection(target, labels, filters)
    page_size(offset, limit, 100)
    root = Path(root).resolve()
    if fact_id is not None and not FactGraph(root).exists(fact_id):
        raise ValueError('Unknown or revoked fact_id: ' + fact_id)
    if fact_id is None and relation_type != 'lean_correspondence':
        raise ValueError('fact_id is required for this relation')
    rows, matched, next_offset = [], 0, None
    unavailable = []
    for edge in reader.list_edges(root, fact_id, include_history, unavailable):
        group = edge.context.get('group')
        if group is not None:
            if group_id and group['group_id'] != group_id:
                continue
            if node_id and not any(s['node_id'] == node_id for s in group['source_scopes']):
                continue
            if any((module, name, revision)) and not any(all(v is None or m[k] == v for k, v in
                    [('module', module), ('name', name), ('revision', revision)]) for m in group['members']):
                continue
        read = _reader(root, provider, edge)
        if condition and not catalog.matches(target, condition, read):
            continue
        if filters and not catalog.matches(target, filters, read):
            continue
        if matched >= offset:
            if len(rows) == limit:
                next_offset = offset + limit
                break
            rows.append(_view(catalog, relation_type, edge, labels, read))
        matched += 1
    return {'schema_version': catalog.version, 'fact_id': fact_id, 'relation_type': relation_type,
            'offset': offset, 'limit': limit, 'next_offset': next_offset, 'results': rows,
            **({'unavailable': unavailable} if unavailable else {})}


def get_relation(root, relation_id, *, labels=None, evidence=None, detail='summary',
                 offset=0, limit=2000, schema_version=None, artifact_sha256=None):
    from .catalog import get_catalog

    if isinstance(relation_id, str) and relation_id.startswith(('3/blueprint_fact/', '3/blueprint_lean/', '3/blueprint_uses/')):
        from .blueprint import get_relation as blueprint_relation
        row = blueprint_relation(root, relation_id)
        if row is None:
            raise ValueError('The exact source version for this relation is unavailable')
        return row

    if not isinstance(relation_id, str) or len(relation_id) > 2048:
        raise ValueError('Invalid relation ID')
    parts = relation_id.split('/')
    if len(parts) < 3 or any(not part for part in parts):
        raise ValueError('Use an exact relation_id returned by relation_list')
    version, relation_type, *binding = parts
    if schema_version is not None and version != schema_version:
        raise ValueError('Requested schema_version differs from the version in relation_id')
    catalog = get_catalog(version)
    provider = _provider(catalog, relation_type)
    subject = 'relation:' + provider
    catalog.check_selection(subject, labels, None)
    if evidence is not None:
        evidence_definition(catalog, evidence, provider)
    if artifact_sha256 is not None:
        if evidence != 'lean_receipt':
            raise ValueError('artifact_sha256 is for a receipt within a group')
        checked_id(artifact_sha256, 64, 'artifact_sha256')
    reader = RELATION_PROVIDERS[provider]
    if len(binding) != reader.arity:
        raise ValueError('Invalid versioned locator for ' + relation_type)
    root = Path(root).resolve()
    condition = catalog.relations[relation_type].get('where')
    try:
        if provider == 'lean_correspondence' and evidence == 'lean_receipt' and labels is None and not condition:
            from .groups import read_group_record
            record = read_group_record(root, *binding, include_members=False)
            edge = _group_edge(root, record, describe_only=True)
        else:
            edge = reader.resolve(root, *binding)
    except (OSError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f'Bound record for {relation_type} is unavailable: {exc}') from exc
    read = _reader(root, provider, edge)
    if condition and not catalog.matches(subject, condition, read):
        raise ValueError(f'Bound record does not meet the condition for relation {relation_type!r} in schema {version}')
    row = _view(catalog, relation_type, edge, labels, read)
    if evidence is not None:
        row['evidence'] = read_evidence({'root': root, 'artifact_sha256': artifact_sha256, **edge.context}, catalog, evidence, provider,
                                        detail, offset, limit)
    return row

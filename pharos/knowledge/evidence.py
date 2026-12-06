"""Read one previously recorded artifact, at its bound version, without executing research."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from pharos.core._util import bound_file_page as _file_page, checked_id, page_size, text_page as _page
from pharos.core.fact_files import FactFiles, section_of
from pharos.integrations.formal_records import data_path


def _written_proof(ctx, detail, offset, limit):
    original = FactFiles(ctx['root']).resolve_fact(ctx['fact_id'], ctx.get('revision'))
    path, revision = original.path, original.revision
    proof = section_of(original.text, 'proof')
    locator = {'path': path.relative_to(ctx['root']).as_posix(), 'section': 'proof',
               'fact_content_sha256': revision}
    if not proof:
        return {'status': 'absent', 'revision': revision, 'locator': locator}
    text = proof if detail == 'raw' else proof.split('\n\n', 1)[0]
    return {'revision': revision, 'revision_kind': 'fact_content_sha256',
            'locator': locator, 'proof_length': len(proof), **_page(text, offset, limit)}


def _review_field(report, pointer):
    value = report
    for token in pointer[1:].split('/'):
        key = token.replace('~1', '/').replace('~0', '~')
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and re.fullmatch(r'0|[1-9][0-9]*', key) and int(key) < len(value):
            value = value[int(key)]
        else:
            raise KeyError(pointer)
    return value


def _linked_file(ctx, provider, detail, offset, limit, *, pointer=None):
    if 'group' not in ctx:
        raise ValueError('Formal evidence requires one exact schema 3 group review')
    return _group_evidence(ctx, provider, detail, offset, limit, pointer=pointer)


def _declared_input(ctx, detail, offset, limit):
    record = ctx['entry']
    # Return one exact field in its enclosing version, even when a task has many or very large materials.
    value = record['value'] if detail == 'raw' else record['summary']
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    return {'locator': record['locator'], **_page(text, offset, limit)}


def _lean_receipt(ctx, detail, offset, limit):
    if 'graph_id' in ctx:
        from .declaration_evidence import read_receipt
        return read_receipt(ctx, detail, offset, limit)
    return _receipt_group(ctx, detail, offset, limit)


@dataclass(frozen=True)
class EvidenceReader:
    read: Callable
    targets: frozenset[str]
    supports_pointer: bool = False


_FORMAL_TARGETS = frozenset({'fact', 'lean_correspondence'})
EVIDENCE_PROVIDERS = {
    'written_proof': EvidenceReader(_written_proof, frozenset({'fact'})),
    'lean_source': EvidenceReader(partial(_linked_file, provider='lean_source'), _FORMAL_TARGETS),
    'lean_receipt': EvidenceReader(_lean_receipt, _FORMAL_TARGETS | {'lean'}),
    'correspondence_review': EvidenceReader(partial(_linked_file, provider='correspondence_review'), _FORMAL_TARGETS,
                                            supports_pointer=True),
    'predecessor_record': EvidenceReader(_declared_input, frozenset({'declared_predecessor'})),
    'task_material': EvidenceReader(_declared_input, frozenset({'task_input'})),
}


def evidence_definition(catalog, kind, target):
    definition = catalog.evidence.get(kind)
    if not definition:
        raise ValueError(f'Unknown evidence kind {kind!r} in knowledge schema {catalog.version}')
    provider = definition['provider']
    if provider not in EVIDENCE_PROVIDERS:
        raise ValueError(f'Evidence reader {provider!r} unavailable for schema {catalog.version}')
    if target not in definition['targets'] or target not in EVIDENCE_PROVIDERS[provider].targets:
        raise ValueError(f'Evidence {kind!r} does not apply to {target!r}')
    return definition


def read_evidence(ctx, catalog, kind, target, detail, offset, limit):
    definition = evidence_definition(catalog, kind, target)
    if detail not in ('summary', 'raw'):
        raise ValueError('detail must be summary or raw')
    page_size(offset, limit, 16000)
    if 'group' in ctx:
        try:
            reader = EVIDENCE_PROVIDERS[definition['provider']].read
            extra = {'pointer': definition['pointer']} if 'pointer' in definition else {}
            item = reader(ctx, detail=detail, offset=offset, limit=limit, **extra)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            item = {'status': 'unavailable', 'reason': '无法确认：' + str(exc), 'detail': detail}
        return {**item, 'kind': kind}
    reader = EVIDENCE_PROVIDERS[definition['provider']].read
    try:
        extra = {'pointer': definition['pointer']} if 'pointer' in definition else {}
        item = reader(ctx, detail=detail, offset=offset, limit=limit, **extra)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        item = {'status': 'unavailable', 'reason': str(exc)}
    if item.get('status') == 'unavailable' and not item['reason'].startswith('无法确认'):
        item['reason'] = '无法确认：' + item['reason']
    return {'kind': kind, 'detail': detail, 'status': 'available', **item}


def _receipt_group(ctx, detail, offset, limit):
    from pharos.integrations import formal

    root, group = ctx['root'], ctx['group']
    choices = {}
    for member in group['members']:
        choices.setdefault(member['receipt_sha256'], []).append(member)
    result = {'detail': detail, 'status': 'available', 'revision': group['record_revision'],
              'revision_kind': 'group_record_sha256', 'group_id': group['group_id']}
    selected = ctx.get('artifact_sha256')
    if not choices:
        return {**result, 'status': 'absent'}
    if detail == 'raw' and selected is None:
        return {**result, 'status': 'selection_required', 'artifacts': list(choices), 'restart_offset': 0,
                'reason': '请选择摘要中的 artifact_sha256，从该原件的第 0 个字符开始读取。'}
    if selected is not None and selected not in choices:
        raise ValueError('The requested receipt is not part of this exact group')

    files = []
    for sha in [selected] if selected is not None else choices:
        members = choices[sha]
        first = members[0]
        try:
            locator, _, receipt, graph = formal.read_snapshot(root, first['graph_id'], locator_hint=first, view=True)
            names = {node['name']: node for node in graph['nodes']}
            for member in members:
                for key in ('receipt_file', 'source', 'source_sha256', 'receipt_sha256', 'graph_id'):
                    if str(member[key]).replace('\\', '/') != str(locator.get(key)).replace('\\', '/'):
                        raise ValueError('Group member has a different receipt binding: ' + key)
                if member['name'] not in names:
                    raise ValueError('Group member is absent from the actual Lean export')
            binding = {'path': Path(locator['receipt_file']).as_posix(), 'sha256': sha,
                       'graph_id': first['graph_id']}
            if detail == 'raw':
                page = _file_page(data_path(root, binding['path']), sha, '', 'raw', offset, limit)
                return {**result, 'representation': 'receipt_text', 'locator': binding, **page}
            files.append({**binding, 'status': 'available', 'checked_at': receipt.get('checked_at'),
                          'recorded_status': receipt['status'], 'current_validity': 'not_checked',
                          'declarations': [{'name': member['name'], 'has_proof': names[member['name']].get('has_proof')}
                                           for member in members]})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if detail == 'raw':
                raise
            files.append({'sha256': sha, 'status': 'unavailable', 'reason': str(exc)})
    if not any(row['status'] == 'available' for row in files):
        result['status'] = 'unavailable'
    text = json.dumps({'source_scopes': group['source_scopes'], 'files': files}, ensure_ascii=False, indent=2)
    return {**result, 'representation': 'receipt_list', 'files': files, **_page(text, offset, limit)}


def _group_evidence(ctx, kind, detail, offset, limit, *, pointer=None):
    group = ctx['group']
    root = ctx['root']
    if pointer is not None:
        if kind != 'correspondence_review' or not group.get('_review'):
            raise ValueError('Selected review field is unavailable')
        field = _review_field(group['_review'], pointer)
        text = json.dumps(field, ensure_ascii=False, indent=2)
        return {'kind': kind, 'detail': detail, 'status': 'available', 'revision': group['record_revision'],
                'revision_kind': 'group_record_sha256', 'locator': {'group_id': group['group_id'],
                    'path': group['correspondence']['review_file'], 'sha256': group['correspondence']['review_sha256'],
                    'pointer': pointer}, **_page(text, offset, limit)}
    artifacts = []
    if kind == 'correspondence_review':
        corr = group.get('correspondence', {})
        if corr.get('review_file'):
            artifacts.append((corr['review_file'], corr['review_sha256']))
    elif kind == 'lean_source':
        for member in group['members']:
            artifacts.append((member['source'], member['source_sha256']))
    else:
        raise ValueError('Unsupported group evidence kind')
    if not artifacts:
        return {'kind': kind, 'detail': detail, 'status': 'absent', 'revision': group['record_revision']}
    values = []
    for name, expected in dict.fromkeys(artifacts):
        path = data_path(root, name)
        original_name = name
        if kind == 'lean_source' and (not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected):
            candidates = []
            for member in group['members']:
                if member['source'] == name and member['source_sha256'] == expected:
                    candidates.append(str(Path(member['receipt_file']).parent / 'sources' / (expected + '.lean')))
            candidates.append('formal/sources/' + expected + '.lean')
            for candidate in candidates:
                frozen = data_path(root, candidate)
                if frozen.is_file() and hashlib.sha256(frozen.read_bytes()).hexdigest() == expected:
                    path, name = frozen, frozen.relative_to(root).as_posix()
                    break
        if detail == 'raw':
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError('Group evidence bytes changed: ' + name)
            values.append({'path': name, 'sha256': expected, 'text': data.decode('utf-8'),
                           **({'original_path': original_name} if name != original_name else {})})
        else:
            _file_page(path, expected, '', 'summary', 0, 1)
            values.append({'path': name, 'sha256': expected})
    text = json.dumps({'group_id': group['group_id'], 'record_revision': group['record_revision'],
                       'source_scopes': group['source_scopes'], 'files': values}, ensure_ascii=False, indent=2)
    return {'kind': kind, 'detail': detail, 'status': 'available', 'revision': group['record_revision'],
            'revision_kind': 'group_record_sha256', 'group_id': group['group_id'], **_page(text, offset, limit)}


def get_fact_evidence(root, fact_id, evidence, *, detail='summary', offset=0, limit=2000,
                      schema_version=None, revision=None, artifact_sha256=None):
    from .catalog import get_catalog

    catalog = get_catalog(schema_version)
    checked_id(fact_id, 16, 'fact_id')
    evidence_definition(catalog, evidence, 'fact')
    if artifact_sha256 is not None:
        if evidence != 'lean_receipt':
            raise ValueError('artifact_sha256 is for a receipt within a group')
        checked_id(artifact_sha256, 64, 'artifact_sha256')
    if offset and (revision is None or schema_version is None):
        raise ValueError('For another fact evidence page, repeat the returned revision and schema_version')
    if revision is not None:
        checked_id(revision, 64, 'evidence revision')
    root = Path(root).resolve()
    if revision is None and not FactFiles(root).fact_path(fact_id).is_file():
        raise ValueError('Unknown or revoked fact_id: ' + fact_id)
    ctx = {'root': root, 'fact_id': fact_id, 'revision': revision, 'artifact_sha256': artifact_sha256}
    if evidence != 'written_proof':
        from .groups import list_group_records
        unavailable = []
        selected = list_group_records(root, fact_id, unavailable=unavailable, record_revision=revision,
                                      include_members=evidence != 'lean_receipt')
        if len(selected) != 1:
            return {'schema_version': catalog.version, 'fact_id': fact_id, 'evidence': {
                'kind': evidence, 'status': 'selection_required' if selected else 'unavailable' if unavailable else 'absent',
                **({'unavailable': unavailable} if unavailable else {}),
                'records': [{'group_id': r['group_id'], 'revision': r['record_revision']} for r in selected]}}
        ctx['group'] = selected[0]
    item = read_evidence(ctx, catalog, evidence, 'fact', detail, offset, limit)
    return {'schema_version': catalog.version, 'fact_id': fact_id,
            'revision': item.get('revision', revision), 'evidence': item}

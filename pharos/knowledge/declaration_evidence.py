"""Bounded receipt access for an exported Lean declaration, including standalone lemmas."""
import json
from pathlib import Path

from pharos.integrations import formal
from pharos.integrations.formal_records import data_path
from .catalog import get_catalog
from .evidence import _file_page, _page, checked_id, read_evidence


def read_receipt(ctx, detail, offset, limit):
    root, graph_id, name = ctx['root'], ctx['graph_id'], ctx['name']
    locator, _, receipt, graph = formal.read_snapshot(root, graph_id, view=True)
    sha = locator['receipt_sha256']
    if ctx['revision'] is not None and ctx['revision'] != sha:
        raise ValueError('Receipt revision differs from the requested check')
    node = next((item for item in graph['nodes'] if item['name'] == name), None)
    if node is None:
        raise ValueError('Unknown declaration in the selected check: ' + name)
    source = {'path': locator['receipt_file'], 'sha256': sha, 'graph_id': graph_id, 'name': name}
    if detail == 'raw':
        # Verify the bytes read for this page in case the file changed after decoding.
        path = data_path(root, locator['receipt_file'])
        page = _file_page(path, sha, '', detail, offset, limit)
    else:
        summary = {k: node[k] for k in ('name', 'module', 'kind', 'statement', 'has_proof') if k in node}
        summary.update(check_root=graph['root'], checked_at=receipt.get('checked_at'),
                       recorded_status=receipt['status'], current_validity='not_checked')
        page = _page(json.dumps(summary, ensure_ascii=False, indent=2), offset, limit)
    return {'revision': sha, 'revision_kind': 'receipt_sha256', 'locator': source,
            'representation': 'receipt_text' if detail == 'raw' else 'declaration_summary', **page}


def get_declaration_evidence(root: Path, graph_id: str, name: str, evidence: str, *, detail, offset, limit,
                             schema_version, revision):
    checked_id(graph_id, 24, 'graph_id')
    if not name:
        raise ValueError('Select a declaration with graph_id and name')
    if revision is not None:
        checked_id(revision, 64, 'receipt revision')
    if offset and (revision is None or schema_version is None):
        raise ValueError('For another receipt page, repeat the returned revision and schema_version')
    catalog = get_catalog(schema_version)
    ctx = dict(root=root.resolve(), graph_id=graph_id, name=name, revision=revision)
    item = read_evidence(ctx, catalog, evidence, 'lean', detail, offset, limit)
    return {'schema_version': catalog.version, 'graph_id': graph_id, 'name': name,
            'revision': item.get('revision', revision), 'evidence': item}

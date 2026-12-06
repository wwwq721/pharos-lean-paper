"""Dependency catalogs must reflect checked terms and preserve evidence boundaries."""
from __future__ import annotations

import copy
import hashlib
import json

import pytest

from pharos.core import FactGraph
from pharos.gateway import server
from pharos.gateway.roles import tools_for
from pharos.integrations import formal, lean
from pharos.request import CURRENT
from pharos.integrations.tests import evidence


def export():
    data = {"schema_version": 2, "root": "Demo.main", "complete": True, 'imports': [],
            "scope": "current_source_closure_with_imported_boundary",
            "nodes": [
                {"name": "Demo.main", "kind": "theorem", "is_proposition": True,
                 "external": False, "module": "<current-source>", "statement": "Demo.Property 7"},
                {"name": "Demo.lemma", "kind": "theorem", "is_proposition": True,
                 "external": False, "module": "<current-source>", "statement": "∀ n, Demo.Property n"},
                {"name": "Demo.Property", "kind": "definition", "is_proposition": False,
                 "external": False, "module": "<current-source>", "statement": "Nat → Prop"},
                {"name": "Eq.refl", "kind": "theorem", "is_proposition": True,
                 "external": True, "module": "Init.Prelude", "statement": ""}],
            "edges": [
                {"source": "Demo.lemma", "target": "Demo.main", "kind": "proof_reference"},
                {"source": "Demo.Property", "target": "Demo.main", "kind": "type_reference"},
                {"source": "Eq.refl", "target": "Demo.lemma", "kind": "proof_reference"}]}
    for node in data['nodes']:
        node.update(has_proof=node['is_proposition'], has_value=True,
                    is_statement_definition=False, expanded_statement='True' if node['name'] == 'Demo.main' else '',
                    definition_body='fun n => True' if node['name'] == 'Demo.Property' else '')
    return data


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    source = tmp_path / "formal/Demo.lean"
    source.parent.mkdir()
    source.write_text("theorem main : True := True.intro\n", encoding="utf-8")
    config = evidence.environment(tmp_path, monkeypatch)
    environment = config[-1]
    calls = []
    def check(path, project, **kwargs):
        calls.append(kwargs)
        receipt = evidence.receipt(path, kwargs['result_file'], kwargs['theorem'], config, export())
        receipt['mode'] = kwargs['mode']
        kwargs["result_file"].parent.mkdir(parents=True, exist_ok=True)
        kwargs["result_file"].write_text(json.dumps(receipt), encoding="utf-8")
        return receipt
    monkeypatch.setattr(lean, 'check_file', check)
    from pharos import blueprint
    view={'nodes':[{'node_id':'bp/fixture','lean_candidates':[{'name':'Demo.main'}], 'proofs':[]}],
          'document_revision':'a'*64, 'problems':[]}
    monkeypatch.setattr(blueprint,'parse_document',lambda *args,**kwargs:view)
    monkeypatch.setattr(server, "_verify", evidence.correct)
    token = CURRENT.set({'data_root': tmp_path, 'author': 'tester', 'seen': set(),
                         'config': {'lean_project': str(tmp_path / 'lake')}})
    try:
        fid = server.fact_submit("Demo in prose", "Complete proof")['fact_id']
        result = server.lean_check("formal/Demo.lean", "Demo.main", fact_id=fid, correspondence="Test mapping",
                                   document="fixture", node_id="bp/fixture", paper_only=False)
        yield tmp_path, source, fid, result, environment, calls
    finally:
        CURRENT.reset(token)


def test_fresh_check_imports_exact_declarations_and_typed_edges(catalog):
    root, source, fid, result, _, calls = catalog
    assert result['status']=='verified' and not result['linked'] and calls[0]['capture_dependencies'] is True
    graph_id = result['graph_id']
    assert result['correspondence_status']=='not_reviewed'
    out = server.fact_get(graph_id=graph_id, name="Demo.main")
    assert out['verification']['level'] == 'formal'
    assert out['verification']['natural_language_correspondence'] == 'not_checked'
    assert {e['kind'] for e in out['dependencies']} == {'proof_reference', 'type_reference'}
    hits = server.fact_search('Property', kind='lean', fields=['name', 'is_proposition', 'external'])['results']
    assert {h['name'] for h in hits} == {'Demo.main', 'Demo.lemma', 'Demo.Property'}
    assert not next(h for h in hits if h['name'] == 'Demo.Property')['is_proposition']
    assert not any(h['external'] for h in hits)
    assert server.fact_get(graph_id=graph_id, name='Eq.refl')['node']['external'] is True
    assert FactGraph(root).list() == [fid]  # No bypass of prose model-review gate.


@pytest.mark.parametrize('changed', ['source', 'receipt', 'graph', 'environment', 'imported_artifact'])
def test_changed_evidence_never_keeps_lean_edges(catalog, changed):
    root, source, fid, result, environment, _ = catalog
    graph_id = result['graph_id']
    if changed == 'source':
        source.write_text('theorem main : True := by trivial\n')
    elif changed == 'receipt':
        path = root / result['receipt']['result']
        path.write_text('{}')
    elif changed == 'graph':
        path = root / 'fact_graph/lean_dependencies' / f'{graph_id}.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        data['receipt_sha256'] = '0' * 64
        path.write_text(json.dumps(data), encoding='utf-8')
    elif changed == 'environment':
        environment['lean_toolchain'] = 'new pin'
    elif changed == 'fact':
        path = FactGraph(root)._path(fid)
        path.write_text(path.read_text(encoding='utf-8').replace('Demo in prose', 'Changed prose'), encoding='utf-8')
    elif changed == 'imported_artifact':
        (root / 'lake/.lake/build/lib/lean/DemoImport.olean').write_bytes(b'changed dependency')
    else:
        FactGraph(root).revoke(fid, 'test')
    invalid = server.fact_get(graph_id=graph_id)
    assert 'error' in invalid or invalid['verification']['status'] == 'stale'
    recovered = server.fact_search('Property', kind='lean')['results']
    if changed == 'graph':
        # A corrupt derived locator cannot override its intact original receipt.
        assert {row['name'] for row in recovered} == {'Demo.main', 'Demo.lemma', 'Demo.Property'}
    else:
        assert recovered == []


def test_reads_do_not_allow_path_escape_and_all_roles_are_explicit(catalog):
    assert 'error' in server.fact_get(graph_id='../escape')
    assert 'error' in server.fact_get(graph_id='a' * 24, name='unknown')
    for role in ('reader', 'verifier', 'main', 'researcher', 'worker'):
        assert {'fact_get', 'fact_search'} <= set(tools_for(role))
    assert {'gm_add', 'fact_submit', 'fact_revoke'}.isdisjoint(tools_for('verifier'))
    assert 'fact_get' not in tools_for('unknown')


def test_export_parser_rejects_missing_duplicate_and_incomplete_exports():
    graph = export()
    line = 'PHAROS_DEPENDENCIES_V1:' + json.dumps(graph)
    data, rest = lean._dependency_output(line + '\nDemo.main : True\n', 'Demo.main')
    assert data == graph and rest == 'Demo.main : True'
    for bad in ['', line + '\n' + line]:
        with pytest.raises(ValueError): lean._dependency_output(bad, 'Demo.main')
    for key, value in [('root', 'Other'), ('complete', False), ('edges', [{'source': 'missing', 'target': 'Demo.main'}])]:
        invalid = copy.deepcopy(graph)
        invalid[key] = value
        with pytest.raises(ValueError):
            lean._dependency_output('PHAROS_DEPENDENCIES_V1:' + json.dumps(invalid), 'Demo.main')


def test_failed_export_cannot_publish_a_catalog(catalog):
    root, _, _, result, _, _ = catalog
    receipt = json.loads((root / result['receipt']['result']).read_text(encoding='utf-8'))
    receipt['status'] = 'error'
    failed = root / 'formal/receipts/failed.json'
    failed.write_text(json.dumps(receipt), encoding='utf-8')
    failed_id = formal._graph_id(hashlib.sha256(failed.read_bytes()).hexdigest())
    assert not list(formal.snapshot_records(root, wanted=failed_id))
    assert not hasattr(formal, 'store_snapshot')
    assert len(list((root / 'fact_graph/lean_dependencies').glob('*.json'))) == 1


def test_graph_pages_and_per_edge_labels_are_bounded_and_derived(catalog):
    _, _, _, result, _, _ = catalog
    gid = result['graph_id']
    first = server.fact_get(graph_id=gid, limit=1)
    second = server.fact_get(graph_id=gid, offset=1, limit=1)
    assert len(first['nodes']) == len(first['edges']) == 1
    assert first['nodes'] != second['nodes']
    assert first['page']['edges_total'] == 3
    assert first['edges'][0]['verification']['level'] == 'formal'
    assert first['edges'][0]['verification']['scope'] == 'proof_reference'
    assert 'error' in server.fact_get(graph_id=gid, limit=100000)
    assert 'error' in server.fact_get(graph_id=gid, offset=-1)

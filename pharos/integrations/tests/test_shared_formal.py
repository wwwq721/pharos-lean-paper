"""Shared declaration identity and exact historical originals; no model or Lean is run."""
from __future__ import annotations
import hashlib
import json
import time
from pathlib import Path
import pytest
from pharos.gateway import server
from pharos.integrations import formal
from pharos.integrations.tests import evidence
from pharos.request import CURRENT


def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8')


@pytest.fixture
def checked(tmp_path, monkeypatch):
    source=tmp_path/'lean/Example.lean';source.parent.mkdir()
    source.write_text('theorem Demo.main : True := True.intro\n',encoding='utf-8')
    config=evidence.environment(tmp_path,monkeypatch)
    nodes=[{'name':name,'module':'<current-source>','external':False,'kind':'theorem',
            'statement':'True','is_proposition':True,'has_proof':True} for name in ('Demo.main','Demo.helper')]
    graph={'root':'Demo.main','complete':True,'scope':'test','nodes':nodes,
           'edges':[{'source':'Demo.helper','target':'Demo.main','kind':'proof_reference'}]}
    path=tmp_path/'formal/receipts/old.json'
    receipt=evidence.receipt(source,path,'Demo.main',config,graph);save(path,receipt)
    gid=formal._graph_id(evidence.digest(path))
    token=CURRENT.set({'data_root':tmp_path,'author':'fixture','seen':set(),'config':{'lean_project':str(tmp_path/'lake')}})
    try:
        yield tmp_path,source,path,gid,receipt
    finally:
        CURRENT.reset(token)


def test_existing_receipt_rebuilds_locator_and_reads_helper_without_fact(checked,monkeypatch):
    root,_,path,gid,receipt=checked
    locator,original,loaded,graph=formal.read_snapshot(root,gid)
    assert loaded==receipt and not (root/'fact_graph/lean_dependencies'/f'{gid}.json').exists()
    def forbidden(*args,**kwargs):
        pytest.fail('Raw receipt read must not perform a full environment or Chinese fact validation')
    monkeypatch.setattr(formal.lean_evidence,'validate',forbidden)
    first=server.fact_evidence(graph_id=gid,name='Demo.helper',evidence='lean_receipt',detail='raw',limit=13)
    second=server.fact_evidence(graph_id=gid,name='Demo.helper',evidence='lean_receipt',detail='raw',limit=13,offset=13,
                                revision=first['revision'],schema_version=first['schema_version'])
    assert first['evidence']['text']+second['evidence']['text']==path.read_text(encoding='utf-8')[:26]
    assert server.fact_evidence(graph_id=gid,name='Demo.helper',evidence='lean_receipt',revision='0'*64)['evidence']['status']=='unavailable'


def test_source_and_receipt_drift_cannot_resurrect_proof(checked):
    root,source,path,gid,_=checked
    assert formal.snapshot_get(root,gid,'Demo.helper')['verification']['status']=='verified'
    source.write_text('changed source',encoding='utf-8')
    assert formal.snapshot_get(root,gid,'Demo.helper')['verification']['status']=='stale'
    path.write_text('{}',encoding='utf-8')
    with pytest.raises(ValueError):formal.read_snapshot(root,gid)



def test_reused_context_cannot_hide_source_drift(checked):
    root,source,_,gid,_=checked
    context=CURRENT.get();context['readonly_evidence_cache']={}
    assert formal.snapshot_get(root,gid,'Demo.main')['verification']['status']=='verified'
    source.write_text('different source',encoding='utf-8')
    assert formal.snapshot_get(root,gid,'Demo.main')['verification']['status']=='stale'


def test_revoked_chinese_fact_does_not_destroy_lean_original(checked):
    from pharos.core import FactGraph
    root,_,_,gid,_=checked
    facts=FactGraph(root);fid=facts.add(author='fixture',statement='Independent prose',proof='Fixture proof')
    facts.revoke(fid,'Fixture withdrawal')
    assert formal.snapshot_get(root,gid,'Demo.main')['verification']['status']=='verified'


def test_retired_single_root_writer_cannot_create_association(checked):
    root,_,_,_,_=checked
    assert not hasattr(formal,'store_snapshot')
    assert formal.review_link(root,fact_id='0'*16,author='fixture',reviewer=lambda *a:{})['status']=='unavailable'
    assert not (root/'fact_graph/verification').exists()


def test_same_owned_version_prefers_valid_check_over_newer_stale_consumer(tmp_path, monkeypatch):
    """Two actual file inventories share an unchanged defining-module binding."""
    config = evidence.environment(tmp_path, monkeypatch)
    project, binary, library, stable, _ = config
    defining_source = project / 'DemoImport.lean'
    defining_source.write_text('theorem Demo.shared : True := True.intro\n', encoding='utf-8')
    unrelated = library / 'ConsumerOnly.olean'
    unrelated.write_bytes(b'initial unrelated compiled input')
    snapshots = []
    for label, checked_at in [('RootA', '2026-11-01T00:00:00Z'), ('RootB', '2026-11-02T00:00:00Z')]:
        source = tmp_path / 'lean' / (label + '.lean')
        source.parent.mkdir(exist_ok=True)
        source.write_text('import DemoImport\n' + ('import ConsumerOnly\n' if label == 'RootB' else ''), encoding='utf-8')
        shared = {'name': 'Demo.shared', 'module': 'DemoImport', 'external': False,
                  'kind': 'theorem', 'statement': 'True', 'is_proposition': True, 'has_proof': True}
        root_name = 'Demo.shared' if label == 'RootA' else 'Consumer.root'
        nodes = [shared]
        edges = []
        if label == 'RootB':
            nodes.append({'name': root_name, 'module': '<current-source>', 'external': False,
                          'kind': 'theorem', 'statement': 'True', 'is_proposition': True, 'has_proof': True})
            edges.append({'source': 'Demo.shared', 'target': root_name, 'kind': 'proof_reference'})
        graph = {'root': root_name, 'complete': True, 'scope': 'test', 'nodes': nodes, 'edges': edges}
        receipt_path = tmp_path / 'formal/receipts' / (label + '.json')
        receipt = evidence.receipt(source, receipt_path, root_name, config, graph)
        imports = receipt['dependencies']['imports']
        if label == 'RootB':
            imports.append({'module': 'ConsumerOnly', 'path': str(unrelated)})
            receipt['dependency_manifest'] = formal.lean_evidence.capture(
                imports, [str(library)], binary, time.time_ns() + 1_000_000_000)
        receipt['owned_build'] = {'schema_version': 1, 'modules': [{
            'module': 'DemoImport', 'input_fingerprint': evidence.digest(defining_source),
            'artifacts': [{'path': str(stable), 'sha256': evidence.digest(stable)}]}]}
        receipt['checked_at'] = checked_at
        save(receipt_path, receipt)
        snapshots.append({'graph_id':formal._graph_id(evidence.digest(receipt_path))})
    unrelated.write_bytes(b'changed unrelated input of newer RootB')
    entries = formal.declaration_entries(tmp_path, module='DemoImport', name='Demo.shared')
    assert len(entries) == 1
    entry = entries[0]
    assert entry['graph_id'] == snapshots[0]['graph_id']
    assert entry['verification']['status'] == 'verified' and entry['checked_at'] == '2026-11-01T00:00:00Z'
    assert entry['source'] == 'lean\\RootA.lean' or entry['source'] == 'lean/RootA.lean'
    assert len(entry['checks']) == 2
    assert {check['verification']['status'] for check in entry['checks']} == {'verified', 'stale'}
    exact = formal.declaration_get(tmp_path, 'DemoImport', 'Demo.shared', entry['revision'])
    assert exact['verification']['status'] == 'verified' and exact['graph_id'] == snapshots[0]['graph_id']
    assert len(exact['checks']) == 2
    newer_snapshot = formal.snapshot_get(tmp_path, snapshots[1]['graph_id'], 'Demo.shared')
    assert newer_snapshot['verification']['status'] == 'stale'


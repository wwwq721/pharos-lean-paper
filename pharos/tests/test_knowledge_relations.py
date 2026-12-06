"""Pinned, read-only evidence fixtures. The fixture review/receipt are not mathematical checks."""
import hashlib
import json
import shutil

import pytest

from pharos.core import FactGraph
from pharos.core.factgraph import fact_content_digest
from pharos.integrations import formal
from pharos.integrations.formal_records import review_bindings
from pharos.tests.test_blueprint_knowledge import group_fixture, reviewed
from pharos.knowledge.groups import read_group_record
from pharos.knowledge import catalog
from pharos.knowledge.__main__ import publish as publish_schema
from pharos.knowledge.relations import get_fact_evidence, get_relation, list_relations
from pharos.tasks import TaskStore, digest


def write_json(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def bound(tmp_path):
    graph = FactGraph(tmp_path)
    fact_id = graph.add(author='fixture', statement='Fixture statement', proof='文字😀证明\n\n第二段')
    source = tmp_path / 'lean' / 'Demo.lean'
    source.parent.mkdir()
    source.write_text('theorem demo : True := True.intro\n', encoding='utf-8')
    receipt = tmp_path / 'formal' / 'receipts' / 'fixture.json'
    checked = {'theorem': 'demo', 'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
               'checked_at': 'fixture', 'status': 'verified', 'axioms': [], 'lean_version': 'fixture compiler',
               'declaration': 'demo : True'}
    record = {'schema_version': 2, 'fact_id': fact_id, 'source': 'lean/Demo.lean', **checked,
              'fact_content_sha256': fact_content_digest(graph.get_raw(fact_id)),
              'receipt_sha256': write_json(receipt, {**checked, 'source': str(source), 'result': str(receipt)}),
              'receipt_file': 'formal/receipts/fixture.json'}
    def publish(name, verdict, summary, *, different_binding=False):
        report = {'schema_version': 1, 'method': 'model_correspondence_review', 'bindings': review_bindings(record),
                  'coverage': 'exact', 'request': {'statement': 'fixture'},
                  'response': {'verdict': verdict, 'verification_report': {'summary': summary}}}
        if different_binding:
            report['bindings']['receipt_sha256'] = '0' * 64
        filename = f'formal/correspondence/{name}.json'
        updated = {**record, 'correspondence': {'method': 'model_correspondence_review', 'coverage': 'exact',
                    'review_file': filename, 'review_sha256': write_json(tmp_path / filename, report)}}
        graph.set_verification(fact_id, updated, record['fact_content_sha256'])
        return updated
    return fact_id, record, publish


def test_correspondence_pins_three_versions_and_reads_only_chosen_review(tmp_path, monkeypatch):
    fid, record = group_fixture(tmp_path, monkeypatch)
    revision = reviewed(tmp_path, record, True)
    relation_id = f"3/lean_correspondence/{record['group_id']}/{revision}"
    row = get_relation(tmp_path, relation_id, labels=['exact'])
    assert row['labels']['exact'] and len(row['targets']) == 2 and 'target' not in row
    reviewed(tmp_path, record, False)
    assert get_relation(tmp_path, relation_id, labels=['exact']) == row
    evidence = get_relation(tmp_path, relation_id, evidence='correspondence_review', detail='raw')['evidence']
    assert evidence['revision'] == revision and json.loads(evidence['text'])['group_id'] == record['group_id']


def test_tampered_or_wrongly_bound_review_is_unavailable(tmp_path, monkeypatch):
    fid, record = group_fixture(tmp_path, monkeypatch)
    revision = reviewed(tmp_path, record, True)
    selected = read_group_record(tmp_path, record['group_id'], revision)
    path = tmp_path / selected['correspondence']['review_file']
    path.write_bytes(path.read_bytes() + b' ')
    with pytest.raises(ValueError, match='Evidence bytes changed'):
        get_relation(tmp_path, f"3/lean_correspondence/{record['group_id']}/{revision}")
    assert get_fact_evidence(tmp_path, fid, 'correspondence_review')['evidence']['status'] == 'unavailable'


def test_frozen_source_and_receipt_are_separately_pageable(tmp_path, monkeypatch):
    fid, record = group_fixture(tmp_path, monkeypatch)
    revision = reviewed(tmp_path, record, True)
    source = get_fact_evidence(tmp_path, fid, 'lean_source', detail='raw', revision=revision, limit=16000)
    bundle = json.loads(source['evidence']['text'])
    assert {x['path'] for x in bundle['files']} == {m['source'] for m in record['members']}
    assert all(x['text'] == (tmp_path / x['path']).read_bytes().decode('utf-8') for x in bundle['files'])

    summary = get_fact_evidence(tmp_path, fid, 'lean_receipt', revision=revision)['evidence']
    options = {'revision': revision, 'schema_version': '3', 'detail': 'raw'}
    selection = get_fact_evidence(tmp_path, fid, 'lean_receipt', offset=20, **options)['evidence']
    assert selection['status'] == 'selection_required' and selection['restart_offset'] == 0
    assert {x['path'] for x in summary['files']} == {m['receipt_file'] for m in record['members']}
    for row in summary['files']:
        original = (tmp_path / row['path']).read_bytes().decode('utf-8')
        opts = {**options, 'artifact_sha256': row['sha256']}
        first = get_fact_evidence(tmp_path, fid, 'lean_receipt', limit=20, **opts)['evidence']
        rest = get_fact_evidence(tmp_path, fid, 'lean_receipt', offset=first['next_offset'], limit=16000, **opts)['evidence']
        assert first['representation'] == 'receipt_text' and first['locator']['sha256'] == row['sha256']
        assert first['text'] + rest['text'] == original and rest['next_offset'] is None
        alias = f"3/lean_correspondence/{record['group_id']}/{revision}"
        via_relation = get_relation(tmp_path, alias, evidence='lean_receipt', detail='raw',
                                    artifact_sha256=row['sha256'], limit=20)
        assert via_relation['evidence'] == first


def test_evidence_summary_uses_selected_original_not_untrusted_group_fields(tmp_path, monkeypatch):
    fid, record = group_fixture(tmp_path, monkeypatch)
    record['checked_at'] = 'forged-date'
    revision = reviewed(tmp_path, record, True)
    summary = get_fact_evidence(tmp_path, fid, 'lean_receipt', revision=revision)['evidence']
    assert summary['status'] == 'available' and 'forged-date' not in summary['text']
    raw = get_fact_evidence(tmp_path, fid, 'lean_receipt', detail='raw', revision=revision,
                            artifact_sha256=summary['files'][0]['sha256'])['evidence']
    assert 'original-date' in raw['text'] and 'forged-date' not in raw['text']


def test_written_proof_pages_pin_math_and_survive_bibliography_correction(tmp_path, bound):
    fid, _, _ = bound
    version = get_fact_evidence(tmp_path, fid, 'written_proof', detail='raw', limit=3)
    assert version['evidence']['text'] == '文字😀'
    graph = FactGraph(tmp_path)
    graph.set_external_refs(fid, [{'key': 'clarification'}])
    rest = get_fact_evidence(tmp_path, fid, 'written_proof', detail='raw', offset=3,
                             schema_version=version['schema_version'], revision=version['revision'])
    assert rest['evidence']['text'] == '证明\n\n第二段'
    path = tmp_path / version['evidence']['locator']['path']
    path.write_text(path.read_text(encoding='utf-8').replace('第二段', '改动'), encoding='utf-8')
    assert get_fact_evidence(tmp_path, fid, 'written_proof', revision=version['revision'])['evidence']['status'] == 'unavailable'


def test_predecessor_direction_and_single_record_read(tmp_path, monkeypatch):
    graph = FactGraph(tmp_path)
    cited = graph.add(author='f', statement='Cited', proof='p')
    citing = graph.add(author='f', statement='Citing', proof='q', predecessors=[cited])
    incoming = list_relations(tmp_path, cited, 'declared_predecessor', filters={'declared_dependency': True})
    outgoing = list_relations(tmp_path, citing, 'declared_predecessor', labels=['declared_dependency'])
    a, b = incoming['results'][0], outgoing['results'][0]
    assert a['relation_id'] == b['relation_id'] and b['labels'] == {'declared_dependency': True}
    assert a['source']['fact_id'] == citing and a['target']['fact_id'] == cited and 'labels' not in a
    monkeypatch.setattr(FactGraph, 'list', lambda _: pytest.fail('single edge scanned all facts'))
    monkeypatch.setattr(TaskStore, 'get', lambda *_: pytest.fail('unrelated task read'))
    item = get_relation(tmp_path, a['relation_id'], evidence='predecessor_record')['evidence']
    assert item['text'] == cited and citing in item['locator']['path'] and item['locator']['index'] == 0
    source = tmp_path / item['locator']['path']
    source.write_text(source.read_text(encoding='utf-8').replace('Citing', 'Changed'), encoding='utf-8')
    with pytest.raises(ValueError, match='revision is unavailable'):
        get_relation(tmp_path, a['relation_id'])


def test_task_reads_frozen_item_ignores_reviews_and_is_independent_of_current_text(tmp_path, monkeypatch):
    graph, store = FactGraph(tmp_path), TaskStore(tmp_path)
    fid = graph.add(author='f', statement='First', proof='p')
    raw = graph.get_raw(fid)
    material = {'path': f'fact_graph\\facts\\{fid}.md', 'sha256': digest(raw), 'text': raw}
    def create(kind, items):
        return store.create({'kind': kind, 'materials': items}, creator={'author': 'fixture'})
    task = create('research', [{'text': 'unrelated'}, material, material])
    create('review', [material])
    create('paper', [{'path': f'notes/facts/{fid}.md'}])
    row = list_relations(tmp_path, fid, 'task_input', labels=['explicit_input'], limit=1)
    assert len(row['results']) == 1 and row['next_offset'] == 1
    second = list_relations(tmp_path, fid, 'task_input', offset=1, limit=1)['results'][0]
    assert row['results'][0]['relation_id'] != second['relation_id']
    assert second['source']['task_id'] == task['task_id'] and second['target']['material_text_sha256'] == digest(raw)
    assert row['results'][0]['labels'] == {'explicit_input': True} and 'labels' not in second
    with pytest.raises(ValueError, match='does not apply'):
        list_relations(tmp_path, fid, 'task_input', labels=['exact'])
    path = tmp_path / 'fact_graph/facts' / (fid + '.md')
    path.write_text('current contents changed', encoding='utf-8')
    monkeypatch.setattr(FactGraph, 'list', lambda _: pytest.fail('single task relation scanned all facts'))
    item = get_relation(tmp_path, second['relation_id'], evidence='task_material', detail='raw')['evidence']
    assert json.loads(item['text']) == material and item['locator']['pointer'] == '/input/materials/2'
    task['input']['materials'][2] = {'text': 'changed'}
    store.save(task)
    with pytest.raises(ValueError, match='Frozen task input'):
        get_relation(tmp_path, second['relation_id'])


def test_a_definition_can_select_a_relation_subset_and_one_bound_review_field(tmp_path, monkeypatch):
    directory = tmp_path / 'definitions'
    shutil.copytree(catalog.DEFINITIONS, directory)
    monkeypatch.setattr(catalog, 'DEFINITIONS', directory)
    current = catalog.get_catalog()
    doc = {'version':'group_review_field', 'extends':current.version,
           'relations': {'full_group': {**current.relations['lean_correspondence'], 'where':{'exact':True}}},
           'evidence': {'verdict': {'name':'Bound verdict', 'meaning':'One field in the immutable whole-group review',
               'provider':'correspondence_review', 'targets':['lean_correspondence'], 'pointer':'/response/verdict'}}}
    (directory / 'group_review_field.json').write_text(json.dumps(doc), encoding='utf-8')
    publish_schema(directory, 'group_review_field')
    fid, record = group_fixture(tmp_path / 'data', monkeypatch)
    reviewed(tmp_path / 'data', record, True)
    row = list_relations(tmp_path / 'data', fid, 'full_group')['results'][0]
    result = get_relation(tmp_path / 'data', row['relation_id'], evidence='verdict')['evidence']
    assert result['text'] == '"correct"'

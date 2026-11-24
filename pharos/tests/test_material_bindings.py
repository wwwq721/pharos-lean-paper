"""Use isolated original files and labelled stub reports to exercise the public service."""
import hashlib
import json
from pathlib import Path

import pytest

from pharos.core import FactGraph
from pharos.core.fact_files import fact_content_digest
from pharos.service import ResearchService
from pharos.tasks import TaskStore, digest
from pharos.tests.test_service import call, report, source, submission
from pharos.verify import policy


def test_inline_text_accepts_its_exact_fingerprint_and_rechecks_old_tasks(tmp_path):
    service, store = ResearchService(tmp_path), TaskStore(tmp_path)
    text = '附带正文\r\n保持原样'
    valid = {'text': text, 'sha256': digest(text)}
    good = call(service, 'task_create', {'goal': '读原件', 'materials': [valid, {'text': text}]})
    assert good['input']['materials'] == [valid, {'text': text}]
    bad = {'text': text, 'sha256': digest(text.replace('\r\n', '\n'))}
    with pytest.raises(ValueError, match='fingerprint'):
        call(service, 'task_create', {'goal': '不应创建', 'materials': [bad]})
    assert len(store.list()) == 1
    old = store.create({**good['input'], 'materials': [bad]}, creator=good['creator'])
    with pytest.raises(ValueError, match='fingerprint'):
        call(service, 'task_start', {'task_id': old['task_id'], 'provenance': source()})
    assert store.get(old['task_id'])['status'] == 'pending'


def test_same_original_once_for_read_material_and_predecessor(tmp_path, monkeypatch):
    service, graph = ResearchService(tmp_path), FactGraph(tmp_path)
    a, b = [graph.add(author='fixture', statement=name, proof='原证明') for name in ('命题甲', '命题乙')]
    raw = graph.get_raw(a)
    path = graph.files.fact_path(a)
    original = Path.open
    reads = []
    def counted(file, *args, **kwargs):
        if file == path:
            reads.append(file)
        return original(file, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', counted)
    assert call(service, 'fact_get', {'fact_id': a, 'fields': ['statement', 'fact_id']}) == {'statement': '命题甲', 'fact_id': a}
    assert len(reads) == 1
    reads.clear()
    task = call(service, 'task_create', {'goal': 'read', 'materials': [{'fact_id': a}]})
    item, = task['input']['materials']
    assert len(reads) == 1 and (item['text'], item['sha256'], item['revision']) == (raw, digest(raw), fact_content_digest(raw))
    reads.clear()
    review = call(service, 'fact_submit', {**submission(), 'predecessors': [a]})['task']
    assert len(reads) == 1 and review['input']['materials'][1] == item
    copy = tmp_path / 'ordinary.md'
    copy.write_text(raw, encoding='utf-8')
    for wrong in (graph.files.fact_path(b), copy):
        with pytest.raises(ValueError, match='conflict'):
            call(service, 'task_create', {'goal': 'wrong', 'materials': [{'fact_id': a, 'path': str(wrong)}]})
    with pytest.raises(ValueError, match='fingerprint'):
        call(service, 'task_create', {'goal': 'wrong digest', 'materials': [{'fact_id': a, 'sha256': '0' * 64}]})
    with pytest.raises(ValueError, match='Material path'):
        call(service, 'task_create', {'goal': 'empty path', 'materials': [{'fact_id': a, 'path': ''}]})
    note = call(service, 'task_create', {'goal': 'ordinary attachment', 'materials': [{'path': copy.name}]})
    assert 'fact_id' not in note['input']['materials'][0]
    assert len(TaskStore(tmp_path).list()) == 3


def test_historical_revision_needs_its_original_and_cannot_replace_current_input(tmp_path):
    service, graph = ResearchService(tmp_path), FactGraph(tmp_path)
    fid = graph.add(author='fixture', statement='原命题', proof='原证明')
    path = graph.files.fact_path(fid)
    data, raw = path.read_bytes(), graph.get_raw(fid)
    revision = fact_content_digest(raw)
    archive = graph.files.archived_materials / (hashlib.sha256(data).hexdigest() + '.md')
    archive.parent.mkdir(parents=True)
    archive.write_bytes(data)
    path.write_text(raw.replace('原证明', '新证明'), encoding='utf-8')
    pinned = {'fact_id': fid, 'revision': revision}
    assert call(service, 'fact_get', {**pinned, 'fields': ['proof']}) == {'proof': '原证明'}
    assert 'error' in call(service, 'fact_get', {**pinned, 'labels': ['proved']})
    assert call(service, 'fact_evidence', {**pinned, 'evidence': 'written_proof'})['evidence']['text'] == '原证明'
    for material in (pinned, {**pinned, 'path': str(archive)}):
        task = call(service, 'task_create', {'goal': 'old original', 'materials': [material]})
        assert task['input']['materials'][0]['text'] == raw
    with pytest.raises(ValueError, match='selected revision'):
        call(service, 'task_create', {'goal': 'wrong version', 'materials': [{**pinned, 'path': str(path)}]})
    archive.unlink()
    missing = call(service, 'fact_evidence', {**pinned, 'evidence': 'written_proof'})['evidence']
    assert missing['status'] == 'unavailable' and '无法确认' in missing['reason']
    assert '无法确认' in call(service, 'fact_get', {**pinned, 'fields': ['statement']})['error']


@pytest.mark.parametrize('damage', ['add_after_freeze', 'wrong_material_hash', 'wrong_fact', 'wrong_revision',
                                    'conflicting_revision', 'wrong_task_id'])
def test_input_overview_list_and_detail_agree(tmp_path, damage):
    service, graph, store = ResearchService(tmp_path), FactGraph(tmp_path), TaskStore(tmp_path)
    a, b = [graph.add(author='fixture', statement=name, proof='proof') for name in ('A', 'B')]
    good = call(service, 'task_create', {'goal': 'original', 'materials': [{'fact_id': a}]})
    material = good['input']['materials'][0].copy()
    bad = call(service, 'task_create', {'goal': 'empty', 'materials': []})
    if damage == 'wrong_material_hash':
        material['sha256'] = 'f' * 64
    if damage == 'wrong_fact':
        material['path'] = str(graph.files.fact_path(b).relative_to(tmp_path))
    if damage == 'wrong_revision':
        material['revision'] = 'f' * 64
    if damage == 'conflicting_revision':
        material['fact_content_sha256'] = 'f' * 64
    bad['input']['materials'].append(material)
    if damage != 'add_after_freeze':
        bad['input_sha256'] = digest(bad['input'])
    store.save(bad)
    if damage == 'wrong_task_id':
        (store.path(bad['task_id']) / 'task.json').write_text(json.dumps({**bad, 'task_id': good['task_id']}), encoding='utf-8')
    usage = call(service, 'fact_get', {'fact_id': a, 'fields': ['usage']})['usage']
    links = call(service, 'relation_list', {'fact_id': a, 'relation_type': 'task_input'})
    assert [row['task_id'] for row in usage['tasks']] == [good['task_id']]
    edge, = links['results']
    assert edge['source']['task_id'] == good['task_id'] and edge['target']['fact_content_sha256'] == good['input']['materials'][0]['revision']
    assert usage['unavailable'] == links['unavailable'] and links['unavailable'][0]['task_id'] == bad['task_id']
    if damage == 'add_after_freeze':
        assert 'revision' in links['unavailable'][0]['reason']
    selected = f"{links['schema_version']}/task_input/{bad['task_id']}/{bad['input_sha256']}/0"
    assert 'error' in call(service, 'relation_get', {'relation_id': selected})
    evidence = call(service, 'relation_get', {'relation_id': edge['relation_id'], 'evidence': 'task_material', 'detail': 'raw'})
    assert json.loads(evidence['evidence']['text']) == good['input']['materials'][0]


def test_independent_reviewer_must_account_for_each_selected_predecessor(tmp_path):
    service, graph = ResearchService(tmp_path), FactGraph(tmp_path)
    fid = graph.add(author='fixture', statement='A triangle has three sides.', proof='Fixture for an irrelevant citation.')
    pending = call(service, 'fact_submit', {**submission(), 'predecessors': [fid]})['task']
    tid = pending['task_id']
    call(service, 'task_start', {'task_id': tid, 'provenance': source()})
    response = report()
    with pytest.raises(ValueError, match='cited predecessor'):
        call(service, 'review_complete', {'task_id': tid, 'report': response, 'provenance': source(result=response)})
    response['verification_report']['reference_checks'] = [{'fact_id': fid, 'revision': '0' * 64, 'application': 'different version'}]
    with pytest.raises(ValueError, match='exact cited'):
        call(service, 'review_complete', {'task_id': tid, 'report': response, 'provenance': source(result=response)})
    wrong = report('wrong', gaps=[{'location': 'addition step', 'issue': 'Triangle lemma supplies no addition identity.'}])
    wrong['repair_hints'] = 'Use the recursive definition of addition.'
    rejected = call(service, 'review_complete', {'task_id': tid, 'report': wrong, 'provenance': source(result=wrong)})
    assert rejected['accepted'] is False and graph.list() == [fid]


def test_migrated_absolute_original_and_similarly_named_attachment_remain_distinct(tmp_path):
    service, graph, store = ResearchService(tmp_path), FactGraph(tmp_path), TaskStore(tmp_path)
    fid = graph.add(author='fixture', statement='原陈述', proof='原证明')
    fact = graph.files.fact_path(fid)
    relative = fact.relative_to(tmp_path)
    origin = tmp_path / 'retired-location'
    note = tmp_path / 'notes' / relative
    note.parent.mkdir(parents=True)
    note.write_text('普通附件', encoding='utf-8')
    items, rows = [], []
    for index, current in enumerate([fact, note]):
        old_path = str(origin / current.relative_to(tmp_path))
        text_hash = digest(current.read_text(encoding='utf-8'))
        items.append({'path': old_path, 'sha256': text_hash})
        rows.append({'index': index, 'original_path': old_path, 'sha256': text_hash,
                     'status': 'available', 'path': str(current.relative_to(tmp_path)),
                     'raw_sha256': hashlib.sha256(current.read_bytes()).hexdigest()})
    task = store.create({'kind': 'research', 'executor': 'host_agent', 'materials': items}, creator={'author': 'fixture'})
    (store.path(task['task_id']) / 'material-locations.json').write_text(json.dumps({
        'schema_version': 1, 'input_sha256': task['input_sha256'], 'origin_root': str(origin),
        'input_materials': rows, 'applied_materials': []}), encoding='utf-8')
    usage = call(service, 'fact_get', {'fact_id': fid, 'fields': ['usage']})['usage']
    assert usage['tasks'][0]['references'] == [{'fact_id': fid}]
    edge, = call(service, 'relation_list', {'fact_id': fid, 'relation_type': 'task_input'})['results']
    assert edge['source']['material_index'] == 0
    assert call(service, 'relation_get', {'relation_id': edge['relation_id']})['target'] == edge['target']
    continued = call(service, 'task_continue', {'task_id': task['task_id'], 'message': 'continue'})
    first, second = continued['input']['materials']
    assert first['fact_id'] == fid and second['text'] == '普通附件' and 'fact_id' not in second


@pytest.mark.parametrize('change', ['revoked', 'modified', 'policy', 'report'])
def test_completed_report_is_rechecked_at_approval(tmp_path, change):
    service, graph, store = ResearchService(tmp_path), FactGraph(tmp_path), TaskStore(tmp_path)
    fid = graph.add(author='fixture', statement='The zero clause for addition.', proof='Stub.')
    pending = call(service, 'fact_submit', {**submission(), 'predecessors': [fid]})['task']
    tid = pending['task_id']
    call(service, 'task_start', {'task_id': tid, 'provenance': source()})
    response = report()
    response['verification_report']['reference_checks'] = [{'fact_id': fid, 'revision': pending['input']['materials'][1]['revision'],
        'application': 'The stub cites the zero clause in the recursive step.'}]
    complete = call(service, 'task_result', {'task_id': tid, 'result': response, 'provenance': source(result=response)})
    if change == 'revoked':
        graph.revoke(fid, 'test withdrawal')
    elif change == 'modified':
        graph.set_external_refs(fid, [{'key': 'metadata changed since review'}])
    elif change == 'policy':
        (tmp_path / pending['input']['materials'][0]['path']).unlink()
    else:
        complete['result']['verification_report']['summary'] = 'Changed after the reviewer returned.'
        store.save(complete)
    with pytest.raises(ValueError):
        call(service, 'review_complete', {'task_id': tid})
    assert not store.get(tid).get('application') and set(graph.list()) <= {fid}


def test_missing_required_guide_and_incomplete_frozen_policy_cannot_approve(tmp_path, monkeypatch):
    service = ResearchService(tmp_path)
    pending = call(service, 'fact_submit', submission())['task']
    item = pending['input']['materials'][0]
    bundle = json.loads(item['text'])
    assert [row['path'] for row in bundle['files']] == list(policy.REQUIRED)
    assert all(name in pending['input']['goal'] for name in policy.REQUIRED)
    bundle['files'].pop()
    with pytest.raises(ValueError, match='incomplete'):
        policy.validate_policy(json.dumps(bundle), 'tasks/policies/' + digest(bundle) + '.json')
    (tmp_path / item['path']).write_text(json.dumps(bundle), encoding='utf-8')
    assert call(service, 'fact_submit', submission())['accepted'] is False
    monkeypatch.setattr(policy, 'ASSETS', tmp_path / 'absent-guides')
    result = call(service, 'fact_submit', submission())
    assert result['accepted'] is False and 'guidance unavailable' in result['error']
    assert not FactGraph(tmp_path).list()


def test_completed_reference_checks_can_approve_the_reviewed_version(tmp_path):
    service, graph = ResearchService(tmp_path), FactGraph(tmp_path)
    fid = graph.add(author='fixture', statement='Zero clause of addition', proof='Stub')
    task = call(service, 'fact_submit', {**submission(), 'predecessors': [fid]})['task']
    tid = task['task_id']
    call(service, 'task_start', {'task_id': tid, 'provenance': source()})
    response = report()
    response['verification_report']['reference_checks'] = [{'fact_id': fid, 'revision': task['input']['materials'][1]['revision'],
        'application': 'In the zero case the cited clause supplies n + 0 = n for arbitrary n (fixture).'}]
    result = call(service, 'review_complete', {'task_id': tid, 'report': response, 'provenance': source(result=response)})
    assert result['accepted'] and graph.predecessors(result['fact_id']) == [fid]
    assert call(service, 'review_complete', {'task_id': tid}) == result

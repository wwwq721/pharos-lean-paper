"""Global storage and immutable historical inputs; no real model judgments."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json

import pytest

from pharos.core import FactGraph
from pharos.integrations import lean_environment
from pharos.service import ResearchService
from pharos.tasks import TaskStore, digest


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def test_new_materials_retain_text_but_changes_block_execution(tmp_path):
    service = ResearchService(tmp_path)
    saved = service.call('file_write', {'path': 'notes/input.md', 'text': 'Exact original input'})
    task = service.call('task_create', {'goal': 'Read the exact input',
                                     'materials': [{'path': 'notes/input.md'}]})
    assert task['input']['materials'][0]['text'] == 'Exact original input'
    service.call('file_write', {'path': 'notes/input.md', 'text': 'Changed input',
                               'expected_sha256': saved['sha256']})
    with pytest.raises(ValueError, match='material has changed'):
        service.call('task_start', {'task_id': task['task_id'], 'provenance': {
            'source': 'host_tool', 'harness': 'test', 'tool': 'test-agent', 'run_id': 'test-run'}})
    assert service.call('task_get', {'task_id': task['task_id']})['status'] == 'pending'


def test_lean_edits_use_the_build_lock_and_cannot_forge_artifacts(tmp_path):
    service = ResearchService(tmp_path)
    with ThreadPoolExecutor(max_workers=1) as worker, lean_environment.project_lock(tmp_path / 'lean') as acquired:
        assert acquired
        with pytest.raises(ValueError, match='busy'):
            worker.submit(service.call, 'file_write', {'path': 'lean/MyMathProject/Example.lean',
                                                       'text': 'def x := 1'}).result()
    service.call('file_write', {'path': 'lean/MyMathProject/Example.lean', 'text': 'def x := 1'})
    for path in ['lean/MyMathProject/Example.olean', 'topic/Example.lean',
                 'topic/fact_graph/facts/forged.md', 'formal/history/edited.json']:
        with pytest.raises(PermissionError):
            service.call('file_write', {'path': path, 'text': 'forged'})


def test_historical_locations_preserve_input_and_can_refreeze_a_continuation(tmp_path):
    service = ResearchService(tmp_path)
    store = TaskStore(tmp_path)
    text = 'A precise historical input'
    old_path = 'old-notes.md'
    task = store.create({'kind': 'research', 'executor': 'host_agent', 'goal': 'Old task',
                         'materials': [{'path': old_path, 'sha256': digest(text)}],
                         'limits': {'max_seconds': 180, 'max_turns': 8}}, creator={'author': 'a', 'caller': 'a'})
    task['status'] = 'completed'
    store.save(task)
    original = store.path(task['task_id']).joinpath('task.json').read_bytes()
    archive = tmp_path / 'formal/history/materials/exact.md'
    archive.parent.mkdir(parents=True)
    archive.write_text(text, encoding='utf-8')
    write_json(store.path(task['task_id']) / 'material-locations.json', {
        'schema_version': 1, 'input_sha256': task['input_sha256'],
        'input_materials': [{'index': 0, 'original_path': old_path,
                            'path': str(archive.relative_to(tmp_path)), 'sha256': digest(text),
                            'raw_sha256': hashlib.sha256(archive.read_bytes()).hexdigest(), 'status': 'available'}],
        'applied_materials': []})
    view = service.call('task_get', {'task_id': task['task_id']})
    assert view['input']['materials'][0]['path'] == old_path
    assert view['material_locations']['input_materials'][0]['status'] == 'available'
    continued = service.call('task_continue', {'task_id': task['task_id'], 'message': 'Continue using this input'})
    assert continued['input']['continuation_of'] == task['task_id']
    assert continued['input']['materials'][0]['path'] == str(archive.relative_to(tmp_path))
    assert continued['input']['materials'][0]['text'] == text
    assert store.path(task['task_id']).joinpath('task.json').read_bytes() == original


def test_historical_applied_review_cannot_approve_a_changed_current_association(tmp_path):
    service = ResearchService(tmp_path)
    graph = FactGraph(tmp_path)
    fact_id = graph.add(author='fixture', statement='A storage fixture claim', proof='Fixture proof')
    old_text = '{"schema_version": 2, "receipt_sha256": "old"}\n'
    archived = tmp_path / 'formal/history/associations/old.json'
    archived.parent.mkdir(parents=True)
    archived.write_text(old_text, encoding='utf-8')
    current = tmp_path / 'fact_graph/verification' / (fact_id + '.json')
    write_json(current, {'schema_version': 3, 'archive': {
        'association_file': str(archived.relative_to(tmp_path)),
        'association_sha256': hashlib.sha256(archived.read_bytes()).hexdigest()}})
    store = TaskStore(tmp_path)
    task = store.create({'kind': 'review', 'executor': 'host_agent', 'materials': []},
                        creator={'author': 'fixture', 'caller': 'fixture'})
    task['status'] = 'completed'
    result = {'accepted': True, 'fact_id': fact_id}
    original_path = 'fact_graph/verification/' + fact_id + '.json'
    task['application'] = {'fact_id': fact_id, 'fact_sha256': digest(graph.get_raw(fact_id)),
                           'result': result, 'materials_after': [{'path': original_path, 'sha256': digest(old_text)}]}
    store.save(task)
    write_json(store.path(task['task_id']) / 'material-locations.json', {
        'schema_version': 1, 'input_sha256': task['input_sha256'], 'input_materials': [],
        'applied_materials': [{'index': 0, 'original_path': original_path,
                              'path': str(archived.relative_to(tmp_path)), 'sha256': digest(old_text),
                              'raw_sha256': hashlib.sha256(archived.read_bytes()).hexdigest(), 'status': 'available'}]})
    assert service.call('review_complete', {'task_id': task['task_id']}) == result
    write_json(current, {'schema_version': 3, 'receipt_sha256': 'a different current proof'})
    with pytest.raises(ValueError, match='association changed'):
        service.call('review_complete', {'task_id': task['task_id']})


def test_usage_reports_explicit_references_and_excludes_review_or_search(tmp_path):
    service = ResearchService(tmp_path)
    graph = FactGraph(tmp_path)
    first = graph.add(author='fixture', statement='A shared input', proof='Fixture proof')
    dependent = graph.add(author='fixture', statement='A dependent claim', proof='Fixture proof',
                          predecessors=[first])
    task = service.call('task_create', {'goal': 'Read this precise input', 'materials': [{'fact_id': first}]})
    TaskStore(tmp_path).create({'kind': 'review', 'materials': [{'fact_id': first}]},
                              creator={'author': 'fixture', 'caller': 'fixture'})
    service.call('fact_search', {'query': 'shared'})
    usage = service.call('fact_get', {'fact_id': first, 'fields': ['usage']})['usage']
    assert usage['facts'] == [{'fact_id': dependent, 'references': {'fact_id': first},
                               'relation': 'declared_predecessor'}]
    assert [row['task_id'] for row in usage['tasks']] == [task['task_id']]
    assert usage['tasks'][0]['relation'] == 'input_reference'
    assert usage['tasks'][0]['status'] == 'pending'


def test_snapshot_usage_uses_the_selected_revision(tmp_path, monkeypatch):
    service = ResearchService(tmp_path)
    selected = service.call('task_create', {'goal': 'Use the old declaration', 'materials': [
        {'text': 'Frozen old statement', 'module': 'Shared', 'name': 'Shared.result', 'revision': 'old'}]})
    service.call('task_create', {'goal': 'Use another declaration version', 'materials': [
        {'text': 'Frozen new statement', 'module': 'Shared', 'name': 'Shared.result', 'revision': 'new'}]})
    monkeypatch.setattr(service, '_invoke', lambda *args: {'node': {
        'module': 'Shared', 'name': 'Shared.result', 'revision': 'old'}})
    result = service.call('fact_get', {'graph_id': 'a' * 24, 'name': 'Shared.result', 'fields': ['usage']})
    assert [row['task_id'] for row in result['usage']['tasks']] == [selected['task_id']]

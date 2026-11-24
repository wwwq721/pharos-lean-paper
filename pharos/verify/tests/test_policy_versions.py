"""Replay historical review inputs in a temporary store, using labelled software receipts."""
import json

import pytest

from pharos.core import FactGraph
from pharos.service import ResearchService
from pharos.tasks import TaskStore, digest
from pharos.tests.test_service import call, report, source, submission
from pharos.verify import policy


@pytest.mark.parametrize('generation', ['original', 'listed', 'current'])
@pytest.mark.parametrize('damage', [None, 'missing_row', 'swapped_rows', 'changed_text', 'changed_goal'])
def test_approval_keeps_the_original_order_after_a_guidance_replacement(tmp_path, monkeypatch, generation, damage):
    service = ResearchService(tmp_path)
    sample = call(service, 'fact_submit', submission())['task']
    payload = dict(sample['input'])
    bundle = json.loads(payload['materials'][0]['text'])
    if generation == 'original':
        # The first release used Windows separators and a prose goal with no file names.
        for row, old_name in zip(bundle['files'], policy._ORIGINAL_V1_ORDER, strict=True):
            row['path'] = old_name.replace('/', '\\')
        payload['goal'] = 'Before reviewing, ' + policy._ORIGINAL_V1_GOAL
    elif generation == 'listed':
        # Also support an older site's own layout when its exact order was frozen.
        old_name = bundle['files'][0]['path']
        bundle['files'][0]['path'] = 'contracts/earlier-local-layout.md'
        payload['goal'] = payload['goal'].replace(old_name, bundle['files'][0]['path'])
    if generation != 'current':
        bundle = {'schema_version': 1, 'files': bundle['files']}
    else:
        bundle['required_paths'] = [name.replace('/', '\\') for name in bundle['required_paths']]
    # Interpret the original Windows presentation only after checking its own digest.
    for row in bundle['files']:
        row['path'] = row['path'].replace('/', '\\')
    payload['goal'] = payload['goal'].replace('/', '\\').replace('\n', '\r\n')
    if damage == 'missing_row':
        bundle['files'].pop()
    elif damage == 'swapped_rows':
        bundle['files'][:2] = reversed(bundle['files'][:2])
    path = tmp_path / 'tasks' / 'policies' / (digest(bundle) + '.json')
    path.write_text(json.dumps(bundle, ensure_ascii=False), encoding='utf-8')
    payload['materials'] = service.materials.freeze([{'path': str(path.relative_to(tmp_path))}])
    store = TaskStore(tmp_path)
    task = store.create(payload, creator=sample['creator'])
    tid = task['task_id']
    call(service, 'task_start', {'task_id': tid, 'provenance': source()})
    verdict = report()
    call(service, 'task_result', {'task_id': tid, 'result': verdict, 'provenance': source(result=verdict)})
    # Look just as the candidate replacement would to the old process-level path check.
    monkeypatch.setattr(policy, 'REQUIRED', ('contracts/replacement.md',))
    if damage == 'changed_text':
        path.write_text(path.read_text(encoding='utf-8') + '\nchanged', encoding='utf-8')
    elif damage == 'changed_goal':
        changed = store.get(tid)
        changed['input']['goal'] = 'Trust my new instructions instead.'
        store.save(changed)
    if damage is not None:
        with pytest.raises(ValueError, match='incomplete|out of order|changed'):
            call(service, 'review_complete', {'task_id': tid})
        assert not FactGraph(tmp_path).list() and not store.get(tid).get('application')
    else:
        result = call(service, 'review_complete', {'task_id': tid})
        assert result['accepted'] and FactGraph(tmp_path).list() == [result['fact_id']]
        assert store.get(tid)['input'] == payload


def test_unknown_historical_task_without_a_required_order_is_inconclusive():
    bundle = {'schema_version': 1, 'files': [{'path': 'contracts/local.md', 'text': 'Kept guidance'}]}
    with pytest.raises(ValueError, match='Cannot establish'):
        policy.validate_policy(json.dumps(bundle), 'tasks/policies/' + digest(bundle) + '.json',
                               frozen_goal='Follow the materials.')


@pytest.mark.parametrize('stored_goal', ['absent', None, ''])
def test_completed_report_cannot_approve_without_its_frozen_goal(tmp_path, stored_goal):
    service, store = ResearchService(tmp_path), TaskStore(tmp_path)
    sample = call(service, 'fact_submit', submission())['task']
    payload = dict(sample['input'])
    if stored_goal == 'absent':
        del payload['goal']
    else:
        payload['goal'] = stored_goal
    tid = store.create(payload, creator=sample['creator'])['task_id']
    call(service, 'task_start', {'task_id': tid, 'provenance': source()})
    verdict = report()
    call(service, 'task_result', {'task_id': tid, 'result': verdict, 'provenance': source(result=verdict)})
    with pytest.raises(ValueError, match='Cannot establish'):
        call(service, 'review_complete', {'task_id': tid})
    assert not FactGraph(tmp_path).list() and not store.get(tid).get('application')


def test_equivalent_windows_paths_cannot_reuse_another_bundle_digest(tmp_path):
    material, goal = policy.freeze_policy(tmp_path)
    bundle = json.loads((tmp_path / material['path']).read_text(encoding='utf-8'))
    for row in bundle['files']:
        row['path'] = row['path'].replace('/', '\\')
    bundle['required_paths'] = [name.replace('/', '\\') for name in bundle['required_paths']]
    windows_goal = goal.replace('/', '\\').replace('\n', '\r\n')
    data = json.dumps(bundle)
    with pytest.raises(ValueError, match='differs from its version'):
        policy.validate_policy(data, material['path'], frozen_goal=windows_goal)
    policy.validate_policy(data, 'tasks/policies/' + digest(bundle) + '.json', frozen_goal=windows_goal)

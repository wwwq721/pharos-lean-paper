"""Research handoff and evidence gates; all model reports here are explicit stubs."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from pharos.core import FactGraph
from pharos.service import ResearchService
from pharos.tasks import TaskStore, digest


@pytest.fixture
def service(tmp_path):
    app = ResearchService(tmp_path / 'shared')
    return app


def call(app, name, arguments, **context):
    return app.call(name, arguments, author='author', caller='author-run', **context)


def source(run_id='review-run', result=None):
    out = {'source': 'host_tool', 'harness': 'stub-host', 'run_id': run_id, 'tool': 'stub.spawn'}
    if result is not None:
        out['receipt'] = {'run_id': run_id, 'output': result}
    return out


def report(verdict='correct', gaps=None):
    return {'verdict': verdict, 'verification_report': {
        'summary': 'Stub review used only to test software evidence gates.',
        'critical_errors': [], 'gaps': gaps or []}, 'repair_hints': ''}


def submission():
    return {'statement': 'For every natural number n, n + 0 = n.',
            'proof': 'By the recursive definition of natural number addition, adding zero leaves every number unchanged.'}


def prepare(app):
    pending = call(app, 'fact_submit', submission())
    assert pending['status'] == 'review_pending' and pending['accepted'] is False
    return pending['task_id']


def test_native_handoff_is_asynchronous_and_bound(service):
    task_id = prepare(service)
    assert not FactGraph(service.root).list()
    with pytest.raises(ValueError, match='role label'):
        call(service, 'task_start', {'task_id': task_id, 'provenance': {'role': 'reviewer'}})
    with pytest.raises(ValueError, match='authoring run'):
        call(service, 'task_start', {'task_id': task_id, 'provenance': source('author-run')})
    call(service, 'task_start', {'task_id': task_id, 'provenance': source()})
    actual = report()
    with pytest.raises(ValueError, match='receipt'):
        call(service, 'review_complete', {'task_id': task_id, 'report': actual, 'provenance': source()})
    result = call(service, 'review_complete', {'task_id': task_id, 'report': actual,
                                               'provenance': source(result=actual)})
    assert result['accepted'] is True
    fact = call(service, 'fact_get', {'fact_id': result['fact_id'], 'with_proof': True,
                                      'fields': ['statement', 'proof', 'verification']})
    assert fact['statement'] == submission()['statement']
    assert fact['verification']['level'] == 'model_review'
    assert call(service, 'review_complete', {'task_id': task_id}) == result
    assert len(FactGraph(service.root).list()) == 1


def test_correct_report_with_gap_cannot_promote(service):
    task_id = prepare(service)
    call(service, 'task_start', {'task_id': task_id, 'provenance': source()})
    actual = report(gaps=[{'location': 'step 2', 'issue': 'Missing justification'}])
    with pytest.raises(ValueError, match='unresolved'):
        call(service, 'review_complete', {'task_id': task_id, 'report': actual,
                                           'provenance': source(result=actual)})
    assert not FactGraph(service.root).list()


def test_general_result_is_not_a_verified_fact(service):
    task = call(service, 'task_create', {'goal': 'Explore a possible lemma'})
    call(service, 'task_start', {'task_id': task['task_id'], 'provenance': source()})
    actual = {'proof': 'I claim the result is proved', 'status': 'pass'}
    call(service, 'task_result', {'task_id': task['task_id'], 'result': actual,
                                  'provenance': source(result=actual)})
    assert not FactGraph(service.root).list()
    with pytest.raises(ValueError, match='not a review'):
        call(service, 'review_complete', {'task_id': task['task_id']})


def test_cancel_late_result_cannot_approve(service):
    task_id = prepare(service)
    call(service, 'task_start', {'task_id': task_id, 'provenance': source()})
    call(service, 'task_cancel', {'task_id': task_id})
    actual = report()
    task = call(service, 'task_result', {'task_id': task_id, 'result': actual,
                                         'provenance': source(result=actual)})
    assert task['status'] == 'cancel_requested'
    with pytest.raises(ValueError):
        call(service, 'review_complete', {'task_id': task_id})
    stopped = {'stopped': True}
    task = call(service, 'task_result', {'task_id': task_id, 'result': stopped,
                        'provenance': source(result=stopped), 'status': 'cancelled'})
    assert task['status'] == 'cancelled'
    assert not FactGraph(service.root).list()


def test_material_version_change_requires_new_review(service):
    predecessor = FactGraph(service.root).add(author='stub',
                                                        statement='Predecessor claim', proof='Stub proof')
    pending = call(service, 'fact_submit', {**submission(), 'predecessors': [predecessor]})
    task_id = pending['task_id']
    call(service, 'task_start', {'task_id': task_id, 'provenance': source()})
    path = service.root / 'fact_graph' / 'facts' / (predecessor + '.md')
    path.write_text(path.read_text(encoding='utf-8') + '\nchanged', encoding='utf-8')
    actual = report()
    with pytest.raises(ValueError, match='changed'):
        call(service, 'review_complete', {'task_id': task_id, 'report': actual,
                                           'provenance': source(result=actual)})
    assert len(FactGraph(service.root).list()) == 1


def test_task_idempotency_and_file_conflict(service):
    first = call(service, 'task_create', {'goal': 'A bounded task', 'request_id': 'same'})
    again = call(service, 'task_create', {'goal': 'A bounded task', 'request_id': 'same'})
    assert first['task_id'] == again['task_id']
    with pytest.raises(ValueError, match='different task'):
        call(service, 'task_create', {'goal': 'Another task', 'request_id': 'same'})
    saved = call(service, 'file_write', {'path': 'notes/example.md', 'text': 'first'})
    with pytest.raises(ValueError, match='expected_sha256'):
        call(service, 'file_write', {'path': 'notes/example.md', 'text': 'second'})
    call(service, 'file_write', {'path': 'notes/example.md', 'text': 'second', 'expected_sha256': saved['sha256']})
    with pytest.raises(ValueError, match='conflict'):
        call(service, 'file_write', {'path': 'notes/example.md', 'text': 'third', 'expected_sha256': saved['sha256']})


def test_file_read_discovers_and_verifies_large_originals(service, monkeypatch):
    import hashlib
    from pharos import service as module

    monkeypatch.setattr(module, 'INLINE_FILE_BYTES', 24)
    path = service.root / 'research.txt'
    data = ('中文📄\r\n' * 8).encode()
    path.parent.mkdir()
    path.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    metadata = call(service, 'file_read', {'path': path.name})
    assert metadata == {'path': path.name, 'status': 'page_required', 'size_bytes': len(data), 'raw_sha256': sha}
    assert call(service, 'file_read', {'path': path.name, 'limit': 4, 'expected_sha256': sha})['text'] == '中文📄\r'
    verified = call(service, 'file_read', {'path': path.name, 'verify_only': True, 'expected_sha256': sha})
    assert verified == {**metadata, 'status': 'verified'}
    path.write_bytes(b'small\r\n')
    current = call(service, 'file_read', {'path': path.name})
    assert current['text'] == 'small\n' and current['sha256'] != current['raw_sha256']
    call(service, 'file_write', {'path': path.name, 'text': 'update', 'expected_sha256': current['sha256']})
    with pytest.raises(ValueError, match='Evidence bytes differ'):
        call(service, 'file_read', {'path': path.name, 'verify_only': True, 'expected_sha256': sha})


def test_parallel_callers_share_store_without_context_leaks(service):
    def worker(index):
        author = 'alpha' if index % 2 else 'beta'
        service.call('gm_add', {'kind': 'plan', 'claim': author + ' strategy ' + str(index)},
                     author=author, caller=author)
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(worker, range(24)))
    for author in ('alpha', 'beta'):
        result = call(service, 'gm_search', {'query': author, 'limit': 30, 'limit_per_kind': 30})
        assert len(result['results']) == 12
        assert all(row['author'] == author for row in result['results'])
    assert len(list((service.root / 'global_memory').glob('plan.jsonl'))) == 1


def test_offline_reads_and_unlinked_lean_do_not_require_model(service):
    call(service, 'gm_add', {'kind': 'plan', 'claim': 'cached useful finding'})
    assert call(service, 'gm_search', {'query': 'cached'})['results']
    assert service.capabilities()['executors']['model_api']['configured'] is False
    task = call(service, 'task_create', {'goal': 'API task', 'executor': 'model_api'})
    with pytest.raises(ValueError, match='not configured'):
        call(service, 'task_start', {'task_id': task['task_id']})
    assert call(service, 'task_get', {'task_id': task['task_id']})['status'] == 'pending'


def test_unknown_result_needs_explicit_stop_confirmation(service):
    task = call(service, 'task_create', {'goal': 'Potentially disconnected task'})
    task_id = task['task_id']
    call(service, 'task_start', {'task_id': task_id, 'provenance': source()})
    result = {'outcome': 'connection lost'}
    call(service, 'task_result', {'task_id': task_id, 'result': result, 'status': 'unknown',
                                  'provenance': source(result=result)})
    with pytest.raises(ValueError, match='Resolve or stop'):
        call(service, 'task_continue', {'task_id': task_id, 'message': 'Continue'})
    call(service, 'task_resolve', {'task_id': task_id, 'evidence': {'source': 'operator_confirmation',
          'run_id': 'review-run', 'reason': 'The test host confirmed its stub session ended', 'reference': 'test-log'}})
    continued = call(service, 'task_continue', {'task_id': task_id, 'message': 'Continue from saved material'})
    assert continued['input']['continuation_of'] == task_id


def test_reader_and_data_boundary(service):
    with pytest.raises(PermissionError):
        call(service, 'gm_add', {'kind': 'plan', 'claim': 'forbidden'}, role='reader')
    with pytest.raises(ValueError):
        call(service, 'file_read', {'path': '../beta/PROBLEM.md'})
    with pytest.raises(PermissionError):
        call(service, 'file_write', {'path': 'tasks/forged.json', 'text': '{}'})
    with pytest.raises(ValueError):
        call(service, 'fact_search', {'query': '', 'project': 'beta'})


def test_research_does_not_trigger_paper(service):
    task = call(service, 'task_create', {'goal': 'Prove a small theorem'})
    with pytest.raises(ValueError, match='paper task'):
        call(service, 'paper_build', {'task_id': task['task_id'], 'source': 'paper/main.tex'})
    assert not (service.root / 'paper').exists()


def test_required_review_policy_is_snapshotted_once(service):
    first = prepare(service)
    task = call(service, 'task_get', {'task_id': first})
    policy = task['input']['materials'][0]
    saved = call(service, 'file_read', {'path': policy['path']})
    assert 'Hard Prohibitions' in saved['text'] and 'verify-sequential-statements' in saved['text']
    assert saved['sha256'] == policy['sha256']
    assert prepare(service) == first
    assert len(list((service.root / 'tasks' / 'policies').glob('*.json'))) == 1


def test_invalid_review_does_not_trap_the_execution(service):
    task_id = prepare(service)
    call(service, 'task_start', {'task_id': task_id, 'provenance': source()})
    invalid = report(gaps=[{'location': 'step', 'issue': 'Unresolved gap'}])
    with pytest.raises(ValueError):
        call(service, 'review_complete', {'task_id': task_id, 'report': invalid,
                                          'provenance': source(result=invalid)})
    assert call(service, 'task_get', {'task_id': task_id})['status'] == 'running'
    corrected = report()
    result = call(service, 'review_complete', {'task_id': task_id, 'report': corrected,
                                               'provenance': source(result=corrected)})
    assert result['accepted'] is True


def test_explicit_review_continuation_keeps_target_and_rules(service):
    task_id = prepare(service)
    call(service, 'task_start', {'task_id': task_id, 'provenance': source()})
    rejected = report('wrong', [{'location': 'step 1', 'issue': 'Stub unresolved check'}])
    rejected['repair_hints'] = 'Recheck the definition in a new independent attempt.'
    assert call(service, 'review_complete', {'task_id': task_id, 'report': rejected,
                'provenance': source(result=rejected)})['accepted'] is False
    continuation = call(service, 'task_continue', {'task_id': task_id, 'message': 'Recheck the flagged definition'})
    prior = call(service, 'task_get', {'task_id': task_id})
    assert continuation['input']['goal'] == prior['input']['goal']
    assert continuation['input']['review_request_sha256'] == prior['input']['review_request_sha256']
    assert continuation['input']['continuation'] == prior['input']['continuation']
    new_id = continuation['task_id']
    call(service, 'task_start', {'task_id': new_id, 'provenance': source('new-review-run')})
    accepted = report()
    result = call(service, 'review_complete', {'task_id': new_id, 'report': accepted,
                       'provenance': source('new-review-run', accepted)})
    assert result['accepted'] is True

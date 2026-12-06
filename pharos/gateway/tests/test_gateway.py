"""The shared tool contract; transport integration lives in test_mcp_bridge."""
from __future__ import annotations

import inspect

import pytest

from pharos.core import FactGraph
from pharos.gateway import server, tools_for
from pharos.request import CURRENT


def accepted(*args):
    return {'verdict': 'correct', 'verification_report': {
        'summary': 'An explicit test-only independent reviewer result.',
        'critical_errors': [], 'gaps': []}}


@pytest.fixture
def context(tmp_path):
    token = CURRENT.set({'data_root': tmp_path, 'author': 'tester', 'seen': set(),
                         'config': {}, 'reviewer': accepted})
    try:
        yield tmp_path
    finally:
        CURRENT.reset(token)


def test_roles_and_tool_contract_have_one_reading_interface():
    assert 'fact_submit' not in tools_for('main')
    assert 'fact_revoke' in tools_for('main')
    assert 'fact_submit' in tools_for('worker')
    assert tools_for('unknown') == ['search_arxiv_theorems']
    assert tools_for('verifier') == tools_for('reader')
    assert 'fact_evidence' in tools_for('verifier') and 'fact_submit' not in tools_for('verifier')
    assert not {'formal_search', 'formal_get'} & set(server._TOOLS)
    for name, function in server._TOOLS.items():
        assert 'project' not in inspect.signature(function).parameters
        assert set(tools_for('all')) == set(server._TOOLS)
    for name in ('fact_get', 'fact_search', 'gm_get', 'gm_search'):
        assert server._TOOL_ANNOTATIONS[name]['readOnlyHint']


def test_no_environment_route_without_the_service(monkeypatch, tmp_path):
    token = CURRENT.set(None)
    monkeypatch.setenv('PHAROS_PROJECT_DIR', str(tmp_path))
    try:
        with pytest.raises(RuntimeError, match='ResearchService'):
            server.fact_search('anything')
    finally:
        CURRENT.reset(token)


def test_shared_findings_keep_states_evidence_and_one_ranked_list(context):
    out = server.gm_add('plan', claim='reduce to q>=2')
    server.gm_add('dead_end', claim='reduce fails at q=1')
    assert server.gm_get(out['id'])['entry']['status'] == 'open'
    with pytest.raises(ValueError):
        server.gm_add('counterexample', claim='unsupported')
    example = server.gm_add('counterexample', claim='long counterexample', evidence='x' * 2000)
    assert server.gm_get(example['id'])['entry']['status'] == 'unverified'
    assert server.gm_search('long')['results'][0]['evidence'].endswith('…')
    hits = server.gm_search('reduce')
    assert {hit['kind'] for hit in hits['results']} == {'plan', 'dead_end'}
    assert len(server.gm_search('reduce', limit=1)['results']) == 1
    assert server.fact_search('anything')['results'] == []


def test_submit_read_and_reuse_keep_original_file(context):
    first = server.fact_submit('Every widget is blue.', 'The complete explicit argument.')
    assert first['accepted']
    fact_id = first['fact_id']
    path = context / 'fact_graph/facts' / (fact_id + '.md')
    before = path.read_bytes()
    again = server.fact_submit('Every widget is blue.', 'The complete explicit argument.')
    assert again['fact_id'] == fact_id and path.read_bytes() == before
    assert 'problem_id:' not in before.decode('utf-8')
    hit = server.fact_search('widget', kind='fact')['results'][0]
    assert hit['fact_id'] == fact_id and hit['kind'] == 'fact'
    read = server.fact_get(fact_id, with_proof=True, fields=['proof', 'verification'])
    assert read['proof'] == 'The complete explicit argument.'
    assert read['verification']['level'] == 'model_review'
    assert server.fact_search('widget', verification='lean_proved')['results'] == []


@pytest.mark.parametrize('report', [
    {'verdict': 'correct'},
    {'verdict': 'correct', 'verification_report': {'summary': 'review', 'critical_errors': [], 'gaps': ['missing']}},
    {'verdict': 'wrong', 'repair_hints': 'false'}, [],
])
def test_unaccepted_reports_never_write_facts(context, monkeypatch, report):
    monkeypatch.setattr(server, '_verify', lambda *args: report)
    result = server.fact_submit('Unaccepted claim', 'An incomplete argument')
    assert not result['accepted'] and FactGraph(context).list() == []


def test_global_predecessor_and_revocation(context):
    parent = server.fact_submit('Parent bound', 'An explicit proof')['fact_id']
    child = server.fact_submit('Child bound', 'Using the parent bound.', predecessors=[parent])['fact_id']
    preview = server.fact_revoke(parent, 'incorrect')
    assert {item['fact_id'] for item in preview['would_revoke']} == {parent, child}
    assert set(server.fact_revoke(parent, 'incorrect', confirm=True)['revoked']) == {parent, child}
    assert 'error' in server.fact_get(child)
    assert server.fact_search('bound')['results'] == []


def test_read_selector_validation(context):
    for args in ({}, {'fact_id': '0' * 16, 'graph_id': 'a' * 24},
                 {'module': 'M', 'name': 'n'}, {'graph_id': 'a' * 24, 'revision': 'r'}):
        assert 'error' in server.fact_get(**args)
    assert 'error' in server.fact_search('q', kind='unknown')
    assert 'error' in server.fact_search('q', verification='unknown')

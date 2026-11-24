"""Verify actual work as well as the JSON projected by the shared service."""
import json
import pytest

from pharos.core import FactGraph
from pharos.integrations import formal
from pharos.service import ResearchService
from pharos.tasks import TaskStore


def forbidden(*args, **kwargs):
    pytest.fail('An unrequested store or evidence calculation was touched')


def test_version_bound_erratum_is_visible_without_changing_original_or_projection(tmp_path, monkeypatch):
    from pharos.core.factgraph import fact_content_digest
    from pharos.knowledge import query
    graph = FactGraph(tmp_path)
    service = ResearchService(tmp_path)
    old = graph.add(author="fixture", statement="每个非根点", proof="取顶点")
    new = graph.add(author="fixture", statement="每个非根顶点", proof="取顶点")
    rev = fact_content_digest(graph.get_raw(old))
    note = {"text": "点应作顶点", "replacement": {"fact_id": new, "revision": fact_content_digest(graph.get_raw(new))}}
    path = f"notes/errata/{old}/{rev}.json"
    service.call("file_write", {"path": path, "text": json.dumps(note)})
    expected = {**note, "path": path, "revision": rev}
    card = service.call("fact_get", {"fact_id": old})
    assert card["erratum"] == expected and card["statement"] == "每个非根点"
    rows = service.call("fact_search", {"query": "非根", "kind": "fact", "fields": ["fact_id", "erratum"]})
    assert {r["fact_id"]: r["erratum"] for r in rows["results"]} == {old: expected, new: None}
    with monkeypatch.context() as ctx:
        ctx.setattr(query, "read_erratum", forbidden)
        assert service.call("fact_get", {"fact_id": old, "fields": ["statement"]}) == {"statement": "每个非根点"}
        assert service.call("fact_search", {"query": "非根", "kind": "fact", "fields": ["fact_id"]})["results"]
    path = graph._path(old)
    path.write_text(graph.get_raw(old).replace("取顶点", "取树顶点"), encoding="utf-8")
    assert "erratum" not in service.call("fact_get", {"fact_id": old})


def test_broken_association_is_distinguished_from_an_unchecked_fact(tmp_path):
    graph = FactGraph(tmp_path)
    fid = graph.add(author='fixture', statement='Known result', proof='argument')
    service = ResearchService(tmp_path)
    request = dict(fact_id=fid, fields=[], labels=['proof_status', 'freshness'])
    assert service.call('fact_get', request)['labels']['freshness'] == 'not_checked'
    directory = tmp_path / 'formal/blueprint/groups' / ('a' * 64)
    directory.mkdir(parents=True)
    (directory / ('b' * 64 + '.json')).write_text(json.dumps({'fact_id':fid}), encoding='utf-8')
    assert service.call('fact_get', request)['labels'] == {'proof_status': 'stale', 'freshness': 'stale'}
    assert service.call('fact_evidence', dict(fact_id=fid, evidence='lean_receipt'))['evidence']['status'] == 'unavailable'


def test_a_single_fact_fields_read_never_enumerates_facts_or_tasks(tmp_path, monkeypatch):
    graph = FactGraph(tmp_path)
    fid = graph.add(author='fixture', statement='The original statement', proof='A detailed proof')
    monkeypatch.setattr(FactGraph, 'list', forbidden)
    monkeypatch.setattr(TaskStore, 'list', forbidden)
    monkeypatch.setattr(formal, 'verification_info', forbidden)
    monkeypatch.setattr(formal, 'declaration_entries', forbidden)
    service = ResearchService(tmp_path)
    result = service.call('fact_get', {'fact_id': fid, 'fields': ['statement']})
    assert result == {'statement': 'The original statement'}
    assert set(service.call('fact_get', {'fact_id': fid})) == {'kind', 'statement', 'fact_id'}


def test_search_filters_without_display_or_unrelated_validations(tmp_path, monkeypatch):
    graph = FactGraph(tmp_path)
    selected = {graph.add(author='fixture', statement='Xylophone ' + word, proof='argument')
                for word in ('first', 'second')}
    graph.add(author='fixture', statement='An unrelated item', proof='argument')
    checked = []
    def verification(root, fid, **kwargs):
        checked.append(fid)
        return {'proof_status': 'verified'}
    from pharos.knowledge import groups
    monkeypatch.setattr(groups, 'fact_verification', verification)
    monkeypatch.setattr(formal, 'declaration_entries', forbidden)
    monkeypatch.setattr(TaskStore, 'list', forbidden)
    service = ResearchService(tmp_path)
    request = {'query': 'Xylophone', 'limit': 1, 'filters': {'proved': True},
               'fields': ['fact_id', 'statement']}
    page = service.call('fact_search', request)
    assert len(page['results']) == 1
    row = page['results'][0]
    assert set(row) == {'fact_id', 'statement'} and row['fact_id'] in selected
    assert checked == [row['fact_id']]
    checked.clear()
    retried = service.call('fact_search', {**request, 'schema_version': page['schema_version'],
                                         'labels': ['proved']})['results'][0]
    assert retried == {**row, 'labels': {'proved': True}}
    assert checked == [row['fact_id']]  # One bound check serves the filter and returned label.


def test_labels_independent_of_formal_checks_and_validated_before_empty_search(tmp_path, monkeypatch):
    fid = FactGraph(tmp_path).add(author='fixture', statement='Known result', proof='argument')
    service = ResearchService(tmp_path)
    monkeypatch.setattr(formal, 'verification_info', forbidden)
    monkeypatch.setattr(formal, 'declaration_entries', forbidden)
    out = service.call('fact_search', {'query': 'Known', 'kind': 'all', 'fields': ['fact_id'],
                                      'labels': ['model_review']})
    assert out['results'] == [{'fact_id': fid, 'labels': {'model_review': True}}]
    monkeypatch.setattr(FactGraph, 'get_raw', forbidden)
    assert service.call('fact_search', {'query': '', 'kind': 'fact', 'fields': ['fact_id'],
                                       'filters': {'model_review': True}})['results'] == [{'fact_id': fid}]
    for options in ({'filters': {'proved': 1}}, {'labels': ['unknown']},
                    {'labels': ['proved'], 'kind': 'lean'}, {'fields': ['invalid']},
                    {'schema_version': '../private'}):
        assert 'error' in service.call('fact_search', {'query': 'no-match', 'limit': 0, **options})

"""Old mathematical records retain their identity in the shared store."""
import inspect

import pytest

from pharos.core import FactGraph, compute_fact_id, parse_frontmatter
from pharos.core import factgraph


def old_record(graph, fact_id):
    path = graph._path(fact_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(('---\r\nfact_id: ' + fact_id + '\r\nproblem_id: historical-origin\r\n'
        'author: original-author\r\npredecessors: []\r\nglossary_introduces: {}\r\n'
        'external_refs: []\r\n---\r\n\r\n## statement\r\nOld exact claim\r\n\r\n'
        '## proof\r\nOld exact proof\r\n').encode('utf-8'))
    return path


def test_old_id_reuse_preserves_original_bytes_and_source(tmp_path):
    graph = FactGraph(tmp_path)
    path = old_record(graph, '0123456789abcdef')
    before = path.read_bytes()
    assert graph.add(author='new-author', statement='Old  exact claim', proof='Old exact proof') == path.stem
    assert path.read_bytes() == before
    assert 'problem_id' not in inspect.signature(graph.add).parameters


def test_ambiguous_old_records_are_not_silently_merged(tmp_path):
    graph = FactGraph(tmp_path)
    first = old_record(graph, '0123456789abcdef')
    second = old_record(graph, 'fedcba9876543210')
    with pytest.raises(ValueError, match='ambiguous_existing_facts'):
        graph.add(author='new', statement='Old exact claim', proof='Old exact proof')
    assert first.exists() and second.exists() and len(graph.list()) == 2


def test_revoked_content_cannot_be_revived_under_new_global_hash(tmp_path):
    graph = FactGraph(tmp_path)
    old = old_record(graph, '0123456789abcdef')
    graph.revoke(old.stem, 'Actual withdrawal in a test fixture')
    with pytest.raises(ValueError, match='fact_content_revoked'):
        graph.add(author='new', statement='Old exact claim', proof='Old exact proof')
    assert not graph.list()


def test_content_hash_collision_never_overwrites_a_fact(tmp_path, monkeypatch):
    graph = FactGraph(tmp_path)
    first = graph.add(author='a', statement='First claim', proof='First proof')
    before = graph._path(first).read_bytes()
    monkeypatch.setattr(factgraph, 'compute_fact_id', lambda **kwargs: first)
    with pytest.raises(ValueError, match='fact_id_collision'):
        graph.add(author='b', statement='Different claim', proof='Different proof')
    assert graph._path(first).read_bytes() == before


def test_definitions_stay_with_their_facts_without_a_mutable_global_glossary(tmp_path):
    graph = FactGraph(tmp_path)
    first = graph.add(author='a', statement='First context', proof='Proof one', glossary_introduces={'X': 'a space'})
    second = graph.add(author='a', statement='Other context', proof='Proof two', glossary_introduces={'X': 'a group'})
    assert parse_frontmatter(graph.get_raw(first))['glossary_introduces'] == {'X': 'a space'}
    assert parse_frontmatter(graph.get_raw(second))['glossary_introduces'] == {'X': 'a group'}
    assert not (graph.dir / 'glossary.json').exists()
    assert first == compute_fact_id(predecessors=[], glossary_introduces={'X': 'a space'},
                                    statement='First context', proof='Proof one')

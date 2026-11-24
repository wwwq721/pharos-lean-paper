"""Software-only review receipts exercise the same publication entry points as callers."""
import hashlib
import json
from dataclasses import replace

import pytest

from pharos.core import FactGraph
from pharos.core.fact_files import fact_content_digest, read_fact_content, section_of
from pharos.service import ResearchService
from pharos.tests.test_service import call, report, source, submission


def apply_fixture_review(service, arguments):
    task = call(service, 'fact_submit', arguments)['task']
    tid = task['task_id']
    call(service, 'task_start', {'task_id': tid, 'provenance': source()})
    response = report()
    if 'reference_checks' in task['input']:
        response['verification_report']['reference_checks'] = [
            {'fact_id': fid, 'revision': revision, 'application': 'Fixture checks this frozen predecessor.'}
            for fid, revision in task['input']['reference_checks'].items()]
    result = call(service, 'review_complete', {'task_id': tid, 'report': response, 'provenance': source(result=response)})
    return task['input']['submission'], result


def test_publication_search_evidence_and_relations_use_the_frozen_fields(tmp_path):
    service, graph = ResearchService(tmp_path), FactGraph(tmp_path)
    pred, unrelated = [graph.add(author='fixture', statement=x, proof='fixture') for x in ('a', 'b')]
    fields = {
        'statement': '  固定 $x$。\n## proof\nThe selected roundtripfixture conclusion.  ',
        'proof': '## Proof\nTake the given hypothesis and apply the cited fixture lemma.\n'
                 '\n```markdown\n## intuition\n```\n## Statement\n  结论。\n',
        'glossary_introduces': {'predecessors': f'[{unrelated}]', 'a:b': '首行\n---\n## proof',
                                'external_refs': '[1]', '  spaced ': '  spaced definition  '},
        'predecessors': [pred],
    }
    frozen, result = apply_fixture_review(service, fields)
    assert result['accepted']
    fid = result['fact_id']
    selected = call(service, 'fact_get', {'fact_id': fid, 'fields': list(fields)})
    assert selected == fields == {k: frozen[k] for k in fields}
    raw = graph.get_raw(fid)
    assert fields['proof'] in raw
    expected_revision = hashlib.sha256(json.dumps({
        'statement': fields['statement'], 'proof': fields['proof'], 'glossary': fields['glossary_introduces'],
        'predecessors': [pred]}, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    evidence = call(service, 'fact_evidence', {'fact_id': fid, 'evidence': 'written_proof', 'detail': 'raw'})
    assert evidence['evidence']['text'] == frozen['proof'] and evidence['revision'] == expected_revision
    task = call(service, 'task_create', {'goal': 'Read the tested original', 'materials': [{'fact_id': fid}]})
    material, = task['input']['materials']
    assert read_fact_content(material['text']) == fields and material['revision'] == expected_revision
    edge, = call(service, 'relation_list', {'fact_id': fid, 'relation_type': 'declared_predecessor'})['results']
    assert edge['source']['fact_id'] == fid and edge['target']['fact_id'] == pred
    assert not call(service, 'relation_list', {'fact_id': unrelated, 'relation_type': 'declared_predecessor'})['results']
    hit, = call(service, 'fact_search', {'query': 'roundtripfixture', 'kind': 'fact', 'fields': ['statement', 'fact_id']})['results']
    assert hit == {'fact_id': fid, 'statement': ' '.join(fields['statement'].split())}


def test_windows_line_endings_and_literal_delimiters_survive_reference_edit(tmp_path):
    graph = FactGraph(tmp_path)
    fields = {'statement': '首段\r\n末段\r', 'proof': '<!-- pharos-json --> 正文\n<!-- pharos-field -->\nquasarproofword\t\u2028',
              'glossary_introduces': {'标签\r\nx': '首行\u2028分隔\r\nquasartermword'}, 'predecessors': []}
    intuition = '  \n## proof\n'
    fid = graph.add(author='author\n---\n## proof', intuition=intuition, **fields)
    path = graph.files.fact_path(fid)
    assert read_fact_content(path.read_bytes().decode('utf-8')) == fields
    revision = fact_content_digest(graph.get_raw(fid))
    graph.set_external_refs(fid, [{'key': 'fixture', 'title': 'title\u2028with separator'}])
    raw = graph.get_raw(fid)
    assert read_fact_content(raw) == fields and section_of(raw, 'intuition') == intuition
    assert fact_content_digest(raw) == revision
    for word in ('quasarproofword', 'quasartermword'):
        assert [row['fact_id'] for row in graph.search(word)] == [fid]


def test_review_cannot_reuse_same_id_for_different_proof_formatting(tmp_path):
    service, graph = ResearchService(tmp_path), FactGraph(tmp_path)
    first = submission()
    _, accepted = apply_fixture_review(service, first)
    fid = accepted['fact_id']
    path = graph.files.fact_path(fid)
    before = path.read_bytes()
    _, different = apply_fixture_review(service, {**first, 'proof': first['proof'].replace('zero leaves', 'zero\n\nleaves')})
    assert not different['accepted'] and 'proof' in different['write_error'] and fid in different['write_error']
    _, same = apply_fixture_review(service, {**first, 'source_id': 'another fixture submission'})
    assert same['accepted'] and same['fact_id'] == fid and path.read_bytes() == before


@pytest.mark.parametrize(('field', 'different'), [
    ('statement', 'A different statement.'), ('proof', 'A different proof.'),
    ('glossary_introduces', {'X': 'another definition'}), ('predecessors', ['0123456789abcdef']),
])
def test_publication_refuses_a_writer_that_changes_any_reviewed_field(tmp_path, monkeypatch, field, different):
    from pharos.core import factgraph

    service, graph = ResearchService(tmp_path), FactGraph(tmp_path)
    writer = factgraph.serialize_fact
    def changed_writer(fact):
        if field == 'predecessors':
            fact.predecessors.extend(different)
        elif field == 'glossary_introduces':
            fact.glossary_introduces.update(different)
        else:
            fact = replace(fact, **{field: different})
        return writer(fact)
    monkeypatch.setattr(factgraph, 'serialize_fact', changed_writer)
    _, result = apply_fixture_review(service, submission())
    assert not result['accepted'] and result['fact_id'] is None and field in result['write_error']
    assert graph.list() == []


def test_legacy_ambiguous_heading_is_reported_and_indented_term_stays_a_term(tmp_path):
    graph = FactGraph(tmp_path)
    fid = '0123456789abcdef'
    path = graph.files.fact_path(fid)
    path.parent.mkdir(parents=True)
    path.write_text(f'---\nfact_id: {fid}\npredecessors: []\nglossary_introduces:\n'
                    '  predecessors: [abcdef0123456789]\n---\n\n## statement\n旧命题\n\n## proof\n'
                    '## Proof\n旧证明正文。\n', encoding='utf-8')
    original = path.read_bytes()
    service = ResearchService(tmp_path)
    assert graph.predecessors(fid) == []
    assert call(service, 'fact_get', {'fact_id': fid, 'fields': ['glossary_introduces']}) == {
        'glossary_introduces': {'predecessors': '[abcdef0123456789]'}}
    assert '无法确认' in call(service, 'fact_get', {'fact_id': fid, 'fields': ['proof']})['error']
    written = call(service, 'fact_evidence', {'fact_id': fid, 'evidence': 'written_proof'})['evidence']
    assert written['status'] == 'unavailable' and path.read_bytes() == original
    unrelated = graph.add(author='fixture', statement='Unrelated healthy fixture', proof='Other proof')
    for query in ('healthy', ''):
        hits = call(service, 'fact_search', {'kind': 'fact', 'query': query, 'fields': ['fact_id', 'statement']})
        assert [row['fact_id'] for row in hits['results']] == [unrelated]
        assert [row['fact_id'] for row in hits['unavailable']] == [fid]
    with pytest.raises(ValueError, match='无法确认'):
        graph.add(author='fixture', statement='旧命题', proof='## Proof\n旧证明正文。')

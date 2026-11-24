"""Exercise add/change/remove through the public knowledge tools and an isolated package catalog."""
import json
import shutil

import pytest

from pharos.core import FactGraph
from pharos.knowledge import catalog
from pharos.knowledge.__main__ import publish
from pharos.service import ResearchService


def release(directory, version, previous, **changes):
    path = directory / (version + '.json')
    path.write_text(json.dumps({'version': version, 'extends': previous, **changes}), encoding='utf-8')
    return publish(directory, version)


def test_install_change_retire_and_read_old_meanings(tmp_path, monkeypatch):
    directory = tmp_path / 'definitions'
    shutil.copytree(catalog.DEFINITIONS, directory)
    monkeypatch.setattr(catalog, 'DEFINITIONS', directory)
    root = tmp_path / 'research'
    graph = FactGraph(root)
    first = graph.add(author='test', statement='First recorded claim', proof='The complete first proof')
    second = graph.add(author='test', statement='Second recorded claim', proof='Uses the first claim',
                       predecessors=[first])
    service = ResearchService(root)
    call = service.call
    base = catalog.get_catalog()
    custom = {**base.labels['model_review'], 'name': 'Local published fact', 'rule': {'label': 'model_review'}}
    release(directory, 'test3', base.version, labels={'published': custom},
            relations={'cites': base.relations['declared_predecessor']},
            evidence={'citation_line': base.evidence['predecessor_record']})
    search = dict(query='Second', kind='fact', fields=['statement', 'fact_id'], filters={'published': True})
    assert call('fact_search', search)['results'] == [{'statement': 'Second recorded claim', 'fact_id': second}]
    row = call('relation_list', dict(fact_id=second, relation_type='cites'))['results'][0]
    selected = dict(relation_id=row['relation_id'], evidence='citation_line', detail='raw')
    assert call('relation_get', selected)['evidence']['text'] == first
    current = {'fact_id': second, 'fields': [], 'labels': ['published']}
    assert call('fact_get', current)['labels'] == {'published': True}
    changed = {**custom, 'meaning': 'Reverse the original classification for this fixture',
               'rule': {'not': {'label': 'model_review'}}}
    release(directory, 'test4', 'test3', labels={'published': changed},
            relations={'cites': None}, evidence={'citation_line': None})
    assert call('fact_get', current)['labels'] == {'published': False}
    assert call('fact_get', {**current, 'schema_version': 'test3'})['labels'] == {'published': True}
    assert not call('fact_search', search)['results']
    assert 'cites' not in call('knowledge_catalog', {})['relations']
    assert call('relation_get', selected)['evidence']['text'] == first
    assert 'error' in call('relation_list', dict(fact_id=first, relation_type='cites'))
    release(directory, 'test5', 'test4', labels={'published': None})
    assert 'error' in call('fact_get', current)
    assert call('fact_search', {**search, 'schema_version': 'test3'})['results'][0]['fact_id'] == second
    assert not (root / 'formal').exists() and not (root / 'tasks').exists()


def test_invalid_release_does_not_replace_working_rules(tmp_path):
    directory = tmp_path / 'definitions'
    shutil.copytree(catalog.DEFINITIONS, directory)
    before = (directory / 'versions.json').read_bytes()
    base = catalog.load_catalog(directory)
    with pytest.raises(ValueError, match='evidence'):
        release(directory, 'bad', base.version, evidence={'written_proof': None})
    bad = {**base.labels['proved'], 'rule': {'label': 'cycle'}}
    with pytest.raises(ValueError, match='Cyclic'):
        release(directory, 'bad', base.version, labels={'cycle': bad})
    assert (directory / 'versions.json').read_bytes() == before
    # Altering a previously published meaning cannot silently relabel historical reads.
    path = directory / (base.version + '.json')
    doc = json.loads(path.read_text(encoding='utf-8'))
    doc['relations']['lean_correspondence']['meaning'] += ' changed'
    path.write_text(json.dumps(doc), encoding='utf-8')
    with pytest.raises(ValueError, match='Published knowledge schema'):
        catalog.load_catalog(directory, base.version)


def test_statement_only_is_a_definition_only_release_and_filter_values_are_typed():
    old = catalog.load_catalog(catalog.DEFINITIONS, '1')
    current = catalog.load_catalog(catalog.DEFINITIONS, '2')
    assert set(current.labels) - set(old.labels) == {'statement_only'}
    assert old.relations == current.relations and old.evidence == current.evidence
    with pytest.raises(ValueError, match='migration'):
        catalog.get_catalog('2')
    assert catalog.get_catalog().version == '3'
    with pytest.raises(ValueError, match='Invalid filter value'):
        current.check_selection('fact', [], {'proved': 1})
    with pytest.raises(ValueError, match='does not apply'):
        current.check_selection('relation:task_input', ['exact'])
    assert 'receipt_file' in current.describe('objects', 'lean')['definition']['read_fields']
    assert 'correspondence_review' in current.describe('relations', 'lean_correspondence')['definition']['evidence']


def test_retired_reader_leaves_its_old_meaning_available(tmp_path, monkeypatch):
    from pharos.knowledge.relations import RELATION_PROVIDERS

    directory = tmp_path / 'definitions'
    shutil.copytree(catalog.DEFINITIONS, directory)
    monkeypatch.setattr(catalog, 'DEFINITIONS', directory)
    monkeypatch.delitem(RELATION_PROVIDERS, 'task_input')
    service = ResearchService(tmp_path / 'data')
    version = '3'
    definition = service.call('knowledge_catalog', dict(schema_version=version, section='relations',
                                                        key='task_input'))['definition']
    assert definition['source'] == 'task' and definition['target'] == 'fact'
    error = service.call('relation_list', dict(schema_version=version, relation_type='task_input',
                                               fact_id='a' * 16))
    assert 'unavailable' in error['error']
    with pytest.raises(ValueError, match='Unknown relations provider'):
        release(directory, 'missing_reader', '3')

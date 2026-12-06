"""Software-only gate tests. Synthetic exports/reviews are never mathematical evidence."""
import copy
import hashlib
from pathlib import Path

import pytest

from pharos.orchestration import paper_formalization as gate
from pharos.service import ResearchService
from pharos.tasks import digest


def source(path, data, start=0, end=None):
    end = len(data) if end is None else end
    return {'path': path, 'start': start, 'end': end,
            'content_sha256': hashlib.sha256(data[start:end]).hexdigest()}


@pytest.fixture
def sample(tmp_path, monkeypatch):
    paper = b'First statement. First proof. Alternate proof. Second statement.'
    lean = b'theorem main : True := by trivial\n'
    (tmp_path / 'paper.tex').write_bytes(paper)
    (tmp_path / 'proof.lean').write_bytes(lean)
    (tmp_path / 'receipt.json').write_bytes(b'SOFTWARE RECEIPT STUB')
    node = {'node_id': 'bp/doc/rev/a', 'label': 'a', 'aliases': [], 'type': 'lemma',
            'source': source('paper.tex', paper, 0, 16), 'statement_uses': [], 'lean_candidates': [],
            'proofs': [{'proof_id': 'p1', 'source': source('paper.tex', paper, 17, 29), 'uses': ['b'], 'lean_candidates': []},
                       {'proof_id': 'p2', 'source': source('paper.tex', paper, 30, 46), 'uses': [], 'lean_candidates': []}]}
    other = {'node_id': 'bp/doc/rev/b', 'label': 'b', 'aliases': [], 'type': 'lemma',
             'source': source('paper.tex', paper, 47), 'statement_uses': [], 'lean_candidates': [], 'proofs': []}
    doc = {'document_id': 'doc', 'nodes': [node, other], 'build_projection': {'external_dependencies': []}}
    files = [{'path': 'paper.tex', 'text_sha256': digest(paper.decode()), 'raw_sha256': hashlib.sha256(paper).hexdigest()}]
    snapshot = {'document_id': 'doc', 'blueprint': doc, 'external_targets': [], 'files': files}
    task = {'input': {'kind': 'paper', 'paper_requirements': {'level': 'proof_route'}}}
    task['input_sha256'] = digest(task['input'])
    record = {'paper_requirements': task['input']['paper_requirements'], 'task_input_sha256': task['input_sha256'],
              'sources': files, 'structure': {'nodes': doc['nodes']},
              'formalization_inventory': gate.dependency_inventory(tmp_path, snapshot)}
    formalization = {'manuscript_claim': {'level': 'proof_route', 'scope': 'Software stub checks all displayed routes.',
                                        'sources': [source('paper.tex', paper)]}, 'statement_audits': []}
    report = {'formalization': formalization, 'route_audits': []}
    semantic = {'contribution': 'Software fixture only.', 'comparison': {k: 'Software comparison.' for k in gate.COMPARISONS}, 'differences': []}
    for item in record['formalization_inventory']['items']:
        audit = {**{k: v for k, v in item.items() if k != 'lean_candidates'}, **copy.deepcopy(semantic),
                 'members': [{'graph_id': 'fixture', 'name': 'Demo.main'}]}
        if item['stage'] == 'statement':
            formalization['statement_audits'].append(audit)
        else:
            audit.update(status='matched', complete=True,
                         steps=[{**copy.deepcopy(semantic), 'source': item['source'], 'declarations': ['Demo.main']}])
            report['route_audits'].append(audit)
    locator = {'graph_id': 'fixture', 'receipt_file': 'receipt.json',
               'receipt_sha256': hashlib.sha256((tmp_path / 'receipt.json').read_bytes()).hexdigest(),
               'source': 'proof.lean', 'source_sha256': hashlib.sha256(lean).hexdigest()}
    receipt = {'status': 'verified', 'theorem': 'Demo.main', 'owned_build': {'modules': [
        {'module': 'Demo', 'source': str(tmp_path / 'proof.lean'), 'source_sha256': locator['source_sha256'],
         'returncode': 0, 'input_fingerprint': 'fixture', 'artifacts': []}]}}
    declarations = [{'name': name, 'module': 'Demo', 'source': str(tmp_path / 'proof.lean'), 'kind': 'theorem',
                     'statement': 'True', 'is_proposition': True, 'has_proof': True}
                    for name in ('Demo.main', 'Demo.part', 'Demo.unused')]
    graph = {'root': 'Demo.main', 'nodes': declarations,
             'edges': [{'source': 'Demo.part', 'target': 'Demo.main', 'kind': 'proof_reference'}]}
    from pharos.integrations import formal, formal_records
    reads = []
    def read(*args, **kwargs):
        reads.append(args[1])
        return locator, {}, receipt, graph
    monkeypatch.setattr(formal, 'read_snapshot', read)
    monkeypatch.setattr(formal_records, 'read_exact_snapshot', read)
    monkeypatch.setattr(formal_records, 'snapshot_status', lambda *a: {'freshness': 'valid', 'status': 'verified'})
    materials = [{'path': path, 'binding_kind': 'raw_sha256', 'raw_sha256': sha}
                 for path, sha in [('receipt.json', locator['receipt_sha256']), ('proof.lean', locator['source_sha256'])]]
    return tmp_path, task, record, report, materials, snapshot, graph, reads


def check(sample):
    root, task, record, report, materials, snapshot, _, _ = sample
    return gate.validate(root, task, record, report, materials, snapshot)


def test_ordinary_proof_label_is_bound_to_one_of_two_proofs(sample):
    _, task, build, report, _, snapshot, _, _ = sample
    task['input']['paper_requirements'] = {'level': 'ordinary'}
    task['input_sha256'] = digest(task['input'])
    build.update(paper_requirements=task['input']['paper_requirements'], task_input_sha256=task['input_sha256'],
                 proof_statuses=gate.proof_statuses(snapshot['blueprint'], 'ordinary', {'p2': 'verified'}))
    report['formalization']['manuscript_claim']['level'] = 'ordinary'
    report['formalization']['statement_audits'] = [
        row for row in report['formalization']['statement_audits'] if row['node_id'].endswith('/a')]
    routes = report['route_audits']
    report['route_audits'] = [row for row in routes if row['proof_id'] == 'p2']
    result = check(sample)
    assert result['effective_level'] == 'ordinary'
    assert result['proof_statuses'] == {'p1': 'unverified', 'p2': 'verified'}
    report['route_audits'] = [row for row in routes if row['proof_id'] == 'p1']
    with pytest.raises(ValueError, match='every built proof'):
        check(sample)


def test_all_phases_without_author_marks_resolve_once_and_keep_exact_evidence(sample):
    result = check(sample)
    assert result['effective_level'] == 'proof_route'
    assert len(result['resolved_evidence']) == 4
    assert sample[-1] == ['fixture']
    assert all(m['revision'] and m['receipt_sha256'] for row in result['resolved_evidence'] for m in row['members'])


def test_paper_can_use_exact_unindexed_receipt_and_reject_mismatched_hint(sample, monkeypatch):
    from pharos.integrations import formal, formal_records
    root, _, _, report, materials, _, _, reads = sample
    choice = {'graph_id': 'fixture', 'name': 'Demo.main',
              'receipt_file': materials[0]['path'], 'receipt_sha256': materials[0]['raw_sha256'],
              'source': materials[1]['path'], 'source_sha256': materials[1]['raw_sha256']}
    original = formal_records.read_exact_snapshot
    def read(root, graph_id, hint):
        assert hint == {key: choice[key] for key in gate.RECEIPT_BINDING}
        return original(root, graph_id, hint)
    monkeypatch.setattr(formal_records, 'read_exact_snapshot', read)
    monkeypatch.setattr(formal, 'read_snapshot', lambda *a, **k: pytest.fail('Paper receipt uses no index'))
    rows = [*report['formalization']['statement_audits'], *report['route_audits']]
    for row in rows:
        row['members'] = [dict(choice)]
    result = check(sample)
    assert result['effective_level'] == 'proof_route'
    assert reads == ['fixture']
    assert {'path': choice['receipt_file'], 'raw_sha256': choice['receipt_sha256']} in result['evidence_files']
    rows[-1]['members'][0]['receipt_file'] = 'unrelated.json'
    with pytest.raises(ValueError, match='selected receipt or source'):
        check(sample)
    assert reads == ['fixture', 'fixture']


@pytest.mark.parametrize('mutate,match', [
    (lambda s: s[3]['route_audits'].pop(), 'every built proof'),
    (lambda s: s[3]['route_audits'].append(copy.deepcopy(s[3]['route_audits'][0])), 'every built proof'),
    (lambda s: s[3]['route_audits'][0].update(uses=[]), 'actual stage'),
    (lambda s: s[3]['route_audits'][0].update(dependencies=[]), 'actual stage'),
    (lambda s: s[3]['route_audits'][0].update(proof_id='primary-only'), 'every built proof'),
    (lambda s: s[3]['route_audits'][0].update(source=s[3]['route_audits'][1]['source']), 'actual stage'),
    (lambda s: s[3]['route_audits'][0].update(members=[]), 'actual declaration evidence'),
    (lambda s: s[3]['route_audits'][0].update(steps=[]), 'constructions and estimates'),
    (lambda s: s[3]['route_audits'][0].update(complete=False), 'complete actual proof'),
    (lambda s: s[3]['route_audits'][0].update(comparison={'objects': 'same'}), 'required mathematical comparisons'),
    (lambda s: s[3]['route_audits'][0]['steps'][0].update(source=s[3]['route_audits'][1]['source']), 'outside its actual proof'),
    (lambda s: s[3]['route_audits'][0]['steps'][0].update(declarations=['Unverified.wrapper']), 'unselected or unverified'),
    (lambda s: s[3]['route_audits'][0].update(differences=[{'description':'stronger constant', 'resolution':'can be deduced', 'status':'resolved'}]), 'actually checked evidence'),
    (lambda s: s[3]['route_audits'][0]['steps'][0].update(declarations=[], library_references=[{'reference':'Mathlib', 'statement':'x', 'hypotheses':'x', 'applicability':'x'}]), 'library prose'),
    (lambda s: s[4].pop(), 'freeze exact raw evidence'),
    (lambda s: s[2].update(task_input_sha256='old'), 'frozen task and build'),
    (lambda s: s[3]['formalization']['manuscript_claim'].update(sources=[]), 'actual built text ranges'),
])
def test_wrong_or_incomplete_formalization_is_rejected(sample, mutate, match):
    mutate(sample)
    with pytest.raises(ValueError, match=match):
        check(sample)


def test_request_cannot_be_downgraded_by_manuscript_claim(sample):
    sample[3]['formalization']['manuscript_claim']['level'] = 'ordinary'
    sample[3]['route_audits'] = []
    with pytest.raises(ValueError, match='every built proof'):
        check(sample)


def test_statement_level_does_not_certify_or_require_routes(sample):
    sample[1]['input']['paper_requirements']['level'] = 'statements'
    sample[2]['paper_requirements'] = {'level': 'statements'}
    sample[3]['formalization']['manuscript_claim']['level'] = 'statements'
    sample[3]['route_audits'] = []
    result = check(sample)
    assert result['effective_level'] == 'statements'
    assert 'not certified' in result['scope']


def test_ordinary_still_allows_unimplemented_nodes_and_makes_no_lean_claim(sample, monkeypatch):
    # Ordinary writing must not depend on a configured or importable Lean reader.
    import builtins
    original_import = builtins.__import__
    def missing_lean(name, *args, **kwargs):
        if name in {'pharos.integrations', 'pharos.knowledge.groups'}:
            raise ImportError('Software fixture: Lean reader is absent')
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', missing_lean)
    sample[1]['input']['paper_requirements']['level'] = 'ordinary'
    sample[2]['paper_requirements'] = {'level': 'ordinary'}
    sample[3]['formalization']['manuscript_claim']['level'] = 'ordinary'
    sample[3]['formalization']['statement_audits'] = []
    sample[3]['route_audits'] = []
    result = check(sample)
    assert result['resolved_evidence'] == [] and sample[-1] == []
    assert 'no claim' in result['scope']


def test_unused_sorry_like_member_cannot_inherit_verified_root(sample):
    sample[3]['formalization']['statement_audits'][0]['members'][0]['name'] = 'Demo.unused'
    with pytest.raises(ValueError, match='outside the actual verified root'):
        check(sample)


def test_external_boundary_and_statement_definition_are_not_proofs(sample):
    graph = sample[-2]
    graph['nodes'][0]['external'] = True
    with pytest.raises(ValueError, match='external dependency boundary'):
        check(sample)
    graph['nodes'][0]['external'] = False
    graph['nodes'][0]['is_statement_definition'] = True
    with pytest.raises(ValueError, match='no verified proof'):
        check(sample)


def test_compiled_locator_only_supplements_declaration_and_unowned_source_is_rejected(sample):
    raw = (sample[0] / 'proof.lean').read_bytes()
    step = sample[3]['route_audits'][0]['steps'][0]
    step.update(compiled_source_locators=[{'graph_id': 'fixture', 'root': 'Demo.main',
                                           'source': source('proof.lean', raw)}])
    assert check(sample)['effective_level'] == 'proof_route'
    step['declarations'] = []
    with pytest.raises(ValueError, match='needs actual declarations'):
        check(sample)
    step['declarations'] = ['Demo.main']
    step['compiled_source_locators'][0]['source'] = source('paper.tex', (sample[0] / 'paper.tex').read_bytes())
    with pytest.raises(ValueError, match='actual selected declaration source'):
        check(sample)


def test_read_only_target_source_range_binds_the_actual_checked_root(sample):
    from pharos.integrations import formal
    locator, _, receipt, graph = formal.read_snapshot(sample[0], 'fixture')
    receipt.update(read_only_project=True, owned_build={'modules': []})
    for node in graph['nodes']:
        node.update(module='<current-source>', source='')
    raw = (sample[0] / locator['source']).read_bytes()
    proof = sample[3]['route_audits'][0]
    step = proof['steps'][0]
    compiled = {'graph_id': 'fixture', 'root': 'Demo.main', 'source': source(locator['source'], raw)}
    step['compiled_source_locators'] = [compiled]
    assert check(sample)['effective_level'] == 'proof_route'
    proof['members'].append({'graph_id': 'fixture', 'name': 'Demo.part'})
    compiled['root'] = 'Demo.part'
    with pytest.raises(ValueError, match='source is not a built text input'):
        check(sample)


def test_prop_definition_is_valid_for_actual_definition_node_but_not_for_a_lemma(sample,monkeypatch):
    node = sample[5]['blueprint']['nodes'][1]
    node['type'] = 'definition'
    sample[2]['formalization_inventory'] = gate.dependency_inventory(sample[0], sample[5])
    graph = sample[-2]
    graph['nodes'].append({'name':'Demo.P','module':'Demo','source':str(sample[0]/'proof.lean'),
        'statement':'Prop','is_proposition':False,'is_statement_definition':True,'has_proof':False})
    audit = next(r for r in sample[3]['formalization']['statement_audits'] if r['node_id']==node['node_id'])
    audit.update(type='definition',members=[{'graph_id':'fixture','name':'Demo.P'}])
    assert check(sample)['effective_level']=='proof_route'
    from pharos.integrations import formal
    with monkeypatch.context() as scope:
        from pharos.integrations import formal_records
        scope.setattr(formal_records,'snapshot_status',lambda *a:{'freshness':'valid','status':'checked'})
        definition=gate.Evidence(sample[0],sample[4]).member({'graph_id':'fixture','name':'Demo.P'},allow_definition=True)
        assert definition['proof_status']=='definition_checked'
    node['type']='lemma'
    sample[2]['formalization_inventory'] = gate.dependency_inventory(sample[0], sample[5])
    with pytest.raises(ValueError,match='no verified proof'):
        check(sample)


def test_changed_receipt_or_lean_source_does_not_reuse_old_review(sample):
    (sample[0] / 'proof.lean').write_bytes(b'changed')
    with pytest.raises(ValueError, match='evidence changed during acceptance'):
        check(sample)


def test_old_exact_group_is_component_evidence_and_cannot_replace_route_audits(sample, monkeypatch):
    from pharos.knowledge import groups
    path = sample[0] / 'old-group.json'
    path.write_bytes(b'SOFTWARE OLD EXACT GROUP STUB')
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    group = {'record_path': 'old-group.json', 'record_revision': sha,
             'members': [{'graph_id': 'fixture', 'name': 'Demo.main'}]}
    monkeypatch.setattr(groups, 'read_group_record', lambda *a: group)
    monkeypatch.setattr(groups, 'group_info', lambda *a: {'freshness': 'valid', 'coverage': 'exact'})
    sample[4].append({'path': 'old-group.json', 'binding_kind': 'raw_sha256', 'raw_sha256': sha})
    for audit in [*sample[3]['formalization']['statement_audits'], *sample[3]['route_audits']]:
        audit['members'] = [{'group_id': 'legacy', 'record_revision': sha}]
    # A new complete audit may reuse qualified components from a real old group.
    assert check(sample)['effective_level'] == 'proof_route'
    sample[3]['route_audits'] = []
    with pytest.raises(ValueError, match='every built proof'):
        check(sample)


def test_real_candidate_markers_when_present_must_match_the_actual_selection(sample):
    sample[5]['blueprint']['nodes'][0]['lean_candidates'] = [{'name': 'Different.target'}]
    sample[2]['formalization_inventory'] = gate.dependency_inventory(sample[0], sample[5])
    with pytest.raises(ValueError, match='complete actual stage Lean candidates'):
        check(sample)


def test_joint_root_candidate_allows_its_real_dependency_members_without_recompiling(sample):
    node=sample[5]['blueprint']['nodes'][0]
    node['lean_candidates']=[{'name':'Demo.main'}]
    sample[2]['formalization_inventory']=gate.dependency_inventory(sample[0],sample[5])
    audit=next(r for r in sample[3]['formalization']['statement_audits'] if r['node_id']==node['node_id'])
    audit['members'].append({'graph_id':'fixture','name':'Demo.part'})
    assert check(sample)['effective_level']=='proof_route'
    assert sample[-1]==['fixture']


def test_additional_sibling_in_same_root_graph_is_not_a_candidate_dependency(sample):
    node=sample[5]['blueprint']['nodes'][0]
    node['lean_candidates']=[{'name':'Demo.part'}]
    sample[2]['formalization_inventory']=gate.dependency_inventory(sample[0],sample[5])
    sample[-2]['edges'].append({'source':'Demo.unused','target':'Demo.main','kind':'proof_reference'})
    audit=next(r for r in sample[3]['formalization']['statement_audits'] if r['node_id']==node['node_id'])
    audit['members']=[{'graph_id':'fixture','name':'Demo.part'},{'graph_id':'fixture','name':'Demo.unused'}]
    with pytest.raises(ValueError,match='registered candidate dependency closure'):
        check(sample)


def test_exact_external_result_citation_needs_statement_but_not_its_external_proofs(sample, monkeypatch):
    snapshot = sample[5]
    snapshot['blueprint']['document_revision'] = 'rev'
    node = snapshot['blueprint']['nodes'][0]
    node['statement_uses'] = ['external-result']
    external_node = copy.deepcopy(snapshot['blueprint']['nodes'][1])
    external_node.update(node_id='bp/other/rev/ext', label='ext', proofs=[{'proof_id':'old-proof',
        'source':external_node['source'], 'uses':[], 'lean_candidates':[]}])
    external_doc = {'document_id':'other', 'document_revision':'rev', 'nodes':[external_node],
                    'files':[{'path':'paper.tex','sha256':snapshot['files'][0]['raw_sha256']}],
                    'build_projection':{'external_dependencies':[]}}
    target = {'document':'outside.json','document_id':'other','document_revision':'rev','node_id':external_node['node_id']}
    snapshot['external_targets'] = [{'target':target,'node':external_node}]
    snapshot['blueprint']['build_projection']['external_dependencies'] = [
        {'source_node_id':node['node_id'],'stage':'statement','label':'external-result','target':target}]
    import pharos.blueprint
    monkeypatch.setattr(pharos.blueprint,'parse_document',lambda *a: external_doc)
    inventory = gate.dependency_inventory(sample[0],snapshot)
    refs = [r for r in inventory['items'] if r['node_id']==external_node['node_id']]
    assert len(refs)==1 and refs[0]['stage']=='statement' and refs[0]['reference_only']
    assert inventory['unresolved']==[]


def test_requirements_are_paper_only_and_continuations_keep_the_level(tmp_path):
    app = ResearchService(tmp_path)
    call = lambda name, args: app.call(name, args, author='software fixture', caller='software fixture')
    with pytest.raises(ValueError, match='only to an explicitly'):
        call('task_create', {'goal': 'fixture', 'paper_requirements': {'level': 'proof_route'}})
    task = call('task_create', {'goal': 'fixture', 'kind': 'paper', 'paper_requirements': {'level': 'proof_route'}})
    continuation = call('task_continue', {'task_id': task['task_id'], 'message': 'Continue fixture'})
    assert continuation['input']['paper_requirements'] == {'level': 'proof_route'}
    assert digest(continuation['input']) == continuation['input_sha256']
    schema = next(t for t in app.describe_tools() if t['name'] == 'task_create')
    assert 'paper_requirements' in schema['parameters']['properties']


def test_paper_task_creation_does_not_import_optional_delivery_helper(tmp_path, monkeypatch):
    import builtins
    app = ResearchService(tmp_path)
    original = builtins.__import__
    def missing_builder(name,*args,**kwargs):
        if name=='pharos.orchestration.paper_formalization':
            raise ImportError('Software fixture: optional builder absent')
        return original(name,*args,**kwargs)
    monkeypatch.setattr(builtins,'__import__',missing_builder)
    task=app.call('task_create',{'goal':'ordinary without optional builder','kind':'paper'},author='fixture',caller='fixture')
    assert task['input']['paper_requirements']=={'level':'ordinary'}

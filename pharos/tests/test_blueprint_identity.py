from pharos.blueprint import correspondence_group_id, node_id
import pytest
import json


def test_group_is_order_independent_and_requires_resolved_members():
    a = {'module': 'M', 'name': 'M.a', 'revision': '1' * 64, 'receipt_sha256': 'first'}
    b = {'module': 'M', 'name': 'M.b', 'revision': '2' * 64}
    baseline = correspondence_group_id('fact', 'a' * 64, [a, b, a])
    assert baseline == correspondence_group_id('fact', 'a' * 64, [b, {**a, 'receipt_sha256': 'second'}])
    assert baseline != correspondence_group_id('fact', 'b' * 64, [a, b])
    assert baseline != correspondence_group_id('fact', 'a' * 64, [a])
    with pytest.raises(ValueError):
        correspondence_group_id('fact', 'a' * 64, [{'module': 'M', 'name': 'M.a'}])


def test_node_id_escapes_separators_and_requires_exact_revision():
    ident = node_id('cc5f5cc2-2e79-4880-a8f6-09c59c290867', 'a' * 64, 'a/b:中')
    assert ident.endswith('/a%2Fb%3A%E4%B8%AD')
    with pytest.raises(ValueError):
        node_id('cc5f5cc2-2e79-4880-a8f6-09c59c290867', 'bad', 'x')


def test_node_check_freezes_phase_and_rejects_source_drift(tmp_path, monkeypatch):
    """This exercises scheduling with a stub, not a real Lean proof."""
    import hashlib
    from pharos import blueprint
    from pharos.integrations import formal, lean
    from pharos.request import CURRENT
    source = tmp_path / 'test.lean'
    source.write_text('def Demo.n : Nat := 1\n', encoding='utf-8')
    node = {'node_id':'bp/node', 'lean_candidates':[{'name':'Demo.n'}], 'proofs':[]}
    view = {'nodes':[node], 'document_revision':'a'*64, 'problems':[]}
    calls = []
    def parse(root, document, *, deadline):
        calls.append(deadline)
        return view.copy()
    monkeypatch.setattr(blueprint, 'parse_document', parse)
    monkeypatch.setattr(formal.lean_evidence, 'validate', lambda receipt, **kwargs: None)
    def check(path, project, **kwargs):
        assert kwargs['deadline'] == calls[0]
        assert kwargs['mode'] == 'declaration'
        receipt = {'status':'checked', 'mode':'declaration', 'proof_status':'not_checked',
            'theorem':kwargs['theorem'], 'checked_at':'2026-01-01T00:00:00Z', 'source_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'source':str(path), 'result':str(kwargs['result_file']),
            'root_declaration':{'name':'Demo.n', 'module':'M', 'kind':'definition', 'statement':'Nat'},
            'dependencies':{'root':'Demo.n', 'complete':True, 'nodes':[{'name':'Demo.n', 'module':'M', 'kind':'definition', 'statement':'Nat'}]}}
        kwargs['result_file'].parent.mkdir(parents=True, exist_ok=True)
        kwargs['result_file'].write_text(json.dumps(receipt), encoding='utf-8')
        return receipt
    monkeypatch.setattr(lean, 'check_file', check)
    token = CURRENT.set({'config':{'lean_project': str(tmp_path)}})
    try:
        result = formal.check_blueprint_node(tmp_path, document='test', node_id='bp/node',
                                            source='test.lean', theorem='Demo.n', mode='declaration')
        assert result['status'] == 'checked' and result['declaration']['proof_status'] == 'not_checked'
        assert result['linked'] is False and calls[0] == calls[1]
        with pytest.raises(ValueError, match='not registered'):
            formal.check_blueprint_node(tmp_path, document='test', node_id='bp/node',
                                       source='test.lean', theorem='Demo.other', mode='declaration')
        def changed(root, document, *, deadline):
            calls.append(deadline)
            return {**view, 'document_revision':'b'*64} if len(calls) % 2 == 0 else view.copy()
        calls.clear()
        monkeypatch.setattr(blueprint, 'parse_document', changed)
        with pytest.raises(ValueError, match='changed during checking'):
            formal.check_blueprint_node(tmp_path, document='test', node_id='bp/node',
                                       source='test.lean', theorem='Demo.n', mode='declaration')
    finally:
        CURRENT.reset(token)



def test_raw_checked_receipt_rebuilds_locator_without_promoting_proof(tmp_path, monkeypatch):
    import hashlib
    from pharos.integrations import formal
    source = tmp_path / 'Demo.lean'
    source.write_text('def Demo.n : Nat := 1', encoding='utf-8')
    receipt_path = tmp_path / 'formal/receipts/check.json'
    receipt_path.parent.mkdir(parents=True)
    node = {'name':'Demo.n', 'module':'M', 'kind':'definition', 'statement':'Nat', 'external':False}
    receipt = {'schema_version':2, 'mode':'declaration', 'status':'checked', 'proof_status':'not_checked',
        'source':str(source), 'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
        'result':str(receipt_path), 'theorem':'Demo.n', 'checked_at':'2026-01-01T00:00:00Z',
        'root_declaration':node, 'dependencies':{'complete':True, 'root':'Demo.n', 'nodes':[node], 'edges':[]}}
    receipt_path.write_text(json.dumps(receipt), encoding='utf-8')
    sha = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
    graph = formal._graph_id(sha)
    locator, _, loaded, _ = formal.read_snapshot(tmp_path, graph)
    assert loaded == receipt and locator['checked_at'] == receipt['checked_at']
    locator_file = tmp_path / 'fact_graph/lean_dependencies' / (graph + '.json')
    locator_file.parent.mkdir(parents=True)
    locator_file.write_text(json.dumps({**locator, 'checked_at':'9999-12-31'}), encoding='utf-8')
    locator, original, loaded, _ = formal.read_snapshot(tmp_path, graph)
    assert locator['checked_at'] == receipt['checked_at']
    monkeypatch.setattr(formal.lean_evidence, 'validate', lambda value, **kwargs: None)
    status = formal._formal_status(tmp_path, locator, loaded, original)
    assert status['status'] == 'checked' and formal._node_proof(node, status['status']) == 'not_checked'
    entries = formal.declaration_entries(tmp_path, name='Demo.n')
    assert len(entries) == 1 and entries[0]['verification']['proof_status'] == 'not_checked'


def test_explicit_document_routes_through_node_and_does_not_link_unreviewed(tmp_path, monkeypatch):
    """Scheduling is stubbed; no Lean or independent review is claimed here."""
    from pharos import blueprint
    from pharos.gateway import server
    from pharos.blueprint import checks
    from pharos.integrations import formal
    from pharos.request import CURRENT
    def no_create(*args, **kwargs):
        raise AssertionError('Lean compatibility check must use the supplied document')
    monkeypatch.setattr(blueprint, 'create_research_document', no_create)
    captured = {}
    def checked(root, **kwargs):
        captured.update(kwargs)
        return {'status':'verified', 'linked':False, 'node_id':'bp/exact', 'receipt':{'result':'receipt.json'}}
    monkeypatch.setattr(checks, 'check_blueprint_node', checked)
    token = CURRENT.set({'data_root':tmp_path, 'author':'test'})
    try:
        result = server.lean_check('lean/demo.lean', 'Demo.theorem', fact_id='1'*16,
                                   document='blueprint/research/one/doc.json')
        assert result['node_id'] == 'bp/exact' and result['linked'] is False
        assert result['correspondence_status'] == 'not_reviewed'
        assert result['correspondence_review']['status'] == 'not_requested'
        assert captured['document'] == 'blueprint/research/one/doc.json'
        assert captured['deadline'] is not None and captured['mode'] == 'proof'
        assert server.lean_review('1'*16)['status'] == 'error'
        assert formal.check_and_link(tmp_path, source='x', theorem='x', author='x')['status'] == 'unavailable'
    finally:
        CURRENT.reset(token)


def test_group_review_task_freezes_full_members_and_rejects_drift(tmp_path, monkeypatch):
    """End-to-end task protocol using explicit software stubs, not a model or Lean."""
    import hashlib
    from pharos import blueprint
    from pharos.core import FactGraph
    from pharos.core.factgraph import fact_content_digest
    from pharos.integrations import formal
    from pharos.service import ResearchService
    graph = FactGraph(tmp_path)
    fact_id = graph.add(author='test', statement='For every natural number n, n equals n.',
                        proof='Equality is reflexive for each natural number.')
    fact_raw = graph.get_raw(fact_id)
    fact_file = graph.files.resolve_fact(fact_id).path
    source_path = tmp_path / 'content.tex'
    source_path.write_text('\\begin{theorem} Reflexivity. \\end{theorem}', encoding='utf-8')
    lean = tmp_path / 'lean/Demo.lean'
    lean.parent.mkdir(parents=True)
    lean.write_text('theorem Demo.refl : True := True.intro', encoding='utf-8')
    receipt_path = tmp_path / 'formal/receipts/one.json'
    receipt_path.parent.mkdir(parents=True)
    receipt_path.write_text(json.dumps({'actual':'software stub', 'padding':'X'*262144}), encoding='utf-8')
    data = source_path.read_bytes()
    document = {'document_id':'doc', 'document_revision':'b'*64,
        'manifest':{'document_id':'doc'}, 'files':[{'path':'content.tex', 'sha256':hashlib.sha256(data).hexdigest()}],
        'problems':[], 'nodes':[{'node_id':'bp/exact', 'label':'theorem',
            'source':{'path':'content.tex', 'start':0, 'end':len(data), 'content_sha256':hashlib.sha256(data).hexdigest()},
            'statement_uses':[], 'proofs':[], 'lean_candidates':[{'name':'Demo.refl'}, {'name':'Demo.zero'}],
            'fact_binding':{'fact_id':fact_id, 'fact_content_sha256':fact_content_digest(fact_raw),
                'status':'candidate', 'basis':{'path':str(fact_file.relative_to(tmp_path)),
                                              'sha256':hashlib.sha256(fact_file.read_bytes()).hexdigest()}}}]}
    monkeypatch.setattr(blueprint, 'parse_document', lambda root, name, **kw: document)
    locator = {'graph_id':'1'*24, 'receipt_file':'formal/receipts/one.json',
        'receipt_sha256':hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
        'source':'lean/Demo.lean', 'source_sha256':hashlib.sha256(lean.read_bytes()).hexdigest()}
    node = {'name':'Demo.refl', 'module':'Demo', 'kind':'theorem', 'statement':'True', 'has_proof':True}
    receipt = {'status':'verified', 'proof_status':'verified', 'theorem':'Demo.refl', 'checked_at':'2026-01-01'}
    receipt2 = tmp_path / 'formal/receipts/two.json'
    receipt2.write_text('{"actual":"second software stub"}', encoding='utf-8')
    locator2 = {**locator, 'graph_id':'2'*24, 'receipt_file':'formal/receipts/two.json',
                'receipt_sha256':hashlib.sha256(receipt2.read_bytes()).hexdigest()}
    node2 = {**node, 'name':'Demo.zero', 'kind':'def', 'is_proposition':False, 'has_proof':False}
    snapshots = {'1'*24:(locator, locator, receipt, {'nodes':[node]}),
                 '2'*24:(locator2, locator2, receipt, {'nodes':[node2]})}
    monkeypatch.setattr(formal, 'read_snapshot', lambda root, gid: snapshots[gid])
    monkeypatch.setattr(formal, '_formal_status', lambda *args: {'freshness':'valid', 'status':'verified'})
    monkeypatch.setattr(formal, '_declaration_identity', lambda root, loc, rec, item:
                        ('Demo', ('c' if item['name'] == 'Demo.refl' else 'd') * 64))
    service = ResearchService(tmp_path)
    args = {'fact_id':fact_id, 'coverage':'exact',
        'source_scopes':[{'document':'manifest.json', 'node_id':'bp/exact', 'stage':'statement'}],
        'members':[{'graph_id':'1'*24, 'name':'Demo.refl'}, {'graph_id':'2'*24, 'name':'Demo.zero'}],
        'explanation':'The theorem expresses the complete reflexivity claim without extra assumptions.'}
    def call(name, values):
        return service.call(name, values, author='author', caller='author-run')
    incomplete = {**args, 'members':args['members'][:1]}
    assert 'complete registered declaration group' in call('lean_review', incomplete)['error']
    wrong_scope = {**args, 'source_scopes':[{'document':'manifest.json', 'node_id':'bp/exact',
                                            'stage':'proof', 'proof_id':'wrong'}]}
    assert 'Proof scope' in call('lean_review', wrong_scope)['error']
    pending = call('lean_review', args)
    assert pending['status'] == 'review_pending'
    assert len(json.dumps(pending,ensure_ascii=False)) < 100000
    evidence = json.loads(pending['task']['input']['proof'])['member_evidence']
    by_name = {item['member']['name']:item for item in evidence}
    assert by_name['Demo.refl']['proof_status'] == 'verified'
    assert by_name['Demo.zero']['proof_status'] == 'not_applicable'
    assert by_name['Demo.zero']['root_name'] == 'Demo.refl'
    assert by_name['Demo.zero']['root_status'] == 'verified'
    bound = next(m for m in pending['task']['input']['materials'] if m.get('graph_id') == '1'*24)
    assert bound['binding_kind'] == 'raw_sha256' and 'text' not in bound
    page = call('file_read', {'path':bound['path'], 'expected_sha256':bound['raw_sha256'], 'offset':0, 'limit':32})
    assert len(page['text']) == 32 and page['next_offset'] == 32
    from pharos.materials import TaskMaterials
    original_receipt = receipt_path.read_bytes()
    receipt_path.write_bytes(original_receipt + b'changed')
    with pytest.raises(ValueError, match='changed'):
        TaskMaterials(tmp_path).verified(pending['task'])
    with pytest.raises(ValueError):
        call('file_read', {'path':bound['path'], 'expected_sha256':bound['raw_sha256'], 'offset':0, 'limit':32})
    receipt_path.write_bytes(original_receipt)
    task_id = pending['task_id']
    provenance = {'source':'host_tool', 'harness':'stub', 'run_id':'independent-run', 'tool':'stub.spawn'}
    with pytest.raises(ValueError, match='authoring run'):
        call('task_start', {'task_id':task_id, 'provenance':{**provenance, 'run_id':'author-run'}})
    call('task_start', {'task_id':task_id, 'provenance':provenance})
    report = {'verdict':'correct', 'repair_hints':'', 'verification_report':{
        'summary':'The one formal declaration covers the entire stated claim.', 'critical_errors':[], 'gaps':[],
        'member_coverage':[{'module':'Demo','name':'Demo.refl','revision':'c'*64,'contribution':'The first part.'},
                           {'module':'Demo','name':'Demo.zero','revision':'d'*64,'contribution':'The second part.'}],
        'scope_explanation':'No added assumptions or missing direction.'}}
    result = call('review_complete', {'task_id':task_id, 'report':report,
        'provenance':{**provenance, 'receipt':{'run_id':'independent-run','output':report}}})
    assert result['accepted'] is True and result['status'] == 'reviewed'
    path = tmp_path / 'formal/blueprint/groups' / result['group_id'] / (result['record_revision'] + '.json')
    assert hashlib.sha256(path.read_bytes()).hexdigest() == result['record_revision']
    record = json.loads(path.read_bytes())
    assert {member['name'] for member in record['members']} == {'Demo.refl', 'Demo.zero'}
    assert record['source_scopes'] == args['source_scopes']
    assert record['correspondence']['review_file'] == result['review_file']
    # The same completed review cannot be applied to changed source bytes.
    source_path.write_text('changed', encoding='utf-8')
    with pytest.raises(ValueError):
        call('review_complete', {'task_id':task_id})


def test_fact_binding_review_is_exactly_statement_stage(tmp_path, monkeypatch):
    import hashlib
    from pharos.knowledge import blueprint as kb, groups
    fact=tmp_path/'fact.md'; fact.write_text('fact',encoding='utf-8')
    binding={'fact_id':'1'*16,'fact_content_sha256':'a'*64,
             'basis':{'path':'fact.md','sha256':hashlib.sha256(fact.read_bytes()).hexdigest()}}
    node={'node_id':'bp/current'}
    response={'verdict':'correct','verification_report':{'summary':'ok','critical_errors':[],'gaps':[]}}
    record={'fact_content_sha256':'a'*64,'_review':{'response':response},
            'source_scopes':[{'node_id':'bp/current','stage':'proof','proof_id':'p'}]}
    monkeypatch.setattr(groups,'list_group_records',lambda *a,**k:[record])
    monkeypatch.setattr(groups,'group_info',lambda *a,**k:{'freshness':'valid','correspondence_status':'matched','coverage':'partial'})
    assert kb.binding_confirmed(tmp_path,node,binding,'fact') is None
    record['source_scopes']=[{'node_id':'bp/current','stage':'statement'}]
    assert kb.binding_confirmed(tmp_path,node,binding,'fact') == 'partial'


def test_registered_broken_entry_can_be_repaired_with_exact_bytes(tmp_path, monkeypatch):
    import hashlib
    from pharos import blueprint
    from pharos.service import ResearchService
    (tmp_path/'web.tex').write_text('broken',encoding='utf-8')
    (tmp_path/'print.tex').write_text('print',encoding='utf-8')
    (tmp_path/'content.tex').write_text('content',encoding='utf-8')
    (tmp_path/'unrelated.tex').write_text('no',encoding='utf-8')
    manifest={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867',
              'entry':'content.tex','web_entry':'web.tex','print_entry':'print.tex'}
    (tmp_path/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
    monkeypatch.setattr(blueprint,'parse_document',lambda *a,**k: (_ for _ in ()).throw(RuntimeError('broken parser input')))
    svc=ResearchService(tmp_path)
    sha=hashlib.sha256((tmp_path/'web.tex').read_bytes()).hexdigest()
    assert svc.blueprint_source_write('manifest.json','web.tex','repaired',sha)['path']=='web.tex'
    with pytest.raises(ValueError,match='version conflict'):
        svc.blueprint_source_write('manifest.json','web.tex','bad',sha)
    with pytest.raises(ValueError,match='registered repairable'):
        svc.blueprint_source_write('manifest.json','unrelated.tex','bad',hashlib.sha256(b'no').hexdigest())


def test_resolved_external_root_is_visible_but_dependency_shell_is_not(tmp_path, monkeypatch):
    import hashlib
    from pharos.integrations import formal
    source=tmp_path/'Demo.lean'; source.write_text('import Mathlib',encoding='utf-8')
    receipt_path=tmp_path/'formal/receipts/library.json';receipt_path.parent.mkdir(parents=True)
    root={'name':'Mathlib.actual','module':'Mathlib.Foo','kind':'theorem','statement':'True','external':True}
    shell={'name':'Mathlib.boundary','module':'Mathlib.Bar','kind':'theorem','statement':'','external':True}
    receipt={'schema_version':2,'mode':'declaration','status':'checked','proof_status':'not_checked',
        'source':str(source),'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
        'result':str(receipt_path),'theorem':root['name'],'checked_at':'2026-01-01',
        'root_declaration':root,'dependencies':{'complete':True,'root':root['name'],'nodes':[root,shell],'edges':[]}}
    receipt_path.write_text(json.dumps(receipt),encoding='utf-8')
    monkeypatch.setattr(formal.lean_evidence,'validate',lambda value, **kwargs:None)
    entries=formal.declaration_entries(tmp_path,name='Mathlib.actual')
    assert len(entries)==1 and entries[0]['verification']['proof_status']=='not_checked'
    assert formal.declaration_entries(tmp_path,name='Mathlib.boundary')==[]
    assert not formal._resolved_declaration(shell,receipt['dependencies'],receipt)


def test_snapshot_hint_reads_only_bound_receipt_and_rechecks_its_bytes(tmp_path, monkeypatch):
    import hashlib
    from pharos.integrations import formal
    source=tmp_path/'Demo.lean';source.write_text('def Demo.x := 1',encoding='utf-8')
    path=tmp_path/'formal/receipts/check.json';path.parent.mkdir(parents=True)
    node={'name':'Demo.x','module':'Demo','kind':'def','statement':'Nat'}
    receipt={'schema_version':2,'mode':'declaration','status':'checked','proof_status':'not_checked',
             'source':str(source),'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
             'result':str(path),'theorem':'Demo.x','checked_at':'2026-01-01','root_declaration':node,
             'dependencies':{'root':'Demo.x','complete':True,'nodes':[node],'edges':[]}}
    path.write_text(json.dumps(receipt),encoding='utf-8');sha=hashlib.sha256(path.read_bytes()).hexdigest()
    gid=formal._graph_id(sha)
    hint={'receipt_file':'formal/receipts/check.json','receipt_sha256':sha,'source':'Demo.lean',
          'source_sha256':receipt['source_sha256']}
    def no_scan(*args,**kwargs):
        raise AssertionError('unrelated receipt scan')
    monkeypatch.setattr(formal,'snapshot_records',no_scan)
    assert formal.read_snapshot(tmp_path,gid,locator_hint=hint)[2] == receipt
    path.write_text('{}',encoding='utf-8')
    with pytest.raises(ValueError,match='invalid or unavailable'):
        formal.read_snapshot(tmp_path,gid,locator_hint=hint)


def test_missing_blueprint_and_markdown_only_do_not_offer_formal_paper(monkeypatch):
    from pharos import components
    monkeypatch.setattr(components,'module_specs',lambda:{})
    monkeypatch.setattr(components.Components,'_native_parser_status',staticmethod(lambda:{'available':True}))
    probe=components.Components()
    probe.status.update(paper_delivery={'available':True},markdown_pdf={'available':True},tex_pdf={'available':False})
    assert not probe.supports('paper_build') and not probe.supports('blueprint_check')
    assert probe.available('not_registered') is False


def test_standalone_lean_check_does_not_wait_for_blueprint_lock(tmp_path, monkeypatch):
    import threading
    from pharos.gateway import server
    from pharos.integrations import lean_check
    from pharos.platform import file_lock
    from pharos.request import CURRENT
    calls = []
    def standalone(root, **kwargs):
        calls.append((root, kwargs))
        return {'status': 'error', 'receipt': {'error': 'fixture Lean error'}}
    monkeypatch.setattr(lean_check, 'check_declaration', standalone)
    ready=threading.Event(); release=threading.Event()
    def holder():
        with file_lock(tmp_path/'.blueprint.lock'):
            ready.set(); release.wait(5)
    thread=threading.Thread(target=holder);thread.start();assert ready.wait(5)
    token=CURRENT.set({'data_root':tmp_path,'author':'test'})
    try:
        result=server.lean_check('lean/a.lean','Demo.a',timeout=0.1)
        assert result['receipt']['error'] == 'fixture Lean error'
        assert calls[0][0] == tmp_path
        assert calls[0][1]['theorem'] == 'Demo.a' and calls[0][1]['deadline'] is not None
        assert not (tmp_path / 'blueprint').exists()
    finally:
        CURRENT.reset(token);release.set();thread.join()


def test_bound_receipt_cache_rehashes_and_does_not_share_mutable_object(tmp_path, monkeypatch):
    import hashlib
    from pharos.integrations import formal_records as records
    p=tmp_path/'receipt.json';p.write_text('{"node":{"value":1}}',encoding='utf-8')
    sha=hashlib.sha256(p.read_bytes()).hexdigest()
    records._BOUND_CACHE.clear()
    calls=[]; original=records.json.loads
    def counted(value,*a,**k):
        calls.append(1);return original(value,*a,**k)
    monkeypatch.setattr(records.json,'loads',counted)
    first=records.read_bound_json(tmp_path,'receipt.json',sha)[1]
    first['node']['value']=99
    second=records.read_bound_json(tmp_path,'receipt.json',sha)[1]
    assert second['node']['value']==1 and len(calls)==1
    p.write_text('{"node":{"value":2}}',encoding='utf-8')
    with pytest.raises(ValueError,match='changed'):
        records.read_bound_json(tmp_path,'receipt.json',sha)


def test_adopted_historical_node_reads_only_exact_frozen_original(tmp_path, monkeypatch):
    import hashlib
    import sys
    from pharos.core.blueprint_identity import canonical_bytes, node_id
    from pharos.knowledge import blueprint as kb, groups
    data=b'\\begin{lemma}\\label{old} Original.\\end{lemma}'
    sha=hashlib.sha256(data).hexdigest(); snap=tmp_path/'formal/blueprint/snapshots'/sha
    snap.parent.mkdir(parents=True);snap.write_bytes(data)
    manifest={'entry':'content.tex','web_entry':'web.tex','print_entry':'print.tex'}
    parser={'id':'old-parser','version':'1'}
    files=[{'path':'content.tex','sha256':sha,'snapshot_path':str(snap.relative_to(tmp_path))}]
    revision=hashlib.sha256(canonical_bytes({'files':[{'path':'content.tex','sha256':sha}],'parser':parser,'manifest':manifest})).hexdigest()
    docid='cc5f5cc2-2e79-4880-a8f6-09c59c290867'; nid=node_id(docid,revision,'old')
    node={'node_id':nid,'label':'old','type':'lemma','source':{'path':'content.tex','start':0,'end':len(data),'content_sha256':sha},'lean_candidates':[{'name':'Untrusted'}]}
    doc={'document':'manifest.json','document_id':docid,'document_revision':revision,
         'manifest':manifest,'parser':parser,'files':files,'nodes':[node]}
    response={'verdict':'correct','verification_report':{'summary':'ok','critical_errors':[],'gaps':[]}}
    record={'source_scopes':[{'node_id':nid,'stage':'statement'}],'source_documents':[doc],'_review':{'response':response}}
    header=tmp_path/'formal/blueprint/groups'/('a'*64)/(('b'*64)+'.json');header.parent.mkdir(parents=True);header.write_text(json.dumps(record),encoding='utf-8')
    monkeypatch.setattr(groups,'read_group_record',lambda *a,**k:record)
    with monkeypatch.context() as no_writer:
        no_writer.setitem(sys.modules, 'pharos.blueprint', None)
        old=kb.read_node(tmp_path,node_id=nid)
    assert old['status']=='historical_snapshot' and old['source_text'].encode()==data
    assert 'lean_candidates' not in old and old['unresolved']
    snap.write_bytes(b'tampered')
    with pytest.raises(ValueError,match='unavailable or unresolved'):
        kb.read_node(tmp_path,node_id=nid)


def test_retired_single_root_writers_are_absent():
    from pharos.core import FactGraph
    from pharos.integrations import formal
    assert not hasattr(FactGraph,'set_verification')
    assert not hasattr(formal,'store_snapshot')


def test_cross_document_formal_build_fails_closed_before_graph_adapter(tmp_path):
    from pharos.orchestration.paper_delivery import _compile
    snapshot={'blueprint':{'build_projection':{'unresolved_external':[{'label':'external'}]}}}
    with pytest.raises(ValueError,match='Unresolved cross-document Blueprint dependencies'):
        _compile(tmp_path,tmp_path/'source.tex',snapshot,tmp_path/'output')


def test_blueprint_check_timeout_has_stage_and_durable_event(tmp_path, monkeypatch):
    from pharos.blueprint import checks
    from pharos.blueprint.document import BlueprintTimeout
    from pharos.request import CURRENT
    from pharos.service import ResearchService
    def timeout(*args,**kwargs):
        raise BlueprintTimeout('native_parse','native parse timed out')
    monkeypatch.setattr(checks,'check_blueprint_node',timeout)
    svc=ResearchService(tmp_path)
    token=CURRENT.set({'author':'test'})
    try:
        result=svc.blueprint_check('doc.json','bp/node','lean/x.lean','Demo.x',timeout=0.1,paper_only=False)
    finally:
        CURRENT.reset(token)
    assert result['status']=='timeout' and result['error']['stage']=='native_parse'
    path = tmp_path / result['diagnostic']['path']
    row = json.loads(path.read_bytes())['entries'][0]
    assert row['id'] == result['diagnostic']['id'] and row['stage'] == 'native_parse'
    assert not (tmp_path / 'global_memory').exists()


def test_paper_check_through_public_service_uses_private_receipts_and_no_shared_timeout(tmp_path, monkeypatch):
    from pharos.blueprint import checks
    from pharos.blueprint.document import BlueprintTimeout
    from pharos.service import ResearchService
    checked = []
    def run(root, **options):
        checked.append(options)
        if len(checked) == 2:
            raise BlueprintTimeout('native_parse', 'native parse timed out')
        return {'graph_id': 'fixture', 'receipt_file': 'formal/paper-receipts/fixture.json'}
    monkeypatch.setattr(checks, 'check_blueprint_node', run)
    service = ResearchService(tmp_path)
    args = {'document': 'paper.tex', 'node_id': 'bp/node', 'source': 'lean/x.lean',
            'theorem': 'Demo.x'}
    assert service.call('blueprint_check', args)['receipt_file'].startswith('formal/paper-receipts/')
    assert service.call('blueprint_check', args)['error']['stage'] == 'native_parse'
    assert [options['publish_declaration'] for options in checked] == [False, False]
    assert not (tmp_path / 'fact_graph').exists()
    assert not (tmp_path / 'global_memory').exists()


def test_registered_paper_cannot_opt_into_the_shared_lean_catalog(tmp_path):
    from pharos.service import ResearchService
    service = ResearchService(tmp_path)
    args = {'document': 'blueprint/papers/manuscript.tex', 'node_id': 'bp/node',
            'source': 'lean/x.lean', 'theorem': 'Demo.x', 'paper_only': False}
    with pytest.raises(ValueError, match='registered paper'):
        service.call('blueprint_check', args)
    result = service.call('lean_check', args)
    assert result['status'] == 'error' and 'registered paper' in result['error']
    assert not (tmp_path / 'formal').exists()


def test_bind_exact_historical_fact_changes_only_the_document(tmp_path, monkeypatch):
    import hashlib
    from pharos import blueprint
    from pharos.core import FactGraph
    from pharos.service import ResearchService
    graph = FactGraph(tmp_path)
    fact_id = graph.add(author='test', statement='Original statement', proof='Original proof')
    original = graph.files.resolve_fact(fact_id)
    raw = original.path.read_bytes()
    archive = graph.files.archived_materials / (hashlib.sha256(raw).hexdigest() + '.md')
    archive.parent.mkdir(parents=True)
    archive.write_bytes(raw)
    original.path.write_bytes(raw.replace(b'Original proof', b'Revised proof'))
    (graph.dir / '.write.lock').unlink()
    manifest = tmp_path / 'paper.tex.blueprint.json'
    manifest.write_bytes(b'{}')
    manifest_sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    monkeypatch.setattr(blueprint, 'parse_document', lambda *args: {
        'nodes': [{'label': 'result'}], 'files': [{'path': manifest.name, 'sha256': manifest_sha}]})
    service = ResearchService(tmp_path)
    result = service.call('blueprint_bind_fact', {
        'document': manifest.name, 'label': 'result', 'fact_id': fact_id,
        'revision': original.revision, 'expected_manifest_sha256': manifest_sha})
    binding = json.loads(manifest.read_bytes())['fact_bindings']['result']
    assert result['revision'] == binding['fact_content_sha256'] == original.revision
    assert binding['basis']['path'] == archive.relative_to(tmp_path).as_posix()
    assert service.call('fact_get', {'fact_id': fact_id, 'revision': original.revision,
                                     'with_proof': True})['proof'] == 'Original proof'
    assert graph.files.resolve_fact(fact_id).revision != original.revision
    assert not (graph.dir / '.write.lock').exists()
    manifest.unlink()
    assert service.call('fact_get', {'fact_id': fact_id, 'revision': original.revision,
                                     'with_proof': True})['proof'] == 'Original proof'


def test_blueprint_registration_cannot_publish_a_manifest_in_knowledge_storage(tmp_path):
    from pharos.blueprint import register_document
    path = tmp_path / 'fact_graph' / 'paper.tex'
    path.parent.mkdir()
    path.write_bytes(b'Unregistered file')
    with pytest.raises(PermissionError, match='Blueprint cannot write'):
        register_document(tmp_path, path)
    assert list(path.parent.iterdir()) == [path]


def test_paper_draft_edits_and_new_chapters_leave_default_blueprint_directory_stable(tmp_path, monkeypatch):
    import hashlib
    from pathlib import Path
    from pharos import blueprint
    from pharos.core.blueprint_identity import node_id
    from pharos.service import ResearchService
    service = ResearchService(tmp_path)
    def parse(root, path):
        manifest = json.loads(Path(path).read_bytes())
        ident = manifest['document_id']
        return {'document_id': ident, 'document_revision': 'a' * 64,
                'nodes': [{'node_id': node_id(ident, 'a' * 64, 'result'), 'label': 'result'}]}
    monkeypatch.setattr(blueprint, 'parse_document', parse)
    research = service.call('blueprint_document_create', {'lean_name': 'Demo.research'})
    before = service.call('fact_search', {'query': '', 'kind': 'blueprint_node'})
    task = service.call('task_create', {'goal': 'Paper draft fixture', 'kind': 'paper'})
    paper = service.call('blueprint_document_create', {'lean_name': 'Demo.paper', 'paper_task_id': task['task_id']})
    assert paper['manifest_path'].startswith('blueprint/papers/' + task['task_id'] + '/')
    document = paper['manifest_path']
    manifest_path = tmp_path / document
    manifest = json.loads(manifest_path.read_bytes())
    sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    chapter = (Path(document).parent / 'chapters/new.tex').as_posix()
    with pytest.raises(PermissionError, match='own manifest'):
        service.call('blueprint_source_write', {'document': document, 'path': chapter, 'text': 'New chapter'})
    with pytest.raises(PermissionError, match='read-only'):
        service.call('blueprint_sources_configure', {
            'document': document, 'expected_manifest_sha256': sha, 'editable_sources': [research['entry']]})
    service.call('blueprint_sources_configure', {'document': document, 'expected_manifest_sha256': sha,
                                                'editable_sources': [*manifest['editable_sources'], chapter]})
    written = service.call('blueprint_source_write', {'document': document, 'path': chapter, 'text': 'New chapter'})
    assert (tmp_path / chapter).read_text(encoding='utf-8') == 'New chapter'
    with pytest.raises(ValueError, match='requires its current expected_sha256'):
        service.call('blueprint_source_write', {'document': document, 'path': chapter, 'text': 'Unexpected overwrite'})
    service.call('blueprint_source_write', {'document': document, 'path': chapter,
                                           'text': 'Revised chapter', 'expected_sha256': written['sha256']})
    paper_node = node_id(paper['document_id'], 'a' * 64, 'result')
    assert service.call('fact_get', {'kind': 'blueprint_node', 'node_id': paper_node})['document'] == document
    assert service.call('fact_search', {'query': '', 'kind': 'blueprint_node'}) == before
    manifest_path.unlink()
    assert service.call('fact_search', {'query': '', 'kind': 'blueprint_node'}) == before


def test_group_member_status_distinguishes_prop_encoding_data_and_theorem(tmp_path,monkeypatch):
    from pharos.integrations import formal
    from pharos.knowledge import groups
    from pharos.core import FactGraph
    from pharos.core.factgraph import fact_content_digest
    fg=FactGraph(tmp_path)
    fid=fg.add(author='test',statement='A proposition and a data object.',proof='A complete written argument.')
    raw=fg.get_raw(fid)
    theorem={'name':'T','is_proposition':True,'has_proof':True}
    proposition={'name':'P','is_proposition':False,'is_statement_definition':True,'has_proof':False}
    data={'name':'D','is_proposition':False,'is_statement_definition':False,'has_proof':False}
    members=[{'module':'M','name':n['name'],'revision':'a'*64,'graph_id':str(i)*24,'receipt_sha256':'b'*64} for i,n in enumerate([theorem,proposition,data],1)]
    record={'group_id':'c'*64,'record_revision':'d'*64,'fact_id':fid,'fact_content_sha256':fact_content_digest(raw),
            'source_scopes':[],'members':members,'_review':None,'correspondence':{},
            '_member_evidence':[{'member':m,'node':n,'locator':{},'receipt':{'theorem':'T','proof_status':'verified'},'original':{}}
                                for m,n in zip(members,[theorem,proposition,data])]}
    monkeypatch.setattr(formal,'_formal_status',lambda *a,**k:{'freshness':'valid','status':'verified'})
    info=groups.group_info(tmp_path,record)
    assert info['formal_proof_status']=='unproved'
    statuses={x['name']:x['proof_status'] for x in info['member_proofs']}
    assert statuses=={'T':'verified','P':'unproved','D':'not_applicable'}
    assert all(x['root_name']=='T' and x['root_proof_status']=='verified' for x in info['member_proofs'])
    assert formal._node_proof(data,'checked')=='not_applicable'

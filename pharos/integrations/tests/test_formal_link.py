"""Evidence must come from a fresh check and match the reviewed fact and source."""
import hashlib
import json
from pathlib import Path

import pytest

from pharos.core import FactGraph
from pharos.gateway import server
from pharos.integrations import formal, lean, lean_environment
from pharos.request import CURRENT, ReviewPending
from pharos.integrations.tests import evidence


@pytest.fixture
def setup(tmp_path, monkeypatch):
    source = tmp_path / "formal/Proof.lean"
    source.parent.mkdir()
    source.write_text("theorem demo : True := by trivial\n", encoding="utf-8")
    config = evidence.environment(tmp_path, monkeypatch)
    environment = config[-1]
    calls = []
    def check(path, project, **kwargs):
        calls.append(kwargs)
        export = {'root': kwargs['theorem'], 'complete': True, 'scope': 'test', 'edges': [],
                  'nodes': [{'name': kwargs['theorem'], 'statement': 'True', 'kind': 'theorem',
                             'external': False, 'module': '<current-source>'}]}
        receipt = evidence.receipt(path, kwargs['result_file'], kwargs['theorem'], config, export,
                                   proved=kwargs.get('mode') != 'statement')
        receipt['mode'] = kwargs['mode']
        kwargs["result_file"].parent.mkdir(parents=True, exist_ok=True)
        kwargs["result_file"].write_text(json.dumps(receipt), encoding="utf-8")
        return receipt
    monkeypatch.setattr(lean, 'check_file', check)
    from pharos import blueprint
    view={'nodes':[{'node_id':'bp/fixture','lean_candidates':[{'name':'demo'}], 'proofs':[]}],
          'document_revision':'a'*64, 'problems':[]}
    monkeypatch.setattr(blueprint,'parse_document',lambda *args,**kwargs:view)
    monkeypatch.setattr(server, "_verify", evidence.correct)
    token = CURRENT.set({'data_root': tmp_path, 'author': 'researcher', 'seen': set(),
                         'config': {'lean_project': str(tmp_path / 'lake')}})
    try:
        fact_id = server.fact_submit("The demo statement", "The complete test proof")["fact_id"]
        yield tmp_path, source, fact_id, calls, environment
    finally:
        CURRENT.reset(token)


def link(setup):
    root, source, fact_id, calls, _ = setup
    return server.lean_check("formal/Proof.lean", "demo", fact_id=fact_id,
                             correspondence="demo states True; this test claim uses exactly that proposition",
                             document="fixture", node_id="bp/fixture", paper_only=False)


def test_fresh_named_check_is_linked_and_queryable(setup):
    root, source, fact_id, calls, _ = setup
    out = link(setup)
    assert out['status'] == 'verified' and not out['linked']
    assert out['correspondence_status'] == 'not_reviewed' and calls[0]['capture_dependencies']
    node = server.fact_get(graph_id=out['graph_id'], name='demo')
    assert node['verification']['status'] == 'verified'
    assert server.fact_get(fact_id, fields=['verification'])['verification']['level'] == 'model_review'
    assert server.fact_search('demo', kind='fact', verification='lean')['results'] == []



def test_check_without_fact_does_not_bypass_model_review(setup):
    root, source, fact_id, calls, _ = setup
    before = FactGraph(root).list()
    out = server.lean_check("formal/Proof.lean", "demo")
    assert out["status"] == "verified" and not out["linked"]
    assert out["document"] is None and not (root / "blueprint").exists()
    assert (root / out["receipt_file"]).is_file()
    assert (root / "fact_graph" / "lean_dependencies" / (out["graph_id"] + ".json")).is_file()
    assert server.fact_get(graph_id=out["graph_id"], name="demo")["verification"]["status"] == "verified"
    assert FactGraph(root).list() == before
    assert server.fact_get(fact_id, fields=['verification'])["verification"]["level"] == "model_review"


def test_paper_check_requires_the_exact_receipt_locator(setup):
    root, source, _, calls, _ = setup
    out = server.lean_check("formal/Proof.lean", "demo", document="fixture", node_id="bp/fixture")
    assert out["status"] == "verified"
    assert calls[0]["read_only_project"] is True
    receipt_path = root / out["receipt_file"]
    assert receipt_path.parent == root / "formal" / "paper-receipts"
    assert not (root / "fact_graph" / "lean_dependencies").exists()
    assert not list(formal.snapshot_records(root))
    with pytest.raises(ValueError, match="Unknown graph_id"):
        formal.read_snapshot(root, out["graph_id"])
    _, _, receipt, _ = formal.read_snapshot(root, out["graph_id"], locator_hint=out, allow_index_fallback=False)
    assert receipt["source"] == str(source)
    public = server.lean_check("formal/Proof.lean", "demo")
    assert calls[1]["read_only_project"] is False
    bad_hint = {**public, "receipt_sha256": "0" * 64}
    with pytest.raises(ValueError, match="invalid or unavailable"):
        formal.read_snapshot(root, public["graph_id"], locator_hint=bad_hint, allow_index_fallback=False)


def test_public_build_summary_preserves_full_saved_receipt_and_review_materials(setup, monkeypatch):
    root,source,_,_,_=setup
    original_check=lean.check_file;captured={}
    def check(*args,**kwargs):
        receipt=original_check(*args,**kwargs)
        receipt['dependency_manifest']['large_fixture']=['large']*5000
        receipt['owned_build']={'configuration_sha256':'fixture','modules':[], 'external_inputs':['large']*5000}
        kwargs['result_file'].write_text(json.dumps(receipt),encoding='utf-8')
        captured['original']=kwargs['result_file'].read_bytes()
        return receipt
    monkeypatch.setattr(lean,'check_file',check)
    out=link(setup)
    assert out['status']=='verified' and not out['linked']
    assert Path(out['receipt']['result']).read_bytes()==captured['original']
    assert 'dependency_manifest' not in out['receipt'] and 'dependencies' not in out['receipt']
    assert out['receipt']['owned_build']['summary'] is True
    assert len(json.dumps(out))*10<len(captured['original'])
    assert hashlib.sha256(captured['original']).hexdigest()==out['receipt_sha256']



def test_unknown_fact_missing_correspondence_and_escape_never_run_lean(setup):
    _, _, fact_id, calls, _ = setup
    # Formal checking is independent of prose association; neither caller text
    # nor a missing/unknown fact can create a reviewed correspondence.
    for fid in ('0'*16, fact_id):
        out = server.lean_check('formal/Proof.lean','demo',fact_id=fid,document='fixture',node_id='bp/fixture')
        assert out['status']=='verified' and not out['linked'] and out['correspondence_status']=='not_reviewed'
    before=len(calls)
    assert server.lean_check('../escape.lean','demo',document='fixture',node_id='bp/fixture')['status']=='error'
    assert server.lean_check('formal/Proof.lean','demo',timeout=10000)['status']=='error'
    assert len(calls)==before



@pytest.mark.parametrize("changed", ["source", "receipt", "fact", "environment", "imported_artifact"])
def test_changed_inputs_cannot_keep_the_lean_level(setup, changed):
    root, source, fact_id, _, environment = setup
    out = link(setup)
    if changed == 'source': source.write_text('changed source',encoding='utf-8')
    elif changed == 'receipt': Path(out['receipt']['result']).write_text('{}',encoding='utf-8')
    elif changed == 'fact':
        path=FactGraph(root)._path(fact_id);path.write_text(path.read_text(encoding='utf-8').replace('The demo statement','Changed statement'),encoding='utf-8')
    elif changed == 'imported_artifact': (root/'lake/.lake/build/lib/lean/DemoImport.olean').write_bytes(b'changed dependency')
    else: environment['lean_toolchain']='new pin'
    value=server.fact_get(graph_id=out['graph_id'],name='demo')
    if changed == 'fact':
        assert value['verification']['status']=='verified'  # independent kernel evidence
    else:
        assert 'error' in value or value['verification']['status']=='stale'
    assert server.fact_search('demo',kind='fact',verification='lean')['results']==[]



def test_mutable_bibliography_does_not_invalidate_theorem_evidence(setup):
    root, _, fact_id, _, _ = setup
    out=link(setup)
    FactGraph(root).set_external_refs(fact_id,[{'key':'ref','title':'Bibliography correction'}])
    assert server.fact_get(graph_id=out['graph_id'],name='demo')['verification']['status']=='verified'
    assert server.fact_get(fact_id,fields=['verification'])['verification']['level']=='model_review'



def test_failed_check_does_not_replace_valid_evidence(setup, monkeypatch):
    root, _, fact_id, _, _ = setup
    link(setup)
    original = FactGraph(root).verification_record(fact_id)
    monkeypatch.setattr(lean, "check_file", lambda *args, **kwargs: {"status": "error", "error": "Lean rejected proof"})
    result = link(setup)
    assert result["status"] == "error" and not result["linked"]
    assert FactGraph(root).verification_record(fact_id) == original


def test_revocation_during_kernel_check_prevents_attachment(setup, monkeypatch):
    root, _, fact_id, _, _ = setup
    check=lean.check_file
    def check_then_revoke(*args,**kwargs):
        receipt=check(*args,**kwargs);FactGraph(root).revoke(fact_id,'test concurrent revocation');return receipt
    monkeypatch.setattr(lean,'check_file',check_then_revoke)
    result=link(setup)
    assert result['status']=='verified' and not result['linked']
    assert FactGraph(root).verification_record(fact_id) is None
    assert server.fact_get(graph_id=result['graph_id'],name='demo')['verification']['status']=='verified'



def test_unproved_matching_statement_gets_lean_but_never_lean_proved(setup):
    _,source,fid,_,_=setup
    source.write_text('def demo : Prop := True\n',encoding='utf-8')
    out=server.lean_statement('formal/Proof.lean','demo',fact_id=fid,correspondence='Exact True statement',
                              document='fixture',node_id='bp/fixture',paper_only=False)
    assert out['status']=='formalized' and not out['linked']
    node=server.fact_get(graph_id=out['graph_id'],name='demo')['node']
    assert node['verification']['proof_status']=='unproved' and node['definition_body']=='True'
    assert server.fact_search('demo',kind='fact',verification='lean_proved')['results']==[]



def test_actual_proof_and_matching_statement_get_lean_proved(setup):
    out=link(setup)
    assert out['status']=='verified' and not out['linked']
    assert server.fact_get(graph_id=out['graph_id'],name='demo')['node']['verification']['proof_status']=='verified'
    # Kernel proof alone never promotes Chinese correspondence.
    assert server.fact_search('demo',kind='fact',verification='lean_proved')['results']==[]



@pytest.mark.parametrize('change', ['fact_metadata', 'association_bytes', 'none'])
def test_deferred_correspondence_publishes_only_the_reviewed_input_versions(blueprint_group, monkeypatch, change):
    group=blueprint_group;tid=start_group_review(group)
    if change=='fact_metadata':
        FactGraph(group['tmp_path']).set_external_refs(group['fid'],[{'key':'changed bibliography'}])
    elif change=='association_bytes':
        group['receipt'].write_text('changed receipt bytes',encoding='utf-8')
    try:result=complete_group_review(group,tid)
    except (ValueError,KeyError,OSError):result={'accepted':False}
    if change=='none':
        assert result['accepted'] and result['status']=='reviewed'
        path=group['tmp_path']/'formal/blueprint/groups'/result['group_id']/(result['record_revision']+'.json')
        record=json.loads(path.read_bytes())
        assert hashlib.sha256(path.read_bytes()).hexdigest()==result['record_revision']
        assert record['source_scopes']==group['args']['source_scopes']
    else:
        assert not result.get('accepted',False)
        assert not list((group['tmp_path']/'formal/blueprint/groups').glob('**/*.json'))


def test_explicit_receipt_locator_is_rechecked_before_review_publication(blueprint_group, monkeypatch):
    group = blueprint_group
    original = formal.read_snapshot
    calls = []

    def requires_locator(root, graph_id, *, locator_hint, allow_index_fallback):
        assert not allow_index_fallback
        assert locator_hint["receipt_sha256"] == group["locator"]["receipt_sha256"]
        calls.append(graph_id)
        return original(root, graph_id)

    monkeypatch.setattr(formal, "read_snapshot", requires_locator)
    group["args"]["members"][0].update(group["locator"])
    tid = start_group_review(group)
    assert complete_group_review(group, tid)["accepted"]
    assert len(calls) >= 3



def test_filter_and_evidence_reject_the_same_wrong_review_method(tmp_path, monkeypatch):
    from pharos.integrations.formal_records import check_review_binding
    from pharos.tests.test_blueprint_knowledge import group_fixture,reviewed
    from pharos.knowledge import groups
    with pytest.raises(ValueError):
        check_review_binding({'method':'caller_annotation','bindings':{},'coverage':'exact'},
                             {'fact_content_sha256':'a','source_sha256':'b','receipt_sha256':'c','theorem':'x','correspondence':{'coverage':'exact'}})
    fid,record=group_fixture(tmp_path,monkeypatch);revision=reviewed(tmp_path,record,True)
    valid=groups.read_group_record(tmp_path,record['group_id'],revision)
    path=tmp_path/valid['correspondence']['review_file'];path.write_bytes(path.read_bytes()+b' ')
    with pytest.raises(ValueError,match='bytes changed'):
        groups.read_group_record(tmp_path,record['group_id'],revision)
    assert groups.fact_verification(tmp_path,fid)['level']!='lean'



def test_statement_only_reads_the_bound_check_without_opening_a_chinese_review(setup, monkeypatch):
    _,source,fid,calls,_=setup
    source.write_text('def demo : Prop := True\n',encoding='utf-8')
    out=server.lean_statement('formal/Proof.lean','demo',fact_id=fid,document='fixture',
                              node_id='bp/fixture',paper_only=False)
    def forbidden(*args,**kwargs):
        pytest.fail('Reading a formal declaration cannot depend on unrelated Chinese review')
    monkeypatch.setattr(formal,'verification_info',forbidden)
    row=server.fact_get(graph_id=out['graph_id'],name='demo',fields=['statement'])
    assert row=={'statement':'True'} and len(calls)==1



def test_caller_text_alone_never_grants_correspondence(setup):
    _,_,fid,_,_=setup
    out=server.lean_check('formal/Proof.lean','demo',fact_id=fid,correspondence='对应',review_correspondence=False,document='fixture',node_id='bp/fixture')
    assert out['status']=='verified' and not out['linked'] and out['correspondence_status']=='not_reviewed'
    assert server.fact_search('demo',kind='fact',verification='lean')['results']==[]



def test_reviewer_receives_original_target_definitions_source_and_frozen_binding(blueprint_group, monkeypatch):
    group=blueprint_group
    pending=group['call']('lean_review',group['args'])
    assert pending['status']=='review_pending'
    packet=json.loads(pending['task']['input']['proof'])
    assert packet['fact_statement']=='n equals n'
    assert packet['member_evidence'][0]['declaration']['statement']=='True'
    assert packet['member_evidence'][0]['declaration']['expanded_statement']=='True'
    assert packet['member_evidence'][0]['owned_definitions'][0]['definition_body']=='True'
    assert packet['bindings']['members'][0]['receipt_sha256']==group['sha'](group['receipt'])
    assert packet['bindings']['source_scopes']==group['args']['source_scopes']
    paths={str(item.get('path') or '').replace('\\','/') for item in pending['task']['input']['materials']}
    assert {'content.tex','lean/Demo.lean','formal/receipts/check.json'} <= paths



@pytest.mark.parametrize('response', [
    {'verdict': 'correct'},
    {'verdict': 'correct', 'verification_report': {'summary': 'ok', 'critical_errors': [], 'gaps': ['missing hypotheses']}},
    {'verdict': 'correct', 'verification_report': {'summary': '', 'critical_errors': [], 'gaps': []}},
    {'verdict': 'wrong', 'verification_report': {'summary': 'True is unrelated or covers only one conjunct',
                                               'critical_errors': [], 'gaps': []}},
    [], None,
])
def test_missing_inconsistent_or_negative_review_does_not_promote(blueprint_group, monkeypatch, response):
    group=blueprint_group;tid=start_group_review(group)
    assert not formal._accepted(response)
    try:
        result=group['call']('review_complete',{'task_id':tid,'report':response,'provenance':{
            **group['provenance'],'receipt':{'run_id':'independent-run','output':response}}})
    except (ValueError,KeyError,TypeError):result={'accepted':False}
    assert not result.get('accepted',False)
    assert not list((group['tmp_path']/'formal/blueprint/groups').glob('**/*.json'))



@pytest.mark.parametrize('coverage', ['partial', 'direction', 'conditional'])
def test_limited_correspondence_never_grants_exact_label(tmp_path, monkeypatch, coverage):
    from pharos.tests.test_blueprint_knowledge import group_fixture,put
    from pharos.knowledge import groups
    fid,record=group_fixture(tmp_path,monkeypatch)
    response={'verdict':'correct','verification_report':{'summary':'partial','critical_errors':[],'gaps':[]}}
    review={'bindings':groups.review_bindings(record),'coverage':coverage,'response':response}
    name,sha=put(tmp_path,'formal/reviews/{sha}.json',review)
    record={**record,'correspondence':{'coverage':coverage,'review_file':name,'review_sha256':sha}}
    _,rev=put(tmp_path,f"formal/blueprint/groups/{record['group_id']}/{{sha}}.json",record)
    current=groups.group_info(tmp_path,groups.read_group_record(tmp_path,record['group_id'],rev))
    assert current['coverage']==coverage and current['level']=='model_review'
    assert current['proof_status'] in {'partial','conditional'}



def test_review_outage_preserves_kernel_evidence_and_can_be_retried(blueprint_group, monkeypatch):
    group=blueprint_group;first=group['call']('lean_review',group['args'])
    assert first['status']=='review_pending'
    group['call']('task_cancel',{'task_id':first['task_id']})
    assert formal.read_snapshot(group['tmp_path'],'1'*24)[2]['status']=='verified'
    continued=group['call']('task_continue',{'task_id':first['task_id'],'message':'Retry the same frozen group review.'})
    tid=continued['task_id']
    group['call']('task_start',{'task_id':tid,'provenance':group['provenance']})
    result=complete_group_review(group,tid)
    assert result['accepted'] and result['status']=='reviewed'



@pytest.mark.parametrize('change', ['source', 'dependency', 'revocation', 'new_check'])
def test_change_during_review_cannot_attach_old_verdict(blueprint_group, monkeypatch, change):
    group=blueprint_group;tid=start_group_review(group)
    if change=='source':group['lean_path'].write_text('changed source',encoding='utf-8')
    elif change=='dependency':group['dep'].write_bytes(b'changed dependency')
    elif change=='revocation':FactGraph(group['tmp_path']).revoke(group['fid'],'test concurrent revocation')
    else:
        # A separately created check is not a member of the frozen group.
        new=group['tmp_path']/'formal/receipts/new.json';new.write_text('separate check',encoding='utf-8')
    try:result=complete_group_review(group,tid)
    except (ValueError,KeyError,OSError):result={'accepted':False}
    if change=='new_check':
        assert result['accepted']
        path=group['tmp_path']/'formal/blueprint/groups'/result['group_id']/(result['record_revision']+'.json')
        assert [m['name'] for m in json.loads(path.read_bytes())['members']]==['Demo.refl']
    else:
        assert not result.get('accepted',False)
        assert not list((group['tmp_path']/'formal/blueprint/groups').glob('**/*.json'))



def test_legacy_association_retains_history_but_does_not_claim_new_checks(setup):
    from pharos.core.factgraph import fact_content_digest
    root,_,fid,_,_=setup
    out=link(setup);receipt=json.loads(Path(out['receipt']['result']).read_bytes())
    record={key:receipt.get(key) for key in ('status','source_sha256','theorem','declaration','axioms','checked_at','lean_version')}
    record.update(schema_version=1,fact_id=fid,fact_content_sha256=fact_content_digest(FactGraph(root).get_raw(fid)),
                  source='formal/Proof.lean',receipt_file=Path(receipt['result']).relative_to(root).as_posix(),
                  receipt_sha256=hashlib.sha256(Path(receipt['result']).read_bytes()).hexdigest(),correspondence={})
    path=root/'fact_graph/verification'/f'{fid}.json';path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(record),encoding='utf-8')  # historical read-only fixture, not an active writer
    info=formal.verification_info(root,fid)
    assert info['lean_status']=='legacy_evidence' and info['freshness']=='untracked_legacy'
    assert info['formalization']['receipt_file'].replace('\\','/')==record['receipt_file']
    assert server.fact_search('demo',kind='fact',verification='lean')['results']==[]



def test_publication_reuses_reads_but_validates_before_and_after_reviewer(blueprint_group, monkeypatch):
    group=blueprint_group;original=formal._formal_status;caches=[]
    def tracked(*args):
        cache=CURRENT.get().get('readonly_evidence_cache');assert isinstance(cache,dict)
        cache['sentinel']=True;caches.append(cache)
        return original(*args)
    monkeypatch.setattr(formal,'_formal_status',tracked)
    tid=start_group_review(group)
    assert caches and all(not cache for cache in caches)
    before=len(caches);out=complete_group_review(group,tid)
    assert out['accepted'] and len(caches)>=before+2
    assert all(not cache for cache in caches) and len({id(cache) for cache in caches})==len(caches)



@pytest.mark.parametrize('outcome', ['return', 'error', 'pending'])
def test_callback_changes_cannot_reuse_publication_or_callback_cache(blueprint_group, monkeypatch, outcome):
    group=blueprint_group;tid=start_group_review(group)
    # An independently dispatched host may finish, fail or remain pending while
    # actual Lean input bytes change. A prior positive read cannot authorize it.
    cache={'positive':True};token=CURRENT.set({'readonly_evidence_cache':cache})
    try:
        group['dep'].write_bytes(b'changed during independent review')
        if outcome=='return':
            try:result=complete_group_review(group,tid)
            except (ValueError,KeyError,OSError):result={'accepted':False}
            assert not result.get('accepted',False)
        elif outcome=='error':
            group['call']('task_cancel',{'task_id':tid})
        else:
            assert group['call']('task_get',{'task_id':tid})['status']=='running'
        assert formal._formal_status(group['tmp_path'],group['locator'])['freshness']=='stale'
        assert not list((group['tmp_path']/'formal/blueprint/groups').glob('**/*.json'))
    finally:CURRENT.reset(token)



def test_standalone_review_discards_an_existing_positive_read_cache(blueprint_group, monkeypatch):
    group=blueprint_group
    first=group['call']('lean_review',group['args']);assert first['status']=='review_pending'
    group['dep'].write_bytes(b'changed after initial positive review preparation')
    result=group['call']('lean_review',group['args'])
    assert result.get('status')=='error' or 'error' in result
    assert not list((group['tmp_path']/'formal/blueprint/groups').glob('**/*.json'))



def test_publication_cache_does_not_escape_to_a_later_read(blueprint_group):
    group=blueprint_group;tid=start_group_review(group);out=complete_group_review(group,tid)
    assert out['accepted'] and CURRENT.get() is None
    original=group['receipt'].read_bytes()
    group['dep'].write_bytes(b'changed after publication')
    assert formal._formal_status(group['tmp_path'],group['locator'])['freshness']=='stale'
    assert group['receipt'].read_bytes()==original



@pytest.fixture
def blueprint_group(tmp_path, monkeypatch):
    """Explicit software fixture for the real group/task protocol; no Lean/model is run."""
    from pharos import blueprint
    from pharos.core.factgraph import fact_content_digest
    from pharos.service import ResearchService
    graph=FactGraph(tmp_path);fid=graph.add(author='fixture',statement='n equals n',proof='Reflexivity')
    fact=graph.files.resolve_fact(fid).path
    source=tmp_path/'content.tex';source.write_text(r'\begin{theorem} Reflexivity. \end{theorem}',encoding='utf-8')
    lean_path=tmp_path/'lean/Demo.lean';lean_path.parent.mkdir();lean_path.write_text('theorem Demo.refl : True := True.intro',encoding='utf-8')
    dep=tmp_path/'Demo.olean';dep.write_bytes(b'original dependency')
    receipt=tmp_path/'formal/receipts/check.json';receipt.parent.mkdir(parents=True);receipt.write_text('{"fixture":"software"}',encoding='utf-8')
    sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    data=source.read_bytes();node={'name':'Demo.refl','module':'Demo','kind':'theorem','statement':'True','expanded_statement':'True','has_proof':True}
    definition={'name':'Demo.Property','module':'Demo','kind':'definition','statement':'Prop','definition_body':'True','external':False}
    view={'document_id':'doc','document_revision':'b'*64,'manifest':{'document_id':'doc'},
          'files':[{'path':'content.tex','sha256':sha(source)}],'problems':[],
          'nodes':[{'node_id':'bp/exact','label':'theorem','source':{'path':'content.tex','start':0,'end':len(data),
          'content_sha256':sha(source)},'statement_uses':[],'proofs':[],'lean_candidates':[{'name':'Demo.refl'}],
          'fact_binding':{'fact_id':fid,'fact_content_sha256':fact_content_digest(graph.get_raw(fid)),
          'status':'candidate','basis':{'path':fact.relative_to(tmp_path).as_posix(),'sha256':sha(fact)}}}]}
    monkeypatch.setattr(blueprint,'parse_document',lambda *a,**kw:view)
    locator={'graph_id':'1'*24,'receipt_file':'formal/receipts/check.json','receipt_sha256':sha(receipt),
             'source':'lean/Demo.lean','source_sha256':sha(lean_path)}
    saved={'status':'verified','proof_status':'verified','theorem':'Demo.refl','checked_at':'original'}
    monkeypatch.setattr(formal,'read_snapshot',lambda root,gid:(locator,locator,saved,{'nodes':[node,definition],
        'edges':[{'source':'Demo.refl','target':'Demo.Property','kind':'type_reference'}]}))
    original_dep=sha(dep)
    monkeypatch.setattr(formal,'_formal_status',lambda *a:{'freshness':'valid' if sha(dep)==original_dep else 'stale','status':'verified'})
    monkeypatch.setattr(formal,'_declaration_identity',lambda *a:('Demo','c'*64))
    service=ResearchService(tmp_path)
    def call(name,args):return service.call(name,args,author='writer',caller='writer-run')
    args={'fact_id':fid,'coverage':'exact','source_scopes':[{'document':'manifest.json','node_id':'bp/exact','stage':'statement'}],
          'members':[{'graph_id':'1'*24,'name':'Demo.refl'}],'explanation':'Complete exact statement.'}
    provenance={'source':'host_tool','harness':'stub','run_id':'independent-run','tool':'stub.spawn'}
    report={'verdict':'correct','repair_hints':'','verification_report':{'summary':'Complete scope',
            'critical_errors':[],'gaps':[],'member_coverage':[{'module':'Demo','name':'Demo.refl',
            'revision':'c'*64,'contribution':'The complete statement.'}],'scope_explanation':'No missing direction.'}}
    return locals()


def start_group_review(group):
    pending=group['call']('lean_review',group['args'])
    assert pending['status']=='review_pending'
    group['call']('task_start',{'task_id':pending['task_id'],'provenance':group['provenance']})
    return pending['task_id']


def complete_group_review(group,tid,report=None):
    report=group['report'] if report is None else report
    return group['call']('review_complete',{'task_id':tid,'report':report,
        'provenance':{**group['provenance'],'receipt':{'run_id':'independent-run','output':report}}})

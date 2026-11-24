"""All compiler outputs and reviewer identities here are software stubs, never real review."""
import copy,json,shutil,sys
from pathlib import Path
import pytest
from pypdf import PdfWriter
from pharos.service import ResearchService
from pharos.orchestration import paper
from pharos.orchestration.paper_structure import ASSETS


def call(app, tool, arguments, caller='author-run'):
    return app.call(tool, arguments, author='software-fixture', caller=caller)


@pytest.fixture(scope='module')
def built(tmp_path_factory):
    tmp_path=tmp_path_factory.mktemp('blueprint-paper-gates')
    monkeypatch=pytest.MonkeyPatch()
    app=ResearchService(tmp_path)
    shutil.copytree(ASSETS,tmp_path/'src')
    def fake_compile(engine,cwd,main,**kwargs):
        writer=PdfWriter()
        for _ in range(2): writer.add_blank_page(width=420,height=595)
        with (cwd/Path(main).with_suffix('.pdf').name).open('wb') as stream: writer.write(stream)
        source=Path(kwargs['source_directory'])/main
        (cwd/Path(main).with_suffix('.fls').name).write_text('PWD '+str(source.parent)+'\nINPUT '+str(source)+'\n',encoding='utf-8')
    def fake_web(entry,output,**kwargs):
        output.mkdir(parents=True)
        for name in ['index.html','dep_graph_document.html']:
            (output/name).write_text('SOFTWARE BUILD STUB',encoding='utf-8')
        return {'scope':'software stub'}
    monkeypatch.setattr(paper,'tex_engine',lambda:sys.executable)
    monkeypatch.setattr(paper,'tex_compile',fake_compile)
    monkeypatch.setattr(paper,'blueprint_web',fake_web)
    task=call(app,'task_create',{'goal':'Software-only Blueprint gate fixture','kind':'paper'})
    build=call(app,'paper_build',{'task_id':task['task_id'],'source':'src/content.tex'})
    record=json.loads((tmp_path/build['build_record']).read_text(encoding='utf-8'))
    yield app,task,build,record
    monkeypatch.undo()


def packet(built):
    _,_,build,record=built
    report={k:record[k] for k in ('build_id','policy_sha256','source_fingerprint','document_revision','pdf_sha256')}
    source=build['structure']['nodes'][0]['source']
    report.update(schema_version=3,verdict='pass',summary='Software stub, not real review.',issues=[],
        formalization={'manuscript_claim':{'level':'ordinary','scope':'Software fixture makes no stronger formalization claim.',
            'sources':[{k:source[k] for k in ('path','start','end','content_sha256')}]},'statement_audits':[]},route_audits=[],
        checks={k:True for k in ('mathematics','structure','references','pdf')},checked_pages=[1,2],
        nodes={n['node_id']:{'passed':True,'scope':'software stub'} for n in build['structure']['nodes']})
    return report


def test_build_reads_an_already_registered_research_source_without_reclassifying_it(built):
    from pharos.blueprint import register_document
    from pharos.blueprint.registry import is_paper_document
    app, task, _, _ = built
    source = 'research/content.tex'
    shutil.copytree(ASSETS, app.root / 'research')
    register_document(app.root, source)
    before = call(app, 'fact_search', {'query': '', 'kind': 'blueprint_node'})
    assert before['results'] and not is_paper_document(app.root, source)
    built_from_research = call(app, 'paper_build', {'task_id': task['task_id'], 'source': source})
    build_record = json.loads((app.root / built_from_research['build_record']).read_bytes())
    assert build_record['document_role'] == 'reference_source'
    assert not is_paper_document(app.root, source)
    assert call(app, 'fact_search', {'query': '', 'kind': 'blueprint_node'}) == before


def test_deep_paper_build_stages_at_the_data_root_without_exposing_staged_manifests(built, monkeypatch):
    from hashlib import sha256

    app, task, _, _ = built
    draft = call(app, 'blueprint_document_create', {'lean_name': 'Demo.draft', 'paper_task_id': task['task_id']})
    source = app.root / draft['entry']
    original_content = source.read_bytes()
    proof = '\n' + r'\begin{pharosproof}{lean:result}Paper proof fixture.\end{pharosproof}' + '\n'
    call(app, 'blueprint_source_write', {'document': draft['manifest_path'], 'path': draft['entry'],
        'expected_sha256': sha256(original_content).hexdigest(), 'text': original_content.decode('utf-8') + proof})
    assert r'\documentclass{ctexart}' in (source.parent / 'print.tex').read_text(encoding='utf-8')
    assert r'\NewDocumentCommand{\proves}' in (source.parent / 'macros/print.tex').read_text(encoding='utf-8')
    before = call(app, 'fact_search', {'query': '', 'kind': 'blueprint_node'})
    original = paper.blueprint_web

    def rendering(entry, output, **kwargs):
        assert output.parent.parent == app.root / 'tasks'
        assert entry.is_relative_to(output.parent / 'inputs')
        assert call(app, 'fact_search', {'query': '', 'kind': 'blueprint_node'}) == before
        return original(entry, output, **kwargs)

    monkeypatch.setattr(paper, 'blueprint_web', rendering)
    result = call(app, 'paper_build', {'task_id': task['task_id'], 'source': draft['entry']})
    assert Path(result['output']) == source.parent.parent / 'print' / 'content.pdf'
    build_record = json.loads((app.root / result['build_record']).read_bytes())
    staged_content = (app.root / result['build_record']).with_suffix('') / 'projection' / draft['entry']
    assert r'\proves{lean:result}' in staged_content.read_text(encoding='utf-8')
    assert build_record['document_id'] == draft['document_id']


def reviewer(built,edit=None,run_id='software-review-run',materials=True):
    app,_,build,_=built
    report=packet(built)
    if edit: edit(report)
    result={'paper_review':report}
    review=call(app,'task_create',{'goal':'Explicit software reviewer stub','materials':build['review_materials'] if materials else []})
    provenance={'source':'host_tool','harness':'software-stub','tool':'software.fixture','run_id':run_id}
    call(app,'task_start',{'task_id':review['task_id'],'provenance':provenance})
    provenance={**provenance,'receipt':{'run_id':run_id,'output':copy.deepcopy(result)}}
    call(app,'task_result',{'task_id':review['task_id'],'result':result,'provenance':provenance})
    return review['task_id']


def accept(built,review_id):
    app,task,build,_=built
    return call(app,'paper_accept',{'task_id':task['task_id'],'build_id':build['build_id'],'review_task_id':review_id})


def test_version_bound_software_stub_exercises_new_gate(built):
    result=accept(built,reviewer(built))
    assert result['status']=='accepted' and result['pages']==2 and result['schema_version']==4


def test_strong_acceptance_uses_existing_lean_lock_until_commit(built,monkeypatch):
    """Synthetic reports here only test lock lifetime, never mathematical passing."""
    from concurrent.futures import ThreadPoolExecutor
    from pharos.integrations import lean_environment
    from pharos.orchestration import paper_delivery
    app,_,_,_=built
    task=call(app,'task_create',{'goal':'Software-only strong guard fixture','kind':'paper',
                               'paper_requirements':{'level':'proof_route'}})
    build=call(app,'paper_build',{'task_id':task['task_id'],'source':'src/content.tex','output':'strong-lock.pdf'})
    record=json.loads((app.root/build['build_record']).read_bytes())
    fixture=(app,task,build,record)
    review=reviewer(fixture)
    project=app.root/'lean'
    def probe():
        with lean_environment.project_lock(project) as acquired:
            return acquired
    with ThreadPoolExecutor(max_workers=1) as worker, lean_environment.project_lock(project) as acquired:
        assert acquired
        with pytest.raises(ValueError,match='Lean sources are busy'):
            worker.submit(accept, fixture, review).result()
    with ThreadPoolExecutor(max_workers=1) as worker:
        def only_guard(*args, **kwargs):
            assert not worker.submit(probe).result()
            return {'scope':'Software-only guard fixture; not a formal proof'}
        monkeypatch.setattr(paper_delivery,'validate_formalization',only_guard)
        previous=paper_delivery.atomic_text
        def checked_write(path,text):
            if '/acceptances/' in path.as_posix():
                assert not worker.submit(probe).result()
            return previous(path,text)
        monkeypatch.setattr(paper_delivery,'atomic_text',checked_write)
        assert accept(fixture,review)['status']=='accepted'
        assert worker.submit(probe).result()


@pytest.mark.parametrize('edit,expected',[
    (lambda r:r['checks'].update(references=False),'references'),
    (lambda r:r.update(checked_pages=[1]),'every actual page'),
    (lambda r:r.update(checked_pages=[1,1,2]),'every actual page'),
    (lambda r:r.update(issues=['unresolved claim']),'unresolved'),
    (lambda r:r.update(document_revision='old'),'document_revision'),
    (lambda r:r.update(pdf_sha256='wrong'),'pdf_sha256'),
    (lambda r:r.update(nodes={}),'exactly the built Blueprint nodes'),
    (lambda r:r.update(schema_version=1),'versioned paper_review')])
def test_wrong_scope_versions_or_nodes_are_rejected(built,edit,expected):
    with pytest.raises(ValueError,match=expected): accept(built,reviewer(built,edit))


def test_author_cannot_review_own_paper(built):
    with pytest.raises(ValueError,match='independent'): accept(built,reviewer(built,run_id='author-run'))


def test_unfrozen_materials_are_rejected(built):
    with pytest.raises(ValueError,match='freeze every built'): accept(built,reviewer(built,materials=False))


@pytest.mark.parametrize('artifact',['source','pdf','web'])
def test_changed_source_pdf_or_web_rejects_old_review(built,artifact):
    app,_,build,record=built
    review=reviewer(built)
    target={'source':app.root/'src/content.tex','pdf':app.root/record['pdf'],'web':app.root/build['web']/'index.html'}[artifact]
    original=target.read_bytes()
    try:
        with target.open('ab') as stream: stream.write(b'\nCHANGED')
        with pytest.raises(ValueError,match='changed'): accept(built,review)
    finally:
        target.write_bytes(original)


def test_markdown_cannot_bypass_formal_paper_gate(built):
    app,task,_,_=built
    (app.root/'report.md').write_text('# report',encoding='utf-8')
    with pytest.raises(ValueError,match='Markdown is preview only'):
        call(app,'paper_build',{'task_id':task['task_id'],'source':'report.md'})


def test_another_pdf_preserves_neighbour_and_existing_target_reports_conflict(built):
    app,task,_,record=built
    neighbour=app.root/record['pdf'];original=neighbour.read_bytes()
    result=call(app,'paper_build',{'task_id':task['task_id'],'source':'src/content.tex','output':'copy.pdf'})
    assert (app.root/'copy.pdf').is_file() and neighbour.read_bytes()==original
    assert result['web'] != neighbour.parent.as_posix()
    with pytest.raises(ValueError,match='expected_sha256'):
        call(app,'paper_build',{'task_id':task['task_id'],'source':'src/content.tex'})



def test_source_drift_during_build_publishes_no_pdf(built,monkeypatch):
    from pharos.orchestration import paper_delivery
    app,task,_,_=built
    source=app.root/'src/content.tex';original=source.read_bytes()
    compiler=paper_delivery._compile
    def change_after_staging(*args,**kwargs):
        result=compiler(*args,**kwargs)
        with source.open('ab') as stream: stream.write(b'\n% concurrent source change\n')
        return result
    monkeypatch.setattr(paper_delivery,'_compile',change_after_staging)
    try:
        with pytest.raises(ValueError,match='Source changed during compilation'):
            call(app,'paper_build',{'task_id':task['task_id'],'source':'src/content.tex','output':'drift.pdf'})
        assert not (app.root/'drift.pdf').exists()
    finally:
        source.write_bytes(original)



def test_matching_expected_hash_still_never_overwrites_existing_output(built,monkeypatch):
    from pharos.orchestration import paper_delivery
    app,task,_,record=built;target=app.root/record['pdf'];original=target.read_bytes()
    def forbidden(*a,**k): raise AssertionError('existing output must be rejected before compilation')
    monkeypatch.setattr(paper_delivery,'_compile',forbidden)
    with pytest.raises(ValueError,match='never overwrites'):
        call(app,'paper_build',{'task_id':task['task_id'],'source':'src/content.tex','expected_sha256':record['pdf_sha256']})
    assert target.read_bytes()==original


def test_target_created_by_copytree_racer_is_not_overwritten_or_registered(built,monkeypatch):
    from pharos.orchestration import paper_delivery
    from pharos.orchestration.paper_publication import pdf_identity
    app,task,_,_=built;target=app.root/'raced-output.pdf';copytree=paper_delivery.shutil.copytree;hit=[]
    records_before=set((app._store().path(task['task_id'])/'paper/builds').glob('*.json'))
    def race(*a,**k):
        if not hit:
            target.write_bytes(b'NEWER OUTSIDE FILE');hit.append(pdf_identity(target))
        return copytree(*a,**k)
    monkeypatch.setattr(paper_delivery.shutil,'copytree',race)
    with pytest.raises(ValueError,match='appeared at publication'):
        call(app,'paper_build',{'task_id':task['task_id'],'source':'src/content.tex','output':'raced-output.pdf'})
    assert target.read_bytes()==b'NEWER OUTSIDE FILE' and pdf_identity(target)==hit[0]
    assert set((app._store().path(task['task_id'])/'paper/builds').glob('*.json'))==records_before

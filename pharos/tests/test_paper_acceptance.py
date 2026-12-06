"""All compiler outputs and reviewer identities here are software stubs, never real review."""
import copy,json,shutil,sys
from pathlib import Path
import pytest
from pypdf import PdfWriter
from pypdf.annotations import Link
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
        written_proof_route={'passed': True, 'summary': 'Software fixture covers the displayed written proof.'},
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
    review=reviewer(built)
    result=accept(built,review)
    assert result['status']=='accepted' and result['pages']==2 and result['schema_version']==4
    app, _, build, record = built
    html, pdf = (Path(result['delivery'][kind]) for kind in ('html', 'pdf'))
    assert html.is_relative_to(app.root / 'output/papers') and html.name == 'index.html'
    assert (html.parent / 'dep_graph_document.html').is_file()
    assert pdf.read_bytes() == (app.root / record['pdf']).read_bytes()
    assert html.read_bytes() == (app.root / build['web'] / 'index.html').read_bytes()
    assert accept(built, review) == result


def test_separate_pdf_review_does_not_need_a_written_proof_route(built):
    app, task, build, _ = built
    math_review = reviewer(built, run_id='software-math-review')
    pdf_review = reviewer(built, lambda report: report.pop('written_proof_route'),
                          run_id='software-pdf-review')
    result = call(app, 'paper_accept', {
        'task_id': task['task_id'], 'build_id': build['build_id'],
        'review_task_id': math_review, 'pdf_review_task_id': pdf_review,
    })
    assert result['status'] == 'accepted' and result['pdf_review_task_id'] == pdf_review


def test_rebuild_at_a_new_path_after_pdf_was_published_before_its_record(built, monkeypatch):
    from pharos.orchestration import paper_delivery

    app, task, _, _ = built
    target = app.root / 'interrupted-build.pdf'
    builds = app.root / 'tasks' / task['task_id'] / 'paper/builds'
    previous = set(builds.glob('*.json'))
    write = paper_delivery.atomic_text

    def fail_after_publication(path, text):
        if path.parent == builds:
            assert target.is_file()
            raise OSError('interrupted before build record')
        return write(path, text)

    args = {'task_id': task['task_id'], 'source': 'src/content.tex', 'output': target.name}
    with monkeypatch.context() as patch:
        patch.setattr(paper_delivery, 'atomic_text', fail_after_publication)
        with pytest.raises(OSError, match='interrupted before build record'):
            call(app, 'paper_build', args)
    first = target.read_bytes()
    assert set(builds.glob('*.json')) == previous
    recovered = call(app, 'paper_build', {**args, 'output': 'recovered-build.pdf'})
    assert (app.root / recovered['build_record']).is_file()
    assert Path(recovered['output']).is_file() and target.read_bytes() == first


def test_retry_delivery_when_acceptance_was_already_recorded(built, monkeypatch):
    from pharos.orchestration import paper_delivery, paper_publication

    app, task, _, _ = built
    fresh = call(app, 'paper_build', {'task_id': task['task_id'], 'source': 'src/content.tex',
                                     'output': 'interrupted-delivery.pdf'})
    record = json.loads((app.root / fresh['build_record']).read_bytes())
    current = (app, task, fresh, record)
    review_id = reviewer(current, run_id='interrupted-delivery-review')
    acceptances = app.root / 'tasks' / task['task_id'] / 'paper/acceptances'
    previous = set(acceptances.glob('*.json'))

    def fail_before_copy(*args, **kwargs):
        assert len(set(acceptances.glob('*.json')) - previous) == 1
        raise OSError('interrupted before delivery copy')

    with monkeypatch.context() as patch:
        patch.setattr(paper_publication, 'deliver_paper', fail_before_copy)
        with pytest.raises(OSError, match='interrupted before delivery copy'):
            accept(current, review_id)
    [accepted_path] = set(acceptances.glob('*.json')) - previous
    request = {'task_id': task['task_id'], 'acceptance_id': accepted_path.stem}
    query = {'task_id': task['task_id'], 'paper_acceptance_id': accepted_path.stem}
    before = call(app, 'task_get', query)['paper']
    assert before['execution_status'] == 'pending' and before['acceptance']['status'] == 'accepted'
    assert before['delivery']['status'] == 'missing'
    source = app.root / 'src/content.tex'
    original = source.read_bytes()
    try:
        source.write_bytes(original + b'\n% a newer draft\n')
        newer = call(app, 'paper_build', {'task_id': task['task_id'], 'source': 'src/content.tex',
                                         'output': 'after-interruption.pdf'})
        with monkeypatch.context() as patch:
            patch.setattr(paper_delivery, 'policy', lambda: ({}, 'new-policy'))
            patch.setattr(paper_delivery, '_report', lambda *_: pytest.fail('reran paper review'))
            recovered = call(app, 'paper_deliver', request)
            status = call(app, 'task_get', query)['paper']
            assert status['latest_build_id'] == newer['build_id'] and not status['latest_build_accepted']
            assert status['active_source_files'] == 'changed' and not status['acceptance']['current_policy']
            assert status['delivery']['status'] == 'delivered'
            assert recovered['acceptance_id'] == accepted_path.stem and recovered['pdf_sha256'] == record['pdf_sha256']
            delivered = Path(recovered['delivery']['pdf'])
            assert delivered.read_bytes() == (app.root / record['pdf']).read_bytes()
            assert call(app, 'paper_deliver', request) == recovered
            delivered.write_bytes(b'an existing conflicting file')
            assert call(app, 'task_get', query)['paper']['delivery']['status'] == 'conflict'
            with pytest.raises(ValueError, match='conflict'):
                call(app, 'paper_deliver', request)
            assert delivered.read_bytes() == b'an existing conflicting file'
    finally:
        source.write_bytes(original)


def test_paper_status_distinguishes_missing_records_from_unreadable_records(built, monkeypatch):
    app, _, _, _ = built
    task = call(app, 'task_create', {'goal': 'Check an unreadable acceptance directory', 'kind': 'paper'})
    arguments = {'task_id': task['task_id']}
    assert call(app, 'task_get', arguments)['paper']['acceptance']['status'] == 'not_accepted'
    own_acceptances = app.root / 'tasks' / task['task_id'] / 'paper/acceptances'
    own_acceptances.mkdir(parents=True)
    iterdir = Path.iterdir

    def unreadable(path):
        if path == own_acceptances:
            raise PermissionError('denied acceptance directory')
        return iterdir(path)

    monkeypatch.setattr(Path, 'iterdir', unreadable)
    status = call(app, 'task_get', arguments)['paper']
    assert status['acceptance']['status'] == status['delivery']['status'] == 'unavailable'


def test_pdf_links_must_resolve_within_the_document():
    from io import BytesIO
    from pypdf import PdfReader
    from pypdf.generic import DictionaryObject, NameObject, TextStringObject
    from pharos.orchestration.paper_publication import verify_pdf_links

    writer = PdfWriter()
    writer.add_blank_page(width=420, height=595)
    writer.add_blank_page(width=420, height=595)
    writer.add_annotation(0, Link(rect=(20, 20, 60, 40), target_page_index=1))

    def reader():
        with BytesIO() as output:
            writer.write(output)
            return PdfReader(BytesIO(output.getvalue()))

    verify_pdf_links(reader())
    writer.add_annotation(0, Link(rect=(20, 40, 60, 60), url='https://example.com'))
    with pytest.raises(ValueError, match='outside the current PDF'):
        verify_pdf_links(reader())
    writer.pages[0]['/Annots'][-1].get_object()[NameObject('/A')] = DictionaryObject({
        NameObject('/S'): NameObject('/GoTo'), NameObject('/D'): TextStringObject('missing')})
    with pytest.raises(ValueError, match='missing internal link target: missing'):
        verify_pdf_links(reader())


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
    (lambda r: r.pop('written_proof_route'), 'written proof route'),
    (lambda r: r['written_proof_route'].update(passed=False), 'written proof route'),
    (lambda r: r['written_proof_route'].update(summary='  '), 'written proof route'),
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

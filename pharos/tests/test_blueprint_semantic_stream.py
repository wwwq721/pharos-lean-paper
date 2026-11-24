"""Native regressions for executed package closure and ordered body semantics."""
import os
import shutil
from pathlib import Path
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native environment required')

def fixture(root):
    assets=Path(__file__).resolve().parents[2]/'agents/resources/default-style'
    for name in ('web.tex','print.tex','macros/common.tex','macros/web.tex','macros/print.tex'):
        target=root/name; target.parent.mkdir(parents=True,exist_ok=True); shutil.copyfile(assets/name,target)
    (root/'content.tex').write_text(r'\begin{lemma}\label{a} A.\end{lemma}\begin{lemma}\label{b} B.\end{lemma}',encoding='utf-8')
    return {'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867','entry':'content.tex','web_entry':'web.tex','print_entry':'print.tex'}

def test_reference_locations_are_interleaved_with_text(tmp_path):
    from pharos.blueprint import parse_document
    m=fixture(tmp_path)
    web=r'Use Lemma \ref{a} for the forward direction and Lemma \ref{b} for its converse.'
    printing=r'Use Lemma \ref{a}\ref{b} for the forward direction and Lemma for its converse.'
    for name,extra in [('web.tex',web),('print.tex',printing)]:
        p=tmp_path/name; p.write_text(p.read_text(encoding='utf-8').replace(r'\end{document}',extra+r'\end{document}'),encoding='utf-8')
    assert any(p['code']=='different_mathematical_body' for p in parse_document(tmp_path,m)['problems'])
    p=tmp_path/'print.tex';p.write_text(p.read_text(encoding='utf-8').replace(printing,web),encoding='utf-8')
    assert not parse_document(tmp_path,m)['problems']
    formatted=web.replace('Use Lemma',r'Use \emph{Lemma}')
    p.write_text(p.read_text(encoding='utf-8').replace(web,formatted),encoding='utf-8')
    assert not parse_document(tmp_path,m)['problems']

def test_only_executed_local_python_shadowed_packages_and_classes_are_frozen(tmp_path):
    from pharos.blueprint import parse_document
    m=fixture(tmp_path)
    for name in ('article.cls','amsthm.sty','ghost.sty'):
        (tmp_path/name).write_text('% local '+name,encoding='utf-8')
    for name in ('web.tex','print.tex'):
        p=tmp_path/name;p.write_text(p.read_text(encoding='utf-8').replace(r'\begin{document}',r'\iffalse\usepackage{ghost}\fi\begin{document}'),encoding='utf-8')
    first=parse_document(tmp_path,m)
    files={x['path'] for x in first['files']}
    assert {'article.cls','amsthm.sty'} <= files and 'ghost.sty' not in files
    (tmp_path/'ghost.sty').write_text('% changed unused',encoding='utf-8')
    assert parse_document(tmp_path,m)['document_revision']==first['document_revision']
    (tmp_path/'amsthm.sty').write_text('% changed used',encoding='utf-8')
    assert parse_document(tmp_path,m)['document_revision']!=first['document_revision']


def test_different_expanded_math_macros_are_not_same_body(tmp_path):
    from pharos.blueprint import parse_document
    m=fixture(tmp_path)
    (tmp_path/'content.tex').write_text(r'\begin{lemma}\label{a} Claim $\chosen=0$.\end{lemma}',encoding='utf-8')
    for name,value in [('web.tex','x'),('print.tex','y')]:
        p=tmp_path/name;t=p.read_text(encoding='utf-8');p.write_text(t.replace(r'\begin{document}',r'\newcommand{\chosen}{'+value+r'}\begin{document}'),encoding='utf-8')
    assert any(p['code']=='different_mathematical_body' for p in parse_document(tmp_path,m)['problems'])


def test_shadowed_package_literal_and_declared_dependencies_are_frozen(tmp_path):
    from pharos.blueprint import parse_document
    m=fixture(tmp_path)
    (tmp_path/'amsthm.sty').write_text(r'\RequirePackage{localreprodep}\input{localreprotext.tex}\iffalse\input{ghost.tex}\fi',encoding='utf-8')
    (tmp_path/'localreprodep.sty').write_text('% dependency',encoding='utf-8')
    (tmp_path/'localreprotext.tex').write_text('% text',encoding='utf-8')
    (tmp_path/'declared.txt').write_text('initial',encoding='utf-8')
    m['supplementary_inputs']=['declared.txt']
    one=parse_document(tmp_path,m)
    paths={x['path'] for x in one['files']}
    assert {'amsthm.sty','localreprodep.sty','localreprotext.tex','declared.txt'} <= paths
    assert 'ghost.tex' not in paths
    assert one['source_origins']['amsthm.sty']==['observed_native']
    assert one['source_origins']['localreprodep.sty']==['package_literal']
    assert one['source_origins']['declared.txt']==['author_declared']
    (tmp_path/'localreprotext.tex').write_text('% changed',encoding='utf-8')
    two=parse_document(tmp_path,m)
    assert two['document_revision']!=one['document_revision']
    (tmp_path/'declared.txt').write_text('changed',encoding='utf-8')
    assert parse_document(tmp_path,m)['document_revision']!=two['document_revision']

def test_corrupted_registered_macro_is_repairable_with_cas(tmp_path):
    import hashlib
    from pharos.service import ResearchService
    service=ResearchService(tmp_path)
    created=service.blueprint_document_create('Nat.zero')
    doc=created['manifest_path']; macro=Path(created['entry']).parent/'common.tex'
    path=tmp_path/macro; original=path.read_text(encoding='utf-8')
    sha=hashlib.sha256(path.read_bytes()).hexdigest()
    bad=service.blueprint_source_write(doc,macro.as_posix(),r'\char"110000',sha)
    with pytest.raises((RuntimeError,ValueError)):
        service.blueprint_document_get(doc)
    repaired=service.blueprint_source_write(doc,macro.as_posix(),original,bad['sha256'])
    assert repaired['sha256']==sha and not service.blueprint_document_get(doc)['problems']
    with pytest.raises(ValueError,match='version conflict'):
        service.blueprint_source_write(doc,macro.as_posix(),original,bad['sha256'])


def test_public_source_configuration_is_cas_and_limited(tmp_path):
    import hashlib
    from pharos.service import ResearchService
    service=ResearchService(tmp_path)
    call=lambda name,args:service.call(name,args,author='fixture',caller='fixture-run')
    created=call('blueprint_document_create',{'lean_name':'Nat.zero'})
    document=created['manifest_path']; manifest=tmp_path/document
    original=manifest.read_bytes();sha=hashlib.sha256(original).hexdigest()
    supplement=tmp_path/'research-sources/extra.txt';supplement.parent.mkdir();supplement.write_text('first',encoding='utf-8')
    configured=call('blueprint_sources_configure',{'document':document,'expected_manifest_sha256':sha,
                     'supplementary_inputs':['research-sources/extra.txt']})
    parsed=call('blueprint_document_get',{'document':document})
    assert parsed['source_origins']['research-sources/extra.txt']==['author_declared']
    assert any(x['path']=='research-sources/extra.txt' for x in parsed['files'])
    with pytest.raises(ValueError,match='version conflict'):
        call('blueprint_sources_configure',{'document':document,'expected_manifest_sha256':sha,'supplementary_inputs':[]})
    with pytest.raises(Exception):
        call('blueprint_sources_configure',{'document':document,'expected_manifest_sha256':configured['manifest_sha256'],
             'supplementary_inputs':[],'document_id':'forged'})
    secret=tmp_path/'formal/secret.txt';secret.parent.mkdir();secret.write_text('protected',encoding='utf-8')
    with pytest.raises(PermissionError):
        call('blueprint_sources_configure',{'document':document,'expected_manifest_sha256':configured['manifest_sha256'],
             'supplementary_inputs':['formal/secret.txt']})
    raw = b'An already frozen paper source.'
    pinned_sha = hashlib.sha256(raw).hexdigest()
    pinned = 'formal/blueprint/snapshots/' + pinned_sha
    store = tmp_path / pinned
    store.parent.mkdir(parents=True)
    store.write_bytes(b'unexpected material')
    binding = {'document': document, 'expected_manifest_sha256': configured['manifest_sha256']}
    with pytest.raises(ValueError, match='snapshot is missing or changed'):
        call('blueprint_sources_configure', {**binding, 'supplementary_inputs': [pinned]})
    store.write_bytes(raw)
    with pytest.raises(PermissionError):
        call('blueprint_sources_configure', {**binding, 'editable_sources': [pinned]})
    call('blueprint_sources_configure', {**binding, 'supplementary_inputs': [pinned]})
    parsed = call('blueprint_document_get', {'document': document})
    assert {'path': pinned, 'sha256': pinned_sha} in parsed['files']
    with pytest.raises(PermissionError):
        call('file_write', {'path': pinned, 'text': 'replace immutable bytes'})
    store.write_bytes(b'manually corrupted material')
    with pytest.raises(ValueError, match='snapshot is missing or changed'):
        call('blueprint_document_get', {'document': document})


def test_previously_writable_unlisted_macro_remains_repairable(tmp_path):
    import hashlib,json
    from pharos.service import ResearchService
    m=fixture(tmp_path);(tmp_path/'manifest.json').write_text(json.dumps(m),encoding='utf-8')
    service=ResearchService(tmp_path); path=tmp_path/'macros/common.tex'
    original=path.read_bytes().decode('utf-8');sha=hashlib.sha256(path.read_bytes()).hexdigest()
    args={'document':'manifest.json','path':'macros/common.tex'}
    bad=service.call('blueprint_source_write',{**args,'text':r'\char"110000','expected_sha256':sha})
    with pytest.raises((RuntimeError,ValueError)):
        service.call('blueprint_document_get',{'document':'manifest.json'})
    restored=service.call('blueprint_source_write',{**args,'text':original,'expected_sha256':bad['sha256']})
    assert restored['sha256']==sha and not service.call('blueprint_document_get',{'document':'manifest.json'})['problems']


def test_dynamic_shadowed_package_dependency_is_explicitly_unresolved(tmp_path):
    from pharos.blueprint import parse_document
    m=fixture(tmp_path)
    (tmp_path/'amsthm.sty').write_text(r'\ifdefined\condition\input{conditional.tex}\fi\input{\dynamic}',encoding='utf-8')
    result=parse_document(tmp_path,m)
    reasons={item.get('reason') for item in result['unresolved'] if item.get('kind')=='package_dependency'}
    assert {'dynamic_conditional','dynamic_input'} <= reasons
    assert not any(p['code']=='missing_input' for p in result['problems'])

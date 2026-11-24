"""Real native parser coverage; set PHAROS_BLUEPRINT_PYTHON to the prepared environment."""
from pathlib import Path
import json
import os
import shutil
import pytest
from pharos.blueprint import parse_document, register_document


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_colocated_manuscript_cannot_write_the_research_documents_implicit_tex_input(tmp_path):
    from hashlib import sha256
    from pharos.service import ResearchService

    def write(name, content):
        (tmp_path / name).write_bytes(content.encode('utf-8'))

    def manuscript(label, private_input=''):
        return ('\\documentclass{article}\n'
                '\\usepackage{amsthm}\n'
                '\\newtheorem{lemma}{Lemma}\n'
                '\\usepackage[thms=lemma]{blueprint}\n'
                '\\input{common.tex}\n' + private_input +
                '\\begin{document}\n'
                '\\begin{lemma}\\label{' + label + '} The value is \\sharedValue.\\end{lemma}\n'
                '\\end{document}\n')

    write('research.tex', manuscript('research'))
    write('paper.tex', manuscript('paper', r'\input{private.tex}' + '\n'))
    write('common.tex', r'\newcommand{\sharedValue}{one}' + '\n')
    write('private.tex', '% Paper-specific macro source.\n')
    register_document(tmp_path, 'research.tex')
    app = ResearchService(tmp_path)
    task = app.call('task_create', {'goal': 'Shared source test', 'kind': 'paper'})
    register_document(tmp_path, 'paper.tex', paper_task_id=task['task_id'])
    paper = tmp_path / 'paper.tex.blueprint.json'
    original_research = parse_document(tmp_path, 'research.tex')
    assert 'editable_sources' not in original_research['manifest']
    assert 'common.tex' in {item['path'] for item in original_research['files']}
    with pytest.raises(PermissionError, match='Shared Blueprint source is read-only'):
        app.call('blueprint_sources_configure', {
            'document': paper.name, 'expected_manifest_sha256': sha256(paper.read_bytes()).hexdigest(),
            'editable_sources': ['common.tex', 'private.tex']})
    # Older manuscripts may already list a shared input as editable.
    manifest = json.loads(paper.read_bytes())
    manifest['editable_sources'] = ['common.tex', 'private.tex']
    paper.write_bytes(json.dumps(manifest).encode('utf-8'))
    common = (tmp_path / 'common.tex').read_bytes()
    with pytest.raises(PermissionError, match='Shared Blueprint source is read-only'):
        app.call('blueprint_source_write', {'document': paper.name, 'path': 'common.tex', 'text': 'Changed',
                                            'expected_sha256': sha256(common).hexdigest()})
    assert (tmp_path / 'common.tex').read_bytes() == common
    rejected = parse_document(tmp_path, 'research.tex')
    assert rejected['problems'][0]['code'] == 'paper_editable_input'
    assert rejected['files'] == rejected['nodes'] == []
    app.call('blueprint_sources_configure', {
        'document': paper.name, 'expected_manifest_sha256': sha256(paper.read_bytes()).hexdigest(),
        'editable_sources': ['private.tex']})
    private = (tmp_path / 'private.tex').read_bytes()
    app.call('blueprint_source_write', {'document': paper.name, 'path': 'private.tex', 'text': 'Updated private file',
                                       'expected_sha256': sha256(private).hexdigest()})
    assert (tmp_path / 'private.tex').read_bytes() == b'Updated private file'
    assert parse_document(tmp_path, 'research.tex')['document_revision'] == original_research['document_revision']


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_cross_directory_paper_sources_do_not_enter_research_nodes(tmp_path):
    from hashlib import sha256
    from pharos.service import ResearchService
    from pharos.blueprint.document import parse_document as raw_parse

    def write(path, text):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode('utf-8'))
        return file

    def manuscript(label, inputs='', statement='Public independent result.'):
        return ('\\documentclass{article}\n\\usepackage{amsthm}\n\\newtheorem{lemma}{Lemma}\n'
                '\\usepackage[thms=lemma]{blueprint}\n' + inputs + '\n\\begin{document}\n'
                '\\begin{lemma}\\label{' + label + '} ' + statement + '\\end{lemma}\n\\end{document}\n')

    service = ResearchService(tmp_path)
    public = 'ordinary/public.tex'
    public_file = write(public, r'\newcommand{\publicFact}{Independent common material.}')
    paper = 'drafts/current/paper.tex'
    added = 'drafts/current/parts/macro.tex'
    secret = 'Paper-only mathematical wording'
    paper_file = write(paper, manuscript('paper', r'\input{../../ordinary/public.tex}' + '\n' +
                                        r'\input{parts/macro.tex}', r'\publicFact{} \privateFact{}'))
    added_file = write(added, r'\newcommand{\privateFact}{' + secret + '}')
    task = service.call('task_create', {'kind': 'paper', 'goal': 'Cross-directory native fixture'})
    register_document(tmp_path, paper, paper_task_id=task['task_id'])
    paper_manifest = paper + '.blueprint.json'
    service.call('blueprint_sources_configure', {
        'document': paper_manifest, 'editable_sources': [paper, added],
        'supplementary_inputs': [public],
        'expected_manifest_sha256': sha256((tmp_path / paper_manifest).read_bytes()).hexdigest()})
    assert not parse_document(tmp_path, paper)['problems']
    assert public in {item['path'] for item in parse_document(tmp_path, paper)['files']}
    with pytest.raises(PermissionError, match='own manifest'):
        service.call('blueprint_source_write', {'document': paper, 'path': public, 'text': 'changed',
                                               'expected_sha256': sha256(public_file.read_bytes()).hexdigest()})
    with pytest.raises(PermissionError, match='editable paper TeX'):
        service.call('file_write', {'path': added, 'text': 'changed'})
    research = 'research/current/note.tex'
    initial_text = manuscript('independent')
    research_file = write(research, initial_text)
    register_document(tmp_path, research)
    write('research/elsewhere/other.tex', manuscript('unaffected'))
    register_document(tmp_path, 'research/elsewhere/other.tex')
    research_manifest = research + '.blueprint.json'
    original = parse_document(tmp_path, research)
    assert original['document_revision'] == raw_parse(tmp_path, research)['document_revision']
    good = service.call('fact_search', {'kind': 'blueprint_node', 'query': ''})
    with pytest.raises(PermissionError, match='editable paper TeX'):
        service.call('blueprint_sources_configure', {
            'document': research_manifest, 'supplementary_inputs': [added],
            'expected_manifest_sha256': sha256((tmp_path / research_manifest).read_bytes()).hexdigest()})
    nested = '../../drafts/current/parts/../parts/macro.tex'
    unsafe = manuscript('independent', r'\newcommand{\selected}{' + nested + r'}\input{\selected}',
                        r'\privateFact{}')
    write('research/current/other.tex', unsafe)
    with pytest.raises(PermissionError, match='editable paper TeX'):
        register_document(tmp_path, 'research/current/other.tex')
    write(research, unsafe)
    raw = raw_parse(tmp_path, research)
    assert added in {item['path'] for item in raw['files']}
    public_view = service.call('blueprint_document_get', {'document': research})
    assert public_view['document_revision'] is None and public_view['files'] == public_view['nodes'] == []
    assert public_view['problems'] == [{'code': 'paper_editable_input', 'path': added, 'owner': paper_manifest}]
    assert secret not in json.dumps(public_view)
    unaffected = service.call('fact_search', {'kind': 'blueprint_node', 'query': ''})['results']
    assert [item['label'] for item in unaffected] == ['unaffected']
    pending = 'drafts/current/parts/unclaimed.tex'
    write(pending, r'\newcommand{\privateFact}{Currently shared.}')
    write(research, unsafe.replace('macro.tex', 'unclaimed.tex'))
    assert not parse_document(tmp_path, research)['problems']
    with pytest.raises(PermissionError, match='Shared Blueprint source is read-only'):
        service.call('blueprint_sources_configure', {'document': paper, 'editable_sources': [paper, added, pending],
            'expected_manifest_sha256': sha256((tmp_path / paper_manifest).read_bytes()).hexdigest()})
    write(research, unsafe)
    service.call('blueprint_source_write', {'document': research, 'path': research, 'text': initial_text,
                                           'expected_sha256': sha256(research_file.read_bytes()).hexdigest()})
    service.call('blueprint_source_write', {'document': paper, 'path': added, 'text': '% Paper edited.',
                                           'expected_sha256': sha256(added_file.read_bytes()).hexdigest()})
    assert service.call('fact_search', {'kind': 'blueprint_node', 'query': ''}) == good
    paper_file.unlink()
    added_file.unlink()
    (tmp_path / paper_manifest).unlink()
    assert service.call('fact_search', {'kind': 'blueprint_node', 'query': ''}) == good


def _ordinary_directory_manuscript(root):
    from hashlib import sha256
    from pharos.service import ResearchService

    paper = root / 'drafts/current/paper.tex'
    paper.parent.mkdir(parents=True)
    private = paper.with_name('private.tex')
    private.write_text(r'\newcommand{\privateFact}{The paper draft.}', encoding='utf-8')
    template = (r'\documentclass{article}\usepackage{amsthm}\newtheorem{lemma}{Lemma}'
                r'\usepackage[thms=lemma]{blueprint}' + '\n')
    wrap = r'\begin{document}\begin{lemma}\label{%s}%s\end{lemma}\end{document}'
    paper.write_text(template + r'\input{private.tex}' + '\n' +
                     (wrap % ('paper', r'\privateFact')), encoding='utf-8')
    service = ResearchService(root)
    task = service.call('task_create', {'kind': 'paper', 'goal': 'Test manuscript registration'})
    register_document(root, paper, paper_task_id=task['task_id'])
    manifest = paper.with_suffix('.tex.blueprint.json')
    service.call('blueprint_sources_configure', {
        'document': manifest.relative_to(root).as_posix(),
        'editable_sources': [paper.relative_to(root).as_posix(), private.relative_to(root).as_posix()],
        'expected_manifest_sha256': sha256(manifest.read_bytes()).hexdigest()})
    note = root / 'research/main/note.tex'
    note.parent.mkdir(parents=True)
    note.write_text(template + (wrap % ('note', 'Independent research.')), encoding='utf-8')
    register_document(root, note)
    return service, private, manifest, note


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_ordinary_writer_cannot_remove_or_fabricate_manuscript_registration(tmp_path):
    service, private, manifest, note = _ordinary_directory_manuscript(tmp_path)
    manifest_name = manifest.relative_to(tmp_path).as_posix()
    original = service.call('file_read', {'path': manifest_name})
    altered = json.loads(manifest.read_bytes())
    altered.pop('paper_task_id')
    with pytest.raises(PermissionError, match='Blueprint tools'):
        service.call('file_write', {'path': manifest_name, 'text': json.dumps(altered),
                                    'expected_sha256': original['sha256']})
    assert service.call('file_read', {'path': manifest_name}) == original
    for path in ('drafts/fabricated.tex.blueprint.json', 'drafts/fabricated.json'):
        with pytest.raises(PermissionError, match='Blueprint tools'):
            service.call('file_write', {'path': path, 'text': original['text']})
        assert not (tmp_path / path).exists()
    service.call('file_write', {'path': 'drafts/fabricated.json', 'text': '{"status": "a plain JSON file"}'})
    note.write_text(note.read_text(encoding='utf-8').replace(
        r'\begin{document}', r'\input{../../drafts/current/private.tex}\begin{document}', 1), encoding='utf-8')
    result = service.call('blueprint_document_get', {'document': str(note)})
    assert result['nodes'] == []
    assert result['problems'][0]['path'] == private.relative_to(tmp_path).as_posix()


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_renamed_manuscript_manifest_remains_protected_across_directories(tmp_path):
    from hashlib import sha256

    service, private, manifest, note = _ordinary_directory_manuscript(tmp_path)
    renamed = manifest.rename(manifest.with_name('paper.json'))
    name = renamed.relative_to(tmp_path).as_posix()
    source = private.relative_to(tmp_path).as_posix()
    paper_document = service.call('blueprint_document_get', {'document': name})
    assert paper_document['nodes'][0]['label'] == 'paper'
    original = service.call('file_read', {'path': name})
    with pytest.raises(PermissionError, match='Blueprint tools'):
        service.call('file_write', {'path': name, 'text': '{}', 'expected_sha256': original['sha256']})
    with pytest.raises(PermissionError, match='editable paper TeX'):
        service.call('file_write', {'path': source, 'text': 'bypass'})
    content = private.read_bytes()
    service.call('blueprint_source_write', {'document': name, 'path': source,
                 'text': content.decode('utf-8').replace('The paper draft.', 'The revised paper draft.'),
                 'expected_sha256': sha256(content).hexdigest()})
    note.write_text(note.read_text(encoding='utf-8').replace(
        r'\begin{document}', r'\input{../../drafts/current/private.tex}\begin{document}', 1), encoding='utf-8')
    result = service.call('blueprint_document_get', {'document': str(note)})
    assert result['nodes'] == result['files'] == []
    assert result['problems'] == [{'code': 'paper_editable_input', 'path': source, 'owner': name}]
    report = service.call('fact_search', {'kind': 'blueprint_node', 'query': ''})
    assert report['results'] == []


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_native_stages_multiple_proofs_and_manifest(tmp_path):
    assets = Path(__file__).resolve().parents[2] / 'agents/resources/default-style'
    for name in ('web.tex', 'print.tex', 'macros/common.tex', 'macros/web.tex', 'macros/print.tex', 'plastex.cfg', 'blueprint.sty'):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(assets / name, target)
    content = tmp_path / 'content.tex'
    content.write_text(r'''\begin{lemma}\label{a}\lean{Test.a} 中文 A.\end{lemma}
\begin{lemma}\label{b}\uses{a}\lean{Test.b} B.\end{lemma}
\begin{pharosproof}{b}\uses{a}\lean{Test.pb} Proof 1.\end{pharosproof}
\begin{pharosproof}{b}\uses{unknown} Proof 2.\end{pharosproof}
''', encoding='utf-8-sig')
    manifest = register_document(tmp_path, content)
    assert register_document(tmp_path, content)['document_id'] == manifest['document_id']
    original = content.read_bytes()
    parsed = parse_document(tmp_path, content)
    assert content.read_bytes() == original
    assert any(x['path'] == 'content.tex.blueprint.json' for x in parsed['files'])
    assert any(x['path'] == 'plastex.cfg' for x in parsed['files'])
    assert any(x['path'] == 'blueprint.sty' for x in parsed['files'])
    assert len(parsed['parser']['code_sha256']) == 64
    b = next(n for n in parsed['nodes'] if n['label'] == 'b')
    from hashlib import sha256
    for record in [b['source'], *(proof['source'] for proof in b['proofs'])]:
        fragment = original[record['start']:record['end']]
        assert record['end'] > record['start']
        assert fragment.startswith(b'\\begin{') and fragment.endswith(b'}')
        assert sha256(fragment).hexdigest() == record['content_sha256']
    assert b['statement_uses'] == ['a']
    assert [p['uses'] for p in b['proofs']] == [['a'], ['unknown']]
    assert [x['name'] for x in b['proofs'][0]['lean_candidates']] == ['Test.pb']
    assert any(x['code'] == 'unresolved_uses' and x['label'] == 'unknown' for x in parsed['problems'])
    assert parsed['build_projection']['primary_proof_ids']['b'] == b['proofs'][0]['proof_id']
    projection = parsed['build_projection']['projected_files']['content.tex']
    assert r'\begin{proof}\proves{b}' in projection and r'\begin{pharosalternateproof}' in projection
    assert {x['name'] for x in parsed['unresolved']} == {'Test.a', 'Test.b', 'Test.pb'}
    content.write_text(original.decode('utf-8').replace('A.', 'A changed.'), encoding='utf-8')
    changed = parse_document(tmp_path, content)
    assert changed['document_id'] == parsed['document_id']
    assert changed['document_revision'] != parsed['document_revision']


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_service_creates_research_node_and_writes_only_registered_source(tmp_path):
    from hashlib import sha256
    from pharos.service import ResearchService
    service = ResearchService(tmp_path)
    def call(name, args):
        return service.call(name, args, author='test', caller='test')
    created = call('blueprint_document_create', {'lean_name':'Nat.add'})
    document = created['manifest_path']
    parsed = call('blueprint_document_get', {'document':document})
    assert parsed['nodes'][0]['label'] == 'lean:result'
    assert parsed['unresolved'][0]['name'] == 'Nat.add'
    from pharos.core import FactGraph
    graph = FactGraph(tmp_path)
    fact_id = graph.add(author='test', statement='A natural number equals itself.',
                        proof='Equality is reflexive.')
    manifest_path = tmp_path / document
    initial = sha256(manifest_path.read_bytes()).hexdigest()
    bound = call('blueprint_bind_fact', {'document':document, 'label':'lean:result',
                 'fact_id':fact_id, 'expected_manifest_sha256':initial})
    assert bound['status'] == 'candidate'
    assert bound['manifest_sha256'] == sha256(manifest_path.read_bytes()).hexdigest()
    current = call('fact_get', {'kind':'blueprint_node', 'document':document, 'label':'lean:result'})
    assert current['fact_binding']['status'] == 'candidate' and current['fact_binding']['fact_id'] == fact_id
    edges = call('relation_list', {'relation_type':'blueprint_fact', 'document':document, 'node_id':current['node_id']})
    assert edges['results'] == []
    entry = created['entry']
    original = (tmp_path / entry).read_bytes()
    update = call('blueprint_source_write', {'document':document, 'path':entry,
        'text':original.decode('utf-8') + '\n% updated\n', 'expected_sha256':sha256(original).hexdigest()})
    assert update['sha256'] == sha256((tmp_path / entry).read_bytes()).hexdigest()
    with pytest.raises(ValueError, match='version conflict'):
        call('blueprint_source_write', {'document':document, 'path':entry,
             'text':'overwrite', 'expected_sha256':sha256(original).hexdigest()})
    with pytest.raises(PermissionError):
        call('blueprint_source_write', {'document':document, 'path':'lean/unsafe.lean',
             'text':'x', 'expected_sha256':'0'*64})


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_native_input_discovery_resolves_literal_and_macro_relative_inputs(tmp_path):
    from pharos.blueprint import parse_document
    src = tmp_path / 'book/src'
    sections = tmp_path / 'book/sections'
    src.mkdir(parents=True)
    sections.mkdir()
    assets = Path(__file__).resolve().parents[2] / 'agents/resources/default-style'
    for name in ('web.tex', 'print.tex', 'macros/common.tex', 'macros/web.tex', 'macros/print.tex'):
        target = src / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(assets / name, target)
    (src / 'content.tex').write_text(r'''\input{../sections/part.tex}
\def\nextchapter{../sections/continued.tex}\input{\nextchapter}
''', encoding='utf-8')
    (sections / 'part.tex').write_text(r'\begin{lemma}\label{one} First.\end{lemma}', encoding='utf-8')
    (sections / 'continued.tex').write_text(r'\begin{lemma}\label{two} Second.\end{lemma}', encoding='utf-8')
    manifest = {'schema_version':1, 'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867',
                'entry':'book/src/content.tex', 'web_entry':'book/src/web.tex', 'print_entry':'book/src/print.tex'}
    result = parse_document(tmp_path, manifest)
    assert result['problems'] == []
    assert {node['label'] for node in result['nodes']} == {'one', 'two'}
    assert {'book/sections/part.tex', 'book/sections/continued.tex'} <= {row['path'] for row in result['files']}
    assert (sections / 'part.tex').read_text(encoding='utf-8').startswith(r'\begin{lemma}')


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_native_aliases_and_custom_theorem_environment(tmp_path):
    from pharos.blueprint import parse_document
    assets = Path(__file__).resolve().parents[2] / 'agents/resources/default-style'
    for name in ('web.tex', 'print.tex', 'macros/common.tex', 'macros/web.tex', 'macros/print.tex'):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(assets / name, target)
    web = tmp_path / 'web.tex'
    web.write_text(web.read_text(encoding='utf-8').replace(r'\usepackage{blueprint}',
        r'\usepackage[thms=definition+lemma+proposition+theorem+corollary+construction]{blueprint}'), encoding='utf-8')
    common = tmp_path / 'macros/common.tex'
    common.write_text(common.read_text(encoding='utf-8') + '\n' + r'\newtheorem{construction}{Construction}' + '\n', encoding='utf-8')
    (tmp_path / 'content.tex').write_text(r'''\begin{construction}\label{con:main}\label{use:alias} A.\end{construction}
\begin{lemma}\label{lem:other}\uses{use:alias} B.\end{lemma}
\begin{pharosproof}{use:alias} A proof.\end{pharosproof}
''', encoding='utf-8')
    manifest={'schema_version':1, 'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867',
              'entry':'content.tex', 'web_entry':'web.tex', 'print_entry':'print.tex'}
    result = parse_document(tmp_path, manifest)
    assert result['problems'] == []
    nodes = {item['label']:item for item in result['nodes']}
    assert set(nodes) == {'con:main', 'lem:other'}
    assert nodes['con:main']['aliases'] == ['use:alias']
    assert nodes['con:main']['type'] == 'construction'
    assert nodes['lem:other']['statement_uses'] == ['use:alias']
    assert nodes['con:main']['proofs'][0]['target_node_id'] == nodes['con:main']['node_id']
    source = nodes['con:main']['source']
    assert (tmp_path / source['path']).read_bytes()[source['start']:source['end']].startswith(b'\\begin{construction}')


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_native_references_accept_section_labels_and_report_unknown(tmp_path):
    from pharos.blueprint import parse_document
    assets = Path(__file__).resolve().parents[2] / 'agents/resources/default-style'
    for name in ('web.tex', 'print.tex', 'macros/common.tex', 'macros/web.tex', 'macros/print.tex'):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(assets / name, target)
    (tmp_path / 'content.tex').write_text(r'''\section{Section}\label{sec:one}
\begin{lemma}\label{lem:one} See \ref{sec:one} and \ref{missing}.\end{lemma}
''', encoding='utf-8')
    manifest={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867',
              'entry':'content.tex','web_entry':'web.tex','print_entry':'print.tex'}
    result = parse_document(tmp_path, manifest)
    assert [p['label'] for p in result['problems'] if p['code']=='unresolved_reference'] == ['missing']
    assert result['nodes'][0]['label'] == 'lem:one'


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_native_nested_proofs_ignore_end_only_dom_artifacts(tmp_path):
    from pharos.blueprint import parse_document
    assets = Path(__file__).resolve().parents[2] / 'agents/resources/default-style'
    for name in ('web.tex', 'print.tex', 'macros/common.tex', 'macros/web.tex', 'macros/print.tex'):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(assets / name, target)
    (tmp_path / 'content.tex').write_text(r'''\begin{theorem}\label{thm:a} A.\end{theorem}
\begin{lemma}\label{lem:b} B.\end{lemma}
\begin{pharosproof}{thm:a} A proof.
\begin{pharosproof}{lem:b} Nested proof.\end{pharosproof}
End of proof.\end{pharosproof}
''', encoding='utf-8')
    manifest={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867',
              'entry':'content.tex','web_entry':'web.tex','print_entry':'print.tex'}
    result = parse_document(tmp_path, manifest)
    assert result['problems'] == []
    nodes = {node['label']:node for node in result['nodes']}
    assert len(nodes['thm:a']['proofs']) == len(nodes['lem:b']['proofs']) == 1


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_repeated_lean_and_explicit_author_marks_keep_phase(tmp_path):
    from pharos.blueprint import parse_document
    assets = Path(__file__).resolve().parents[2] / 'agents/resources/default-style'
    for name in ('web.tex','print.tex','macros/common.tex','macros/web.tex','macros/print.tex'):
        target=tmp_path/name; target.parent.mkdir(parents=True,exist_ok=True); shutil.copyfile(assets/name,target)
    (tmp_path/'content.tex').write_text(r'''\begin{theorem}\label{a}\lean{M.a,M.b}\lean{M.c}\mathlibok Claim.\end{theorem}
\begin{pharosproof}{a}\lean{M.p}\lean{M.q,M.r}\leanok Proof.\end{pharosproof}
''',encoding='utf-8')
    m={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867','entry':'content.tex','web_entry':'web.tex','print_entry':'print.tex'}
    result=parse_document(tmp_path,m); assert not result['problems']
    node=result['nodes'][0]; proof=node['proofs'][0]
    assert [x['name'] for x in node['lean_candidates']]==['M.a','M.b','M.c']
    assert [x['name'] for x in proof['lean_candidates']]==['M.p','M.q','M.r']
    assert node['author_marks']['mathlibok'] and not node['author_marks']['leanok']
    assert node['effective_marks']['leanok'] and proof['author_marks']['leanok']
    assert all(x['command_source'].startswith(r'\lean{') for x in node['lean_candidates']+proof['lean_candidates'])
    for item in node['lean_candidates']+proof['lean_candidates']:
        loc=item['source']; assert (tmp_path/loc['path']).read_bytes()[loc['start']:loc['end']].decode() == item['command_source']


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_dual_entries_freeze_actual_print_input_and_reject_extra_body(tmp_path):
    from pharos.blueprint import parse_document
    assets=Path(__file__).resolve().parents[2]/'agents/resources/default-style'
    for name in ('web.tex','print.tex','macros/common.tex','macros/web.tex','macros/print.tex'):
        target=tmp_path/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(assets/name,target)
    (tmp_path/'content.tex').write_text(r'''\begin{lemma}\label{a} A.\end{lemma}
\iffalse\begin{proof} Hidden.\end{proof}\input{unused.tex}\includegraphics{ghostfile.png}\fi
''',encoding='utf-8')
    (tmp_path/'unused.tex').write_text(r'\begin{proof} Unexecuted.\end{proof}',encoding='utf-8')
    m={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867','entry':'content.tex','web_entry':'web.tex','print_entry':'print.tex'}
    first=parse_document(tmp_path,m)
    assert not first['problems'] and 'unused.tex' not in {f['path'] for f in first['files']}
    (tmp_path/'unused.tex').write_text('modified',encoding='utf-8')
    assert parse_document(tmp_path,m)['document_revision']==first['document_revision']
    printing=tmp_path/'print.tex'; text=printing.read_text(encoding='utf-8')
    printing.write_text(text.replace(r'\end{document}',r'\def\extra{extra.tex}\input{\extra}\end{document}'),encoding='utf-8')
    (tmp_path/'extra.tex').write_text('Extra unlabelled mathematical body.',encoding='utf-8')
    changed=parse_document(tmp_path,m)
    assert 'extra.tex' in {f['path'] for f in changed['files']}
    assert any(p['code']=='different_mathematical_body' for p in changed['problems'])


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_cross_document_uses_requires_exact_frozen_target(tmp_path):
    from pharos.blueprint import parse_document
    from pharos.knowledge.blueprint import relations
    assets=Path(__file__).resolve().parents[2]/'agents/resources/default-style'
    for part in ('a','b'):
        for name in ('web.tex','print.tex','macros/common.tex','macros/web.tex','macros/print.tex'):
            dst=tmp_path/part/name;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(assets/name,dst)
    (tmp_path/'b/content.tex').write_text(r'\begin{lemma}\label{target} Target.\end{lemma}',encoding='utf-8')
    b={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867',
       'entry':'b/content.tex','web_entry':'b/web.tex','print_entry':'b/print.tex'}
    (tmp_path/'b/manifest.json').write_text(json.dumps(b),encoding='utf-8')
    target=parse_document(tmp_path,'b/manifest.json')
    (tmp_path/'a/content.tex').write_text(r'\begin{lemma}\label{source}\uses{external} Source.\end{lemma}',encoding='utf-8')
    a={'schema_version':1,'document_id':'83368c74-87aa-4f34-9ed7-d1737290a246',
       'entry':'a/content.tex','web_entry':'a/web.tex','print_entry':'a/print.tex',
       'cross_document_uses':{'external':{'document':'b/manifest.json','document_id':b['document_id'],
             'document_revision':target['document_revision'],'label':'target'}}}
    (tmp_path/'a/manifest.json').write_text(json.dumps(a),encoding='utf-8')
    source=parse_document(tmp_path,'a/manifest.json')
    assert not source['problems'] and len(source['build_projection']['external_dependencies'])==1
    rows,missing=relations(tmp_path,'blueprint_uses',document='a/manifest.json')
    assert not missing and rows[0]['target']['node_id']==target['nodes'][0]['node_id']
    (tmp_path/'b/content.tex').write_text(r'\begin{lemma}\label{target} Changed.\end{lemma}',encoding='utf-8')
    stale=parse_document(tmp_path,'a/manifest.json')
    assert any(x.get('kind')=='cross_document_uses' for x in stale['unresolved'])
    assert stale['build_projection']['external_dependencies']==[]
    (tmp_path/'a/content.tex').write_text(r'\begin{lemma}\label{source}\uses{external} Source.\end{lemma}\begin{lemma}\label{external} Local.\end{lemma}',encoding='utf-8')
    ambiguous=parse_document(tmp_path,'a/manifest.json')
    assert any(x['code']=='ambiguous_cross_document_label' for x in ambiguous['problems'])


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_absolute_manifest_entries_never_write_source_and_manifest_race_fails(tmp_path, monkeypatch):
    from pharos.blueprint import document as bp
    assets=Path(__file__).resolve().parents[2]/'agents/resources/default-style'
    for name in ('web.tex','print.tex','macros/common.tex','macros/web.tex','macros/print.tex'):
        dst=tmp_path/name;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(assets/name,dst)
    (tmp_path/'content.tex').write_text(r'\begin{lemma}\label{a} A.\end{lemma}',encoding='utf-8')
    m={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867',
       'entry':str(tmp_path/'content.tex'),'web_entry':str(tmp_path/'web.tex'),'print_entry':str(tmp_path/'print.tex')}
    manifest=tmp_path/'manifest.json';manifest.write_text(json.dumps(m),encoding='utf-8')
    before={str(p):p.read_bytes() for p in (tmp_path/'content.tex',tmp_path/'web.tex',tmp_path/'print.tex')}
    result=bp.parse_document(tmp_path,'manifest.json')
    assert not result['problems'] and all(Path(p).read_bytes()==data for p,data in before.items())
    original=bp._manifest
    def drift(root,value):
        value=original(root,value)
        manifest.write_text(json.dumps({**m,'changed':True}),encoding='utf-8')
        return value
    monkeypatch.setattr(bp,'_manifest',drift)
    with pytest.raises(ValueError,match='changed during parsing'):
        bp.parse_document(tmp_path,'manifest.json')


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_binary_image_input_is_frozen_without_text_decoding(tmp_path):
    import base64
    from pharos.blueprint import parse_document
    assets=Path(__file__).resolve().parents[2]/'agents/resources/default-style'
    for name in ('web.tex','print.tex','macros/common.tex','macros/web.tex','macros/print.tex'):
        dst=tmp_path/name;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(assets/name,dst)
    for name in ('web.tex','print.tex'):
        path=tmp_path/name;text=path.read_text(encoding='utf-8')
        path.write_text(text.replace(r'\input{macros/common.tex}',r'\usepackage{graphicx}'+'\n'+r'\input{macros/common.tex}'),encoding='utf-8')
    png=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/aWQAAAAASUVORK5CYII=')
    (tmp_path/'dot.png').write_bytes(png)
    (tmp_path/'content.tex').write_text(r'\begin{lemma}\label{a} A. \includegraphics{dot.png}\end{lemma}',encoding='utf-8')
    m={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867','entry':'content.tex','web_entry':'web.tex','print_entry':'print.tex'}
    result=parse_document(tmp_path,m)
    assert not result['problems'] and 'dot.png' in {x['path'] for x in result['files']}


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_dual_entry_reference_targets_and_order_are_compared(tmp_path):
    from pharos.blueprint import parse_document
    assets=Path(__file__).resolve().parents[2]/'agents/resources/default-style'
    for name in ('web.tex','print.tex','macros/common.tex','macros/web.tex','macros/print.tex'):
        dst=tmp_path/name;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(assets/name,dst)
    (tmp_path/'content.tex').write_text(r'\begin{lemma}\label{a} A.\end{lemma}\begin{lemma}\label{b} B.\end{lemma}',encoding='utf-8')
    for name,label in [('web.tex','a'),('print.tex','b')]:
        p=tmp_path/name;t=p.read_text(encoding='utf-8');p.write_text(t.replace(r'\end{document}',r'Required hypothesis is Lemma \ref{'+label+r'}.\end{document}'),encoding='utf-8')
    m={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867','entry':'content.tex','web_entry':'web.tex','print_entry':'print.tex'}
    result=parse_document(tmp_path,m)
    assert any(x['code']=='different_mathematical_body' for x in result['problems'])
    for name in ('web.tex','print.tex'):
        p=tmp_path/name;t=p.read_text(encoding='utf-8')
        t=t.replace(r'Required hypothesis is Lemma \ref{a}.','').replace(r'Required hypothesis is Lemma \ref{b}.','')
        key='alpha' if name=='web.tex' else 'beta'
        p.write_text(t.replace(r'\end{document}',r'Citation \cite{'+key+r'}.\end{document}'),encoding='utf-8')
    assert any(x['code']=='different_mathematical_body' for x in parse_document(tmp_path,m)['problems'])


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native Blueprint environment not configured')
def test_unicode_temp_and_local_input_paths_do_not_need_kpsewhich(tmp_path,monkeypatch):
    import tempfile
    from pharos.blueprint import parse_document
    root=tmp_path/'中文研究';root.mkdir();temp=tmp_path/'用户临时';temp.mkdir()
    monkeypatch.setattr(tempfile,'tempdir',str(temp))
    assets=Path(__file__).resolve().parents[2]/'agents/resources/default-style'
    for name in ('web.tex','print.tex','macros/common.tex','macros/web.tex','macros/print.tex'):
        dst=root/name;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(assets/name,dst)
    (root/'章节').mkdir();(root/'章节/片段.tex').write_text(r'\begin{lemma}\label{a} A.\end{lemma}',encoding='utf-8')
    (root/'content.tex').write_text(r'\input{章节/片段.tex}',encoding='utf-8')
    m={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867','entry':'content.tex','web_entry':'web.tex','print_entry':'print.tex'}
    result=parse_document(root,m)
    assert not result['problems'] and result['nodes'][0]['label']=='a'
    assert '章节/片段.tex' in {x['path'] for x in result['files']}

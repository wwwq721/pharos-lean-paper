"""Actual Blueprint/Graphviz cross-document rendering, without TeX compilation."""
import json,re,shutil
from pathlib import Path
import pytest
from pharos.blueprint import parse_document
from pharos.orchestration.paper import blueprint_web,external_graph_payload
from pharos.orchestration.paper_structure import ASSETS,source_set,check_structure


def specimen(root):
    for part in ['a','b']:
        shutil.copytree(ASSETS,root/part)
    b={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867','entry':'b/content.tex','web_entry':'b/web.tex','print_entry':'b/print.tex'}
    (root/'b/content.tex').write_bytes(br'\begin{lemma}\label{target} Target mathematical statement.\end{lemma}')
    (root/'b/manifest.json').write_bytes(json.dumps(b).encode('utf-8'))
    target=parse_document(root,'b/manifest.json')
    a={'schema_version':1,'document_id':'83368c74-87aa-4f34-9ed7-d1737290a246','entry':'a/content.tex','web_entry':'a/web.tex','print_entry':'a/print.tex',
       'cross_document_uses':{'external':{'document':'b/manifest.json','document_id':b['document_id'],'document_revision':target['document_revision'],'label':'target'}}}
    body=(r'\begin{lemma}\label{source}\uses{external} Source statement.\end{lemma}'
          r'\begin{pharosproof}{source}\uses{external} Source proof.\end{pharosproof}')
    (root/'a/content.tex').write_bytes(body.encode('utf-8'))
    (root/'a/manifest.json').write_bytes(json.dumps(a).encode('utf-8'))
    return target


def render(root,workspace,snapshot):
    staged=workspace/'inputs'
    for row in snapshot['files']:
        destination=staged/row['path'];destination.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(root/row['path'],destination)
    for name,text in snapshot['blueprint']['build_projection']['projected_files'].items():
        (staged/name).write_bytes(text.encode('utf-8'))
    output=workspace/'web'
    result=blueprint_web(staged/'a/web.tex',output,graph_projection=external_graph_payload(snapshot,staged))
    return output,result


def test_real_native_graph_has_external_version_links_and_both_dependency_phases(tmp_path):
    root=tmp_path/'data';root.mkdir();target=specimen(root)
    original=(root/'a/content.tex').read_bytes()
    snapshot=source_set(root,root/'a/manifest.json')
    assert check_structure(snapshot)['status']=='pass'
    assert 'b/content.tex' in {f['path'] for f in snapshot['files']}
    assert len(snapshot['external_targets'])==1
    output,result=render(root,tmp_path/'build',snapshot)
    report=result['external_graph'];assert len(report['edges'])==2
    assert {e['stage'] for e in report['edges']}=={'statement','proof'}
    assert len(report['targets'])==1
    card=report['targets'][0];assert (output/card['href']).is_file()
    html=(output/'dep_graph_document.html').read_text(encoding='utf-8')
    assert 'pharos_external_' in html and 'external_reference' in html and card['href'] in html
    assert re.search(r'<div id="graph"[^>]*><svg\b', html) and 'renderDot(' not in html
    dot=(output/report['artifacts'][0]['dot']).read_text(encoding='utf-8')
    assert 'external_reference' in dot and 'statement' in dot and 'proof' in dot
    svg=(output/report['artifacts'][0]['svg']).read_text(encoding='utf-8')
    assert '<svg' in svg and card['href'] in svg
    assert 'Target mathematical statement.' in (output/card['href']).read_text(encoding='utf-8')
    # The external graph route must carry the same evidence boundary as plain
    # pages, including the separately generated frozen external-reference card.
    for page in output.rglob('*.html'):
        text=page.read_text(encoding='utf-8')
        assert 'pharos-evidence-status' in text
        assert '此渲染器未查询' in text and '未读取真实核验回执' in text
        assert '✓' not in text and 'Lean declarations' not in text
        assert 'is formalized' not in text and 'this is in Mathlib' not in text
    assert len(snapshot['blueprint']['nodes'])==1 # external node is never a local theorem
    assert (root/'a/content.tex').read_bytes()==original


def test_stale_target_blocks_structure_instead_of_losing_graph_edge(tmp_path):
    specimen(tmp_path)
    (tmp_path/'b/content.tex').write_bytes(br'\begin{lemma}\label{target} Changed statement.\end{lemma}')
    snapshot=source_set(tmp_path,tmp_path/'a/manifest.json')
    assert check_structure(snapshot)['status']=='fail'
    assert snapshot['blueprint']['build_projection']['unresolved_external']



def test_native_html_missing_graphics_is_rejected(tmp_path):
    from pharos.orchestration.paper import _verify_html_images
    (tmp_path/'index.html').write_bytes(b'<img src="images/missing.svg">')
    with pytest.raises(ValueError,match='missing local image'):
        _verify_html_images(tmp_path)


def test_historical_external_freezes_all_original_context_software_resolver_stub(tmp_path,monkeypatch):
    # This checks the snapshot gate only; no historical review is fabricated.
    import hashlib
    from pharos.orchestration.paper_structure import _external_snapshots
    from pharos.knowledge import blueprint as query
    source=tmp_path/'history/content.tex';source.parent.mkdir();source.write_bytes(b'ORIGINAL')
    macros=tmp_path/'history/macros.tex';macros.write_bytes(b'MACROS')
    target={'node_id':'historical-node','document':'old/manifest.json','document_id':'old-doc','document_revision':'old-revision','label':'target','status':'historical_snapshot'}
    row=lambda path:{'path':path.name,'snapshot_path':path.relative_to(tmp_path).as_posix(),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    frozen={'manifest':{'document_id':'old-doc'},'parser':{'version':'software-stub'},'files':[row(source),row(macros)]}
    node={'source':{'snapshot_path':'history/content.tex','start':0,'end':8,'content_sha256':hashlib.sha256(b'ORIGINAL').hexdigest()},'document_snapshot':frozen}
    monkeypatch.setattr(query,'read_node',lambda *a,**k:node)
    document={'build_projection':{'external_dependencies':[{'target':target}]}}
    targets,files=_external_snapshots(tmp_path,document)
    assert {f['path'] for f in files}=={'history/content.tex','history/macros.tex'}
    macros.write_bytes(b'CHANGED')
    with pytest.raises(ValueError,match='source changed'):
        _external_snapshots(tmp_path,document)

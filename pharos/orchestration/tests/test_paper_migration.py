"""One-shot migration preserves prose/proofs and uses real Blueprint parsing."""
import json,shutil
from pathlib import Path
from pharos.orchestration.paper_migration import migrate_paper_sources
from pharos.tasks import digest


def test_full_body_and_unique_proof_target_migrate_without_reapproving_task(tmp_path):
    source=tmp_path/'source';target=tmp_path/'target';source.mkdir();target.mkdir()
    text=(r'\documentclass{article}\usepackage{amsthm,amsmath}'
          r'\newcommand{\NN}{\mathbb{N}}\begin{document}'
          r'\begin{lemma}[Named]\label{lem:a} For $n\in\NN$, $n=n$.\end{lemma}'
          '\nExplanatory prose remains between statement and proof.\n'
          r'\begin{proof}By reflexivity.\end{proof}'
          r'\begin{lemma}\label{lem:b} Another assertion.\end{lemma}'
          r'\begin{proof}Use Lemma~\ref{lem:a}.\end{proof}'
          r'\begin{lemma}\label{lem:pending} UNPROVED BODY KEPT.\end{lemma}\end{document}')
    (source/'paper.tex').write_text(text,encoding='utf-8')
    ident='1'*24;task={'task_id':ident,'status':'completed','input':{'kind':'paper','materials':[{'path':'paper.tex'}]}}
    task['input_sha256']=digest(task['input'])
    for root in [source,target]:
        directory=root/'tasks'/ident;directory.mkdir(parents=True);(directory/'task.json').write_text(json.dumps(task),encoding='utf-8')
    result=migrate_paper_sources(source,target,sources=['paper.tex'])
    doc=result['documents'][0]
    assert doc['status']=='converted_pending_independent_review',doc['unresolved']
    nodes={n['label']:n for n in doc['nodes']}
    assert set(nodes)=={'lem:a','lem:b','lem:pending'}
    assert nodes['lem:b']['proofs'][0]['uses']==[]
    candidates=doc['conversion']['reference_candidates']
    assert any(c['owner_label']=='lem:b' and c['phase']=='proof' and c['reference_labels']==['lem:a'] and c['status']=='unreviewed_as_dependency' for c in candidates)
    assert nodes['lem:pending']['proofs']==[]
    body=(target/doc['entry']).read_text(encoding='utf-8')
    for excerpt in ['By reflexivity.','Explanatory prose remains','UNPROVED BODY KEPT.']:
        assert excerpt in body
    assert r'\begin{pharosproof}{lem:a}' in body and r'\begin{proof}' not in body
    updated=json.loads((target/'tasks'/ident/'task.json').read_text(encoding='utf-8'))
    assert updated['input']==task['input'] and updated['input_sha256']==task['input_sha256'] and updated['status']=='completed'
    assert updated['paper_migration']['historical_approval_preserved'] is True
    assert result['new_acceptance'] is False and (source/'paper.tex').read_text(encoding='utf-8')==text


def test_cross_section_proof_stays_located_unresolved_and_dry_run_writes_no_target(tmp_path):
    source=tmp_path/'source';source.mkdir();target=tmp_path/'target'
    text=(r'\documentclass{article}\begin{document}\begin{lemma}\label{lem:a} CLAIM.\end{lemma}'
          r'\section{New section}\begin{proof}AMBIGUOUS PROOF KEPT.\end{proof}\end{document}')
    (source/'paper.tex').write_text(text,encoding='utf-8')
    planned=migrate_paper_sources(source,target,sources=['paper.tex'],dry_run=True)
    assert not target.exists() and planned['dry_run'] is True
    result=migrate_paper_sources(source,target,sources=['paper.tex'])
    doc=result['documents'][0]
    assert doc['status']=='unresolved'
    issue=next(x for x in doc['unresolved'] if x['code']=='proof_target_not_explicit_or_unique')
    raw=(target/issue['source']['path']).read_bytes()
    import hashlib
    assert hashlib.sha256(raw[issue['source']['start']:issue['source']['end']]).hexdigest()==issue['source']['content_sha256']
    assert 'AMBIGUOUS PROOF KEPT.' in (target/doc['entry']).read_text(encoding='utf-8')



def test_explicit_cross_section_proof_title_binds_its_named_result():
    from pharos.orchestration.paper_migration import convert_body
    text=(r'\begin{theorem}\label{thm:x} A.\end{theorem}\section{Later}'
          r'\begin{proof}[定理~\ref{thm:x} 的证明] WHOLE PROOF.\end{proof}')
    converted,issues,_=convert_body(text,'origin')
    assert issues==[] and r'\begin{pharosproof}{thm:x}' in converted
    assert r'\textit{定理~\ref{thm:x} 的证明}' in converted and 'WHOLE PROOF.' in converted



def test_old_page_furniture_retires_while_exact_tikz_math_and_color_survive():
    from pharos.orchestration.paper_migration import convert_body,_math_preamble
    figure=r'\begin{tikzpicture}\draw[PharosAccent] (0,1)--(.5,1.584963);\end{tikzpicture}'
    body=(r'\titleformat{\section}[block]{\normalfont}{}{0pt}{\PharosChapterHeading{附录}{#1}}'
          r'\renewcommand{\sectionmark}[1]{\markboth{#1}{#1}}'+figure)
    converted,issues,edits=convert_body(body,'original')
    assert issues==[] and converted==figure
    prefix=(r'\usepackage{array,tabularx,booktabs,tikz}'
            r'\usetikzlibrary{arrows.meta}\definecolor{PharosAccent}{HTML}{0075B5}')
    macros,issues=_math_preamble(prefix)
    assert r'\usepackage{tikz,xcolor}' in macros
    assert r'\definecolor{PharosAccent}{HTML}{0075B5}' in macros
    assert r'\usetikzlibrary{arrows.meta}' in macros

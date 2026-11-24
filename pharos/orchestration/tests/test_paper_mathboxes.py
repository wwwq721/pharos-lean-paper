"""Display projection tests; no fake compiler/reviewer is mathematical evidence."""
from pathlib import Path
import pytest
from pharos.orchestration.paper import annotate_proof_targets, prepare_print_presentation


def stage(tmp_path, body, rows):
    entry = tmp_path/'print.tex'
    entry.write_text('\\documentclass{article}\n\\begin{document}\n'+body+'\n\\end{document}', encoding='utf-8')
    document = {'nodes':[{'label':label, 'proofs':[{'source':{'path':'print.tex','start':offset}}]}
                         for offset,label in rows]}
    annotate_proof_targets(tmp_path, document)
    return entry


def test_same_line_proofs_keep_targets_and_explanation_is_inside_one_shell(tmp_path):
    body = (r'\begin{proof}\proves{a}\uses{left} First formal step.'
            r'\begin{pharosexplanation}An optional route description.\end{pharosexplanation}'
            r'\uses{right} Last formal step.\end{proof}'
            r'\begin{pharosalternateproof}An independent argument.\end{pharosalternateproof}')
    entry = stage(tmp_path, body, [(10,'a'),(20,'b')])
    annotated=entry.read_text(encoding='utf-8')
    assert r'\begin{proof}\pharosprooftarget{a}' in annotated
    assert r'\begin{pharosalternateproof}\pharosprooftarget{b}' in annotated
    result = prepare_print_presentation(tmp_path, entry, ['lemma'])
    value = entry.read_text(encoding='utf-8')
    assert value.count(r'\begin{proof}') == value.count(r'\end{proof}') == 1
    assert value.count(r'\begin{pharosalternateproof}') == 1
    assert r'\begin{pharosproofblock}{证明：\ref{a}}' in value
    assert r'\begin{pharosproofblock}{证明（另一证明）：\ref{b}}' in value
    assert r'\uses{left}' in value and r'\uses{right}' in value
    assert value.index(r'\end{pharosproofblock}') < value.index(r'\begin{pharosexplanation}')
    assert value.index(r'\end{pharosexplanation}') < value.index(r'\begin{pharosproofblock}{证明（续）：\ref{a}}')
    assert value.count(r'\popQED') == 2
    assert all((tmp_path/name).is_file() for name in [result['tex_resource']])


@pytest.mark.parametrize('body',[
    r'\begin{pharosexplanation}Opening note.\end{pharosexplanation} Formal argument.',
    r'Formal argument.\begin{pharosexplanation}Closing note.\end{pharosexplanation}',
    r'Formal argument.\begin{pharosexplanation}One note.\end{pharosexplanation}'
    r'\begin{pharosexplanation}Another note.\end{pharosexplanation}',
])
def test_boundary_notes_do_not_invent_empty_formal_frames_and_qed_stays_formal(tmp_path,body):
    entry=stage(tmp_path,r'\begin{proof}\proves{a}'+body+r'\end{proof}',[(1,'a')])
    prepare_print_presentation(tmp_path,entry,['lemma'])
    value=entry.read_text(encoding='utf-8')
    assert value.count(r'\begin{pharosproofblock}') == value.count(r'\end{pharosproofblock}') == 1
    start=value.index(r'\begin{pharosproofblock}')
    end=value.index(r'\end{pharosproofblock}')
    assert 'Formal argument.' in value[start:end] and r'\popQED' in value[start:end]


def test_display_target_mismatch_is_rejected_not_guessed(tmp_path):
    entry=tmp_path/'print.tex';entry.write_text(r'\begin{proof}text\end{proof}',encoding='utf-8')
    with pytest.raises(ValueError,match='target count'):
        annotate_proof_targets(tmp_path,{'nodes':[{'label':'a','proofs':[
            {'source':{'path':'print.tex','start':1}}, {'source':{'path':'print.tex','start':2}}]}]})


def test_execution_identity_is_real_and_not_environment_account_labels(monkeypatch):
    import os
    from pharos.orchestration.paper import execution_identity
    actual = execution_identity()
    monkeypatch.setenv('USERNAME','not-the-real-process-account')
    monkeypatch.setenv('USER','not-the-real-process-account')
    observed = execution_identity()
    assert observed == actual and observed['pid'] == os.getpid()
    assert observed['account'] != 'not-the-real-process-account'
    assert observed.get('sid') or 'uid' in observed


def test_native_paragraph_wrapper_is_split_without_reparenting_original_tree():
    from plasTeX.DOM import Document
    from pharos.orchestration.paper import _proof_display_parts
    doc=Document(); proof=doc.createElement('proof'); par=doc.createElement('par')
    left=doc.createTextNode('First formal step.'); right=doc.createTextNode('Last formal step.')
    explanation=doc.createElement('pharosexplanation')
    explanation.append(doc.createTextNode('Optional route.'))
    par.append(left);par.append(explanation);par.append(right);proof.append(par)
    before=proof.toXML()
    parts=_proof_display_parts(doc,proof,'证明')
    assert [p['kind'] for p in parts]==['proof','explanation','proof']
    assert [p['fragment'].textContent for p in parts]==['First formal step.','Optional route.','Last formal step.']
    assert parts[-1]['title']=='证明（续）'
    assert proof.toXML()==before and left.parentNode is par and right.parentNode is par
    assert explanation.parentNode is par and par.parentNode is proof


def test_nested_proof_is_an_opaque_owner_not_an_outer_explanation():
    from plasTeX.DOM import Document
    from pharos.orchestration.paper import _proof_display_parts
    doc=Document();outer=doc.createElement('proof');par=doc.createElement('par')
    inner=doc.createElement('proof');note=doc.createElement('pharosexplanation')
    note.append(doc.createTextNode('Inner note.'))
    inner.append(doc.createTextNode('Inner first.'));inner.append(note);inner.append(doc.createTextNode('Inner last.'))
    par.append(doc.createTextNode('Outer first.'));par.append(inner);par.append(doc.createTextNode('Outer last.'));outer.append(par)
    before=outer.toXML();parts=_proof_display_parts(doc,outer,'证明')
    assert [p['kind'] for p in parts]==['proof','nested','proof']
    assert parts[1]['fragment'].childNodes[0] is inner
    assert not any(p['kind']=='explanation' for p in parts)
    inner_parts=_proof_display_parts(doc,inner,'证明')
    assert [p['kind'] for p in inner_parts]==['proof','explanation','proof']
    assert outer.toXML()==before and note.parentNode is inner and inner.parentNode is par


def test_nested_print_proofs_pause_only_visual_outer_frame(tmp_path):
    body=(r'\begin{proof}\proves{a}Outer first.'
          r'\begin{proof}\proves{b}Inner first.'
          r'\begin{pharosexplanation}Inner note.\end{pharosexplanation}'
          r'Inner last.\end{proof}Outer last.\end{proof}')
    entry=stage(tmp_path,body,[(1,'a'),(2,'b')])
    prepare_print_presentation(tmp_path,entry,['lemma'])
    value=entry.read_text(encoding='utf-8')
    import re
    depth=maximum=0
    for action in re.findall(r'\\(begin|end)\{pharosproofblock\}',value):
        depth+=1 if action=='begin' else -1;maximum=max(maximum,depth)
        assert depth>=0
    assert depth==0 and maximum==1
    assert value.count(r'\begin{proof}')==value.count(r'\end{proof}')==2
    assert value.count(r'\popQED')==2
    assert r'\begin{pharosproofblock}{证明（续）：\ref{a}}' in value

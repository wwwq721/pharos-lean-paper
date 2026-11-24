"""Actual Blueprint parser with no former frequency or nesting gates."""
import shutil
import pytest
from pharos.blueprint import register_document
from pharos.orchestration.paper_structure import ASSETS,check_structure,source_set


def specimen(root,body):
    shutil.copytree(ASSETS,root/'src')
    entry=root/'src/content.tex';entry.write_text(body,encoding='utf-8')
    register_document(root,entry)
    return entry


def inspect(root,entry): return check_structure(source_set(root,entry))


def test_pending_mathlib_empty_and_once_used_standalone_nodes_are_allowed(tmp_path):
    body=(r'\begin{definition}\label{def:n}\lean{Nat}\mathlibok 自然数。\end{definition}'
        r'\begin{lemma}\label{lem:library}\uses{def:n}\lean{Eq.refl}\mathlibok 自反性。\end{lemma}'
        r'\begin{lemma}\label{lem:pending}\uses{def:n}\lean{Unknown.candidate} 待证节点。\end{lemma}'
        r'\begin{pharosproof}{lem:library}\leanok\end{pharosproof}'
        r'\begin{lemma}\label{lem:one}\uses{def:n} 小引理。\end{lemma}'
        r'\begin{pharosproof}{lem:one}\uses{lem:library} 由引理~\ref{lem:library}。\end{pharosproof}')
    result=inspect(tmp_path,specimen(tmp_path,body))
    assert result['status']=='pass',result['issues']
    nodes={n['label']:n for n in result['nodes']}
    assert nodes['lem:pending']['proofs']==[]
    assert nodes['lem:one']['statement_uses']==['def:n']
    assert nodes['lem:one']['proofs'][0]['uses']==['lem:library']
    assert nodes['lem:library']['proofs'][0]['target_node_id']==nodes['lem:library']['node_id']


@pytest.mark.parametrize('proof',[r'\begin{proof}text\end{proof}',r'\begin{pharosproof}{lem:missing}text\end{pharosproof}'])
def test_ordinary_or_wrong_target_proof_rejected(tmp_path,proof):
    entry=specimen(tmp_path,r'\begin{lemma}\label{lem:a} A.\end{lemma}'+proof)
    assert inspect(tmp_path,entry)['status']=='fail'


def test_missing_dependency_rejected(tmp_path):
    entry=specimen(tmp_path,r'\begin{lemma}\label{lem:a}\uses{missing} A.\end{lemma}')
    assert inspect(tmp_path,entry)['status']=='fail'


def test_macro_change_invalidates_source_fingerprint(tmp_path):
    entry=specimen(tmp_path,r'\begin{lemma}\label{lem:a} A.\end{lemma}')
    old=source_set(tmp_path,entry)
    with (tmp_path/'src/macros/common.tex').open('a',encoding='utf-8') as stream: stream.write('\n% changed\n')
    assert source_set(tmp_path,entry)['source_fingerprint'] != old['source_fingerprint']

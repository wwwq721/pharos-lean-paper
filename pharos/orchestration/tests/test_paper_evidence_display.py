"""Real native pages label author declarations separately from actual evidence."""
from pathlib import Path
import shutil
from pharos.orchestration.paper import blueprint_web
from pharos.orchestration.paper_structure import ASSETS


def test_plain_native_graph_and_statement_pages_do_not_promote_author_marks_or_candidates(tmp_path):
    src=tmp_path/'src';shutil.copytree(ASSETS,src)
    body=(r'\section{Display fixture}'
          r'\begin{lemma}\label{author}\leanok\lean{Eq.refl} Author declaration.\end{lemma}'
          r'\begin{pharosproof}{author}\leanok\end{pharosproof}'
          r'\begin{lemma}\label{library}\mathlibok\lean{Nat.even_mul_succ_self} Author library declaration.\end{lemma}'
          r'\begin{pharosproof}{library}\leanok\end{pharosproof}'
          r'\begin{lemma}\label{unknown}\lean{Unknown.pending} Unresolved name.\end{lemma}')
    # This renderer fixture uses the upstream proof syntax in staged content;
    # source policy is independently enforced by the real Blueprint adapter.
    body=body.replace(r'\begin{pharosproof}{author}',r'\begin{proof}\proves{author}').replace(r'\begin{pharosproof}{library}',r'\begin{proof}\proves{library}').replace(r'\end{pharosproof}',r'\end{proof}')
    (src/'content.tex').write_bytes(body.encode('utf-8'))
    output=tmp_path/'web';blueprint_web(src/'web.tex',output)
    pages=[p.read_text(encoding='utf-8') for p in output.glob('*.html')]
    assert pages
    for html in pages:
        assert 'pharos-evidence-status' in html
        assert '此渲染器未查询' in html and '未读取真实核验回执' in html
        assert '✓' not in html and 'Lean declarations' not in html
        assert 'this is in Mathlib' not in html and 'is formalized' not in html and 'ancestors are formalized' not in html
    all_pages='\n'.join(pages)
    assert '作者标记：完成' in all_pages
    assert '候选搜索：Unknown.pending' in all_pages
    assert '不保证名称存在' in all_pages
    assert '作者以 mathlibok' in (output/'dep_graph_document.html').read_text(encoding='utf-8')

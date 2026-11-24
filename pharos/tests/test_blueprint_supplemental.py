import os
import shutil
from pathlib import Path
import pytest

@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native environment required')
def test_declared_but_unexecuted_tex_is_not_a_math_node(tmp_path):
    from pharos.blueprint import parse_document
    assets=Path(__file__).resolve().parents[2]/'agents/resources/default-style'
    for name in ('web.tex','print.tex','macros/common.tex','macros/web.tex','macros/print.tex'):
        target=tmp_path/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(assets/name,target)
    (tmp_path/'content.tex').write_text(r'\begin{lemma}\label{a} A.\end{lemma}',encoding='utf-8')
    (tmp_path/'reserve.tex').write_text(r'\begin{proof} Not executed.\end{proof}',encoding='utf-8')
    manifest={'schema_version':1,'document_id':'cc5f5cc2-2e79-4880-a8f6-09c59c290867',
              'entry':'content.tex','web_entry':'web.tex','print_entry':'print.tex','supplementary_inputs':['reserve.tex']}
    result=parse_document(tmp_path,manifest)
    assert not result['problems'] and len(result['nodes'])==1
    assert result['source_origins']['reserve.tex']==['author_declared']

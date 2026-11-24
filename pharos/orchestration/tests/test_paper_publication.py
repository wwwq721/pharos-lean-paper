"""Real Windows filesystem races; no model or TeX compiler involved."""
import hashlib,json,os,subprocess,sys
from pathlib import Path
import pytest
from pharos.orchestration.paper_publication import publish_new_pdf,pdf_identity,guard_pdf

pytestmark=pytest.mark.skipif(os.name!='nt',reason='native Windows publication contract')


def prepared(root):
    source=root/'incoming.pdf';source.write_bytes(b'%PDF-1.7\nCOMPLETE\n%%EOF')
    return source,hashlib.sha256(source.read_bytes()).hexdigest(),pdf_identity(source)


def test_actual_windows_publication_denies_other_process_write_and_atomic_replace(tmp_path):
    source,sha,identity=prepared(tmp_path);target=tmp_path/'result.pdf';racer=tmp_path/'racer.pdf';racer.write_bytes(b'OUTSIDE')
    code=r"""
from pathlib import Path
import json,os,sys
p=Path(sys.argv[1]);r=Path(sys.argv[2]);result={}
try:p.write_bytes(b'OUTSIDE WRITE');result['write_blocked']=False
except OSError:result['write_blocked']=True
try:os.replace(r,p);result['replace_blocked']=False
except OSError:result['replace_blocked']=True
print(json.dumps(result))
"""
    with publish_new_pdf(source,target,expected_pdf_sha256=sha,expected_identity=identity):
        result=subprocess.run([sys.executable,'-c',code,str(target),str(racer)],capture_output=True,text=True,check=True,timeout=15)
        assert json.loads(result.stdout)=={'write_blocked':True,'replace_blocked':True}
    assert hashlib.sha256(target.read_bytes()).hexdigest()==sha
    assert pdf_identity(target)==identity and racer.read_bytes()==b'OUTSIDE'


def test_kernel_no_replace_preserves_target_that_already_exists(tmp_path):
    source,sha,identity=prepared(tmp_path);target=tmp_path/'result.pdf';target.write_bytes(b'NEWER OUTSIDE FILE')
    old_identity=pdf_identity(target)
    with pytest.raises(ValueError,match='appeared at publication'):
        with publish_new_pdf(source,target,expected_pdf_sha256=sha,expected_identity=identity): pass
    assert target.read_bytes()==b'NEWER OUTSIDE FILE' and pdf_identity(target)==old_identity
    assert hashlib.sha256(source.read_bytes()).hexdigest()==sha


def test_incoming_identity_or_bytes_change_refuses_publication(tmp_path):
    source,sha,identity=prepared(tmp_path);target=tmp_path/'result.pdf'
    source.write_bytes(b'ALTERED')
    with pytest.raises(ValueError,match='bytes changed'):
        with publish_new_pdf(source,target,expected_pdf_sha256=sha,expected_identity=identity): pass
    assert not target.exists()


def test_acceptance_guard_blocks_other_process_mutation(tmp_path):
    source,sha,identity=prepared(tmp_path)
    with guard_pdf(source,sha,identity):
        result=subprocess.run([sys.executable,'-c',"from pathlib import Path;import sys;Path(sys.argv[1]).write_bytes(b'BAD')",str(source)],capture_output=True,text=True,timeout=15)
        assert result.returncode!=0
    assert hashlib.sha256(source.read_bytes()).hexdigest()==sha

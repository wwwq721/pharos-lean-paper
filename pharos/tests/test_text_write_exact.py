"""Windows byte-exact writing, using public service calls and isolated data."""
import hashlib
import os
from pathlib import Path
import pytest
from pharos.core._util import atomic_text, utf8_text
from pharos.service import ResearchService


def test_atomic_text_preserves_bom_unicode_and_all_newlines(tmp_path):
    path=tmp_path/'exact.txt'
    for text in ('中文\n第二行\n','中文\r\n第二行\r\n','\ufeff中文\r\nLF\nCR\rEnd', '🌿\r\n'):
        atomic_text(path,text)
        assert path.read_bytes()==text.encode('utf-8')
    assert utf8_text(b'a\r\nb\rc\n')=='a\nb\nc\n'


def test_atomic_failure_preserves_original_and_cleans_temp(tmp_path, monkeypatch):
    path=tmp_path/'exact.txt';path.write_bytes(b'old\r\n')
    def fail(*args):raise OSError('fixture replace failure')
    monkeypatch.setattr(os,'replace',fail)
    with pytest.raises(OSError):atomic_text(path,'changed\r\n')
    assert path.read_bytes()==b'old\r\n' and list(tmp_path.iterdir())==[path]


def test_public_ordinary_file_writes_exact_bytes_across_cas(tmp_path):
    service=ResearchService(tmp_path)
    def call(name,args):return service.call(name,args,author='fixture',caller='fixture')
    path=tmp_path/'notes/中文.txt'
    expected=None
    for text in ('\ufeff一\r\n二\r\n','混合\r\n二\n三\r四','最后\n'):
        saved=call('file_write',{'path':'notes/中文.txt','text':text,'expected_sha256':expected})
        assert path.read_bytes()==text.encode('utf-8')
        assert saved['sha256']==call('file_read',{'path':'notes/中文.txt'})['sha256']
        expected=saved['sha256']
    with pytest.raises(ValueError,match='conflict'):
        call('file_write',{'path':'notes/中文.txt','text':'bad','expected_sha256':'0'*64})
    assert path.read_bytes()=='最后\n'.encode('utf-8')


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'),reason='native Blueprint required')
def test_public_blueprint_cas_preserves_requested_bytes(tmp_path):
    service=ResearchService(tmp_path)
    def call(name,args):return service.call(name,args,author='fixture',caller='fixture')
    draft=call('blueprint_document_create',{'lean_name':'Nat.zero'})
    path=tmp_path/draft['entry'];original=path.read_bytes().decode('utf-8-sig').replace('\r\n','\n')
    expected=hashlib.sha256(path.read_bytes()).hexdigest()
    versions=['\ufeff'+original.replace('\n','\r\n')+'% 中文 CRLF\r\n',
              '\ufeff'+original.replace('\n','\r\n',1)+'% mixed\r\n% LF\n',
              original+'% final LF\n']
    for text in versions:
        result=call('blueprint_source_write',{'document':draft['manifest_path'],'path':draft['entry'],
                   'text':text,'expected_sha256':expected})
        assert path.read_bytes()==text.encode('utf-8')
        assert result['sha256']==hashlib.sha256(text.encode('utf-8')).hexdigest()
        expected=result['sha256']
    with pytest.raises(ValueError,match='version conflict'):
        call('blueprint_source_write',{'document':draft['manifest_path'],'path':draft['entry'],
             'text':'old','expected_sha256':'0'*64})

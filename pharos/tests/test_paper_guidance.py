"""Four public writing routes share a fixed raw guide and one paper interface."""
import hashlib
import shutil
import pytest
from pharos.resources import PROGRAM,guidance,module_specs,route_files
from pharos.orchestration.paper_delivery import GUIDE,GUIDE_SHA256,policy

ROLES=('author','section_writer','reporter','acceptance')


def read_all(**query):
    text='';offset=0;sha=None
    while True:
        page=guidance(**query,offset=offset,limit=1000,expected_sha256=sha)
        sha=page['sha256'];text+=page['text']
        if page['next_offset'] is None: return text,sha
        offset=page['next_offset']


def test_four_actual_routes_read_same_complete_interface_and_raw_guide():
    assert hashlib.sha256((PROGRAM/GUIDE).read_bytes()).hexdigest()==GUIDE_SHA256
    for role in ROLES:
        query={'module':'paper_writing','route':role}
        rows=guidance(**query)['files']
        shared=[r for r in rows if r.get('resource')=='paper_interface']
        assert len(shared)==1
        text,sha=read_all(**query,path='paper_interface')
        assert text==(PROGRAM/'docs/paper.md').read_bytes().decode('utf-8-sig')
        guides=[r for r in rows if r['source']==GUIDE]
        assert len(guides)==1
        original,original_sha=read_all(**query,path=guides[0]['path'])
        assert original_sha==GUIDE_SHA256 and original==(PROGRAM/GUIDE).read_bytes().decode('utf-8')


def test_policy_freezes_raw_guide_and_minimal_adaptation():
    value,sha=policy()
    assert value['schema_version']==5
    assert value['guide']['html'].encode('utf-8')==(PROGRAM/GUIDE).read_bytes()
    assert value['guide']['sha256']==GUIDE_SHA256
    assert value['adaptation']['interface']=='docs/paper.md'
    assert 'nested_module_sha256' not in value


def test_changed_guide_is_rejected(tmp_path,monkeypatch):
    from pharos.orchestration import paper_delivery
    for spec in module_specs().values():
        for name in spec['files']:
            if name.startswith('agents/') or name=='docs/paper.md':
                dest=tmp_path/name;dest.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(PROGRAM/name,dest)
    with (tmp_path/GUIDE).open('ab') as stream: stream.write(b'\nchanged')
    monkeypatch.setattr(paper_delivery,'ROOT',tmp_path)
    with pytest.raises(ValueError,match='snapshot changed'): policy()

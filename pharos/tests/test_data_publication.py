"""Small, real NTFS/HTTP rehearsals. No production configuration or model."""
import json
import mmap
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='NTFS publication')
if os.name == 'nt':
    import win32security as sec
    from pharos.data_publication import Publication, snapshot
    from pharos.maintenance import DataAccess, MaintenanceActive
    from pharos import publication_inventory as inventory
    from pharos.publication_windows import TreeBarrier


def _dacl(path):
    d = sec.GetFileSecurity(str(path), 4)
    return sec.ConvertSecurityDescriptorToStringSecurityDescriptor(d, 1, 4)


def _child(code, *params):
    return subprocess.run([sys.executable, '-B', '-c', code, *map(str, params)],
                          capture_output=True, text=True, timeout=30)


def http_request(endpoint, path, *, payload=None, token=None):
    from urllib.error import HTTPError
    from urllib.request import ProxyHandler, Request, build_opener
    headers = {'Content-Type':'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = Request(endpoint + path, data=json.dumps(payload).encode() if payload is not None else None,
                      headers=headers)
    try:
        response = build_opener(ProxyHandler({})).open(request, timeout=20)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, json.loads(response.read())


@pytest.fixture
def sample(tmp_path, monkeypatch):
    root, stage, deps = [tmp_path / name for name in ('live', 'incoming', 'deps')]
    root.mkdir()
    (root / 'original.md').write_text('original')
    stage.mkdir()
    (stage / 'result.md').write_text('accepted')
    lean = stage / 'lean'
    lean.mkdir()
    (deps / 'mathlib4').mkdir(parents=True)
    (deps / 'mathlib4/lakefile.lean').write_text('')
    package = deps / '.lake/packages/library/sub'
    package.mkdir(parents=True)
    (package / 'lakefile.toml').write_text('')
    monkeypatch.setattr(inventory, 'LEAN_DEPENDENCIES', deps)
    for name in ('mathlib4', '.lake/packages'):
        inventory.install_planned_link(staging=stage, relative_path='lean/' + name, entry={
            'type':'external_link', 'target':str(deps / name), 'link_kind':'junction'})
    (lean / 'lakefile.toml').write_text('[[lean_lib]]\nname="MyMathProject"')
    (lean / 'lean-toolchain').write_text('leanprover/lean4:v4.35.0')
    manifest = {'packagesDir':'.lake/packages','packages':[
        {'type':'path','name':'mathlib','dir':'mathlib4'},
        {'type':'git','name':'library','subDir':'sub','configFile':'lakefile.toml'}]}
    (lean / 'lake-manifest.json').write_text(json.dumps(manifest))
    source = snapshot(root)
    (stage / 'blueprint').mkdir()
    (stage / 'blueprint/migration.json').write_text(json.dumps({
        'knowledge_schema_version':'3', 'output_manifest_sha256':snapshot(stage)['migration_output_sha256'],
        'needs_final_manifest_reconciliation':False, 'input_generation':source['migration_sha256'],
        'validation':{'input_generation':source['migration_sha256'], 'current_full_input_generation_rechecked':True}}))
    job = Publication(root)
    state = job.begin(stage, source['complete_sha256'], snapshot(stage)['complete_sha256'])
    return job, state, deps


def test_ntfs_ordinary_writer_and_acl_restore(tmp_path):
    tree = tmp_path / 'tree'
    folder = tree / 'sub'
    folder.mkdir(parents=True)
    origin = folder / 'original.txt'
    origin.write_text('original')
    alias = tmp_path / 'external-hardlink'
    alias.hardlink_to(origin)
    acl = [_dacl(p) for p in (tree, folder, origin, alias)]
    guard = TreeBarrier(tmp_path / 'acl.sqlite')
    with origin.open('r+b') as old_writer:
        with pytest.raises(OSError):
            with guard.hold(tree):
                pytest.fail('A pre-opened writer was accepted')
        old_writer.seek(0)
        old_writer.write(b'original')
    with origin.open('r+b') as handle:
        mapping = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_WRITE)
    try:
        with pytest.raises(OSError):
            with guard.hold(tree):
                pytest.fail('A persistent writable mapping was accepted')
    finally:
        mapping.close()
    with guard.hold(tree):
        result = _child("""
import sys
from pathlib import Path
f,alias=map(Path,sys.argv[1:])
ops=[lambda:f.write_text('bad'),lambda:alias.write_text('bad'),lambda:f.unlink(),
     lambda:f.rename(f.with_suffix('.bad')),lambda:(f.parent/'extra').write_text('bad'),
     lambda:(f.parent/'new-dir').mkdir(),lambda:f.parent.rename(f.parent.with_name('other'))]
for action in ops:
    try: action()
    except PermissionError: continue
    raise AssertionError('direct write unexpectedly succeeded')
""", origin, alias)
        assert result.returncode == 0, result.stderr
    assert origin.read_text() == 'original'
    assert [_dacl(p) for p in (tree, folder, origin, alias)] == acl
    (folder / 'after').write_text('writable')


def test_process_death_recovers_permissions(tmp_path):
    tree = tmp_path / 'tree'
    tree.mkdir()
    acl = _dacl(tree)
    journal = tmp_path / 'acl.sqlite'
    killed = _child("""
import sys,os
from pharos.publication_windows import TreeBarrier
with TreeBarrier(sys.argv[1]).hold(sys.argv[2]): os._exit(73)
""", journal, tree)
    assert killed.returncode == 73, killed.stderr
    with pytest.raises(PermissionError):
        (tree / 'new').write_text('x')
    TreeBarrier(journal).restore()
    assert _dacl(tree) == acl
    (tree / 'new').write_text('x')


def test_two_rename_interruption_and_restart(sample, monkeypatch):
    job, state, deps = sample
    root = job.root
    marker = job.access.marker
    result = _child("""
import os,sys
from pathlib import Path
from pharos import publication_inventory,publication_windows
from pharos.data_publication import Publication
publication_inventory.LEAN_DEPENDENCIES=Path(sys.argv[3])
original=publication_windows.move_directory
def crash(*args):
    original(*args)
    os._exit(73)
publication_windows.move_directory=crash
Publication(sys.argv[1]).position(sys.argv[2])
""", root, state['id'], deps)
    assert result.returncode == 73, result.stderr
    assert marker.exists() and not os.path.lexists(root)
    from pharos.api import create_app
    from pharos.service import ResearchService
    from fastapi.testclient import TestClient
    client = TestClient(create_app(ResearchService(root)), base_url='http://127.0.0.1', client=('127.0.0.1', 1))
    assert client.get('/health').json()['result']['status'] == 'maintenance'
    response = client.post('/v2/tools/task_list',json={'arguments':{}})
    assert response.status_code == 503
    assert not root.exists()
    assert job.recover(state['id'])['phase'] == 'positioned'
    assert (root / 'result.md').read_text() == 'accepted'
    assert client.post('/v2/tools/task_list',json={}).status_code == 503
    final = snapshot(root)['complete_sha256']
    assert job.activate(state['id'], final)['phase'] == 'committed'
    assert client.post('/v2/tools/task_list',json={'arguments':{}}).status_code == 200
    assert (deps / 'mathlib4/lakefile.lean').exists()
    assert job.rollback(state['id'])['phase'] == 'old_positioned'
    assert (root / 'original.md').read_text() == 'original'
    assert (Path(state['stage']) / 'result.md').exists()
    job.finish_rollback(state['id'])
    assert not job.access.paused()


def test_unknown_name_retained_and_new_work_prevents_rollback(sample):
    from pharos.publication_windows import move_directory
    job, state, _ = sample
    jid, root = state['id'], job.root
    job.save(state, 'moving')
    move_directory(root, state['old'], state['original_id'])
    root.mkdir()
    (root / 'unrelated').write_text('retain')
    with pytest.raises(ValueError):
        job.recover(jid)
    assert (root / 'unrelated').read_text() == 'retain'
    root.rename(root.with_name('preserved-unrelated'))
    job.recover(jid)
    job.activate(jid, snapshot(root)['complete_sha256'])
    (root / 'new-result').write_text('new work')
    with pytest.raises(ValueError, match='generation changed'):
        job.rollback(jid)
    assert (root / 'new-result').read_text() == 'new work'
    assert (Path(state['old']) / 'original.md').exists() and job.access.paused()
    assert job.retain(jid, snapshot(root)['complete_sha256'])['phase'] == 'retained'
    assert job.recover(jid)['phase'] == 'retained' and not job.access.paused()


def test_external_links_and_subdir(sample):
    job, state, deps = sample
    stage = Path(state['stage'])
    docs, before = inventory.generation(stage)
    assert docs['lean/mathlib4']['type'] == docs['lean/.lake/packages']['type'] == 'external_link'
    (deps / 'mathlib4/not-copied').write_text('external')
    assert inventory.generation(stage)[1] == before
    for relative, target in [('lean/mathlib4',deps / '.lake/packages'),
                             ('lean/.lake/packages/arbitrary', deps / '.lake/packages'),
                             ('elsewhere', deps / 'mathlib4')]:
        with pytest.raises(ValueError):
            inventory.install_planned_link(staging=stage, relative_path=relative, entry={
                'type':'external_link','link_kind':'junction','target':str(target)})
    inventory.validate_lean_attachments(stage)
    path = stage / 'lean/lake-manifest.json'
    data = json.loads(path.read_bytes())
    data['packages'][1]['subDir'] = '../mathlib4'
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='subDir'):
        inventory.validate_lean_attachments(stage)


def test_private_public_admission_and_drain(sample):
    job, state, _ = sample
    jid = state['id']
    job.position(jid)
    with job.work(jid) as owner:
        with owner.request():
            (job.root / 'acceptance').write_text('done')
        with pytest.raises(MaintenanceActive):
            with DataAccess(job.root).request():
                pytest.fail()
        with pytest.raises(MaintenanceActive):
            job.position(jid)
        with pytest.raises(MaintenanceActive):
            with DataAccess(state['old']).request():
                pytest.fail('A cooperating writer entered the preserved source')
    assert (job.root / 'acceptance').read_text() == 'done'


def test_detached_request_drains_across_processes(tmp_path):
    root = tmp_path / 'root'
    access = DataAccess(root)
    with access.request():
        release = access.current.get().retain()
    finished = tmp_path / 'finished'
    process = subprocess.Popen([sys.executable,'-B','-c',"""
import sys
from pathlib import Path
from pharos.maintenance import DataAccess
with DataAccess(sys.argv[1]).lock('access.lock', exclusive=True, blocking=True):
    Path(sys.argv[2]).write_text('drained')
""",str(root),str(finished)])
    try:
        time.sleep(0.3)
        assert process.poll() is None and not finished.exists()
    finally:
        release()
    assert process.wait(15) == 0 and finished.read_text() == 'drained'


def test_real_http_inflight_write_invalidates_batch(sample, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from pharos.service import ResearchService
    from pharos.tests.test_mcp_bridge import serving
    job, state, _ = sample
    job.retain(state['id'], state['source_sha'])
    service = ResearchService(job.root)
    entered, proceed = threading.Event(), threading.Event()
    invoke = service._invoke
    def slow(name, args, context):
        if name == 'file_write':
            entered.set()
            assert proceed.wait(10)
        return invoke(name, args, context)
    monkeypatch.setattr(service, '_invoke', slow)
    with serving(service, []) as endpoint, ThreadPoolExecutor(2) as pool:
        writing = pool.submit(http_request, endpoint, '/v2/tools/file_write', payload={'arguments':{'path':'late.md','text':'retained'}})
        assert entered.wait(5)
        new = job.begin(state['stage'], state['source_sha'], state['candidate_sha'])
        positioning = pool.submit(job.position, new['id'])
        try:
            assert http_request(endpoint, '/health')[1]['result']['status'] == 'maintenance'
            assert http_request(endpoint, '/v2/tools/file_write', payload={'arguments':{'path':'unexpected','text':'bad'}})[0] == 503
            assert not positioning.done()
        finally:
            proceed.set()
        assert writing.result(10)[0] == 200
        with pytest.raises(ValueError, match='generation changed'):
            positioning.result(10)
        assert (job.root / 'late.md').read_text() == 'retained'
        assert not (job.root / 'unexpected').exists()
        job.retain(new['id'], snapshot(job.root)['complete_sha256'])
        assert http_request(endpoint, '/health')[1]['result']['status'] == 'ok'


def test_private_http_native_handoff_uses_public_contract(sample, monkeypatch):
    import secrets
    from pharos import api
    from pharos.service import ResearchService
    from pharos.tests import test_mcp_bridge as bridge
    job, state, _ = sample
    job.position(state['id'])
    token = secrets.token_hex(32)
    monkeypatch.setattr(bridge, 'create_app', lambda svc: api.create_app(svc, token=token))
    with job.work(state['id']) as owner:
        service = ResearchService(job.root)
        service.access = owner
        with bridge.serving(service, []) as endpoint:
            assert http_request(endpoint, '/health')[0] == 401
            def call(name, **args):
                status, body = http_request(endpoint, '/v2/tools/' + name, payload={'arguments':args}, token=token)
                assert status == 200, body
                return body['result']
            tid = call('task_create', goal='isolated native transport rehearsal', executor='host_agent')['task_id']
            provenance = {'source':'host_tool','tool':'fixture','run_id':'transport-fixture','harness':'fixture'}
            assert call('task_start', task_id=tid, provenance=provenance)['status'] == 'running'
            result = {'text':'sample handoff only'}
            provenance['receipt'] = {'run_id':provenance['run_id'],'output':result}
            assert call('task_result', task_id=tid, result=result, provenance=provenance)['status'] == 'completed'
            assert call('task_get', task_id=tid)['result'] == result
    assert job.access.paused()


def test_cli_root_override_keeps_logical_junction_name(tmp_path):
    import _winapi
    from pharos.config import load
    from pharos.service import ResearchService
    alias, other = tmp_path / 'official', tmp_path / 'unrelated'
    other.mkdir()
    _winapi.CreateJunction(str(other), str(alias))
    conf = tmp_path / 'settings.json'
    conf.write_text('{}')
    config = load(conf, root=alias)
    service = ResearchService(config['data_root'], config)
    assert service.root == alias and service.access.paused()
    with pytest.raises(MaintenanceActive):
        service.call('file_write', {'path':'new-file','text':'unexpected'})
    assert not list(other.iterdir())


def test_reviewed_withdrawal_survives_crash_before_old_root_restored(sample, monkeypatch):
    from pharos import publication_windows
    job, state, _ = sample
    jid = state['id']
    job.position(jid)
    (job.root / 'private-evidence').write_text('preserve')
    with pytest.raises(ValueError, match='Reviewed candidate generation changed'):
        job.rollback(jid, reviewed_sha=state['candidate_sha'])
    assert job.read()['phase'] == 'positioned'
    reviewed = snapshot(job.root)['complete_sha256']
    move = publication_windows.move_directory
    def interrupt_after_move(*args):
        move(*args)
        raise InterruptedError('test after moving the complete candidate')
    with monkeypatch.context() as m:
        m.setattr(publication_windows, 'move_directory', interrupt_after_move)
        with pytest.raises(InterruptedError):
            job.rollback(jid, reviewed_sha=reviewed)
    assert job.read()['withdrawn_sha'] == reviewed
    assert not job.root.exists() and job.access.paused()
    assert job.recover(jid)['phase'] == 'old_positioned'
    assert (Path(state['stage']) / 'private-evidence').read_text() == 'preserve'
    assert job.finish_rollback(jid)['phase'] == 'rolled_back'
    assert (job.root / 'original.md').read_text() == 'original'


@pytest.mark.parametrize('status,execution,allowed', [
    ('pending',None,True),('pending',{'run_id':'bound'},False),
    ('running',None,False),('unknown',None,False),('cancel_requested',None,False)])
def test_task_drain_requires_no_active_or_unresolved_writer(tmp_path,status,execution,allowed):
    from pharos.data_publication import check_tasks
    task = tmp_path / 'tasks/test/task.json'
    task.parent.mkdir(parents=True)
    task.write_text(json.dumps({'status':status, 'execution':execution}))
    if allowed:
        check_tasks(tmp_path)
    else:
        with pytest.raises(ValueError, match='outstanding task'):
            check_tasks(tmp_path)


def test_cooperating_writer_after_final_hash_and_commit_crash(sample):
    job, state, deps = sample
    job.position(state['id'])
    final_sha = snapshot(job.root)['complete_sha256']
    child = _child("""
import os,sys
from pathlib import Path
from pharos import publication_inventory
from pharos.data_publication import Publication
from pharos.maintenance import DataAccess,MaintenanceActive
publication_inventory.LEAN_DEPENDENCIES=Path(sys.argv[3])
job=Publication(sys.argv[1])
save=job.save
def crash(state,phase):
    if phase=='committed':
        for root in (job.root,Path(state['old'])):
            try:
                with DataAccess(root).request():
                    raise AssertionError('Cooperating writer entered before decision')
            except MaintenanceActive: pass
        save(state,phase)
        os._exit(73)
    save(state,phase)
job.save=crash
job.activate(sys.argv[2], sys.argv[4])
""",job.root,state['id'],deps,final_sha)
    assert child.returncode == 73, child.stderr
    assert job.read()['phase'] == 'committed'
    assert job.recover(state['id'])['phase'] == 'committed'
    assert not job.access.paused() and not (job.root / 'new').exists()
    (job.root / 'normal-after-recovery').write_text('valid new data')


def test_bootstrap_refuses_live_pid_or_occupied_port(tmp_path):
    import socket
    from pharos.data_publication import legacy_endpoint
    with pytest.raises(ValueError, match='still running'):
        with legacy_endpoint(os.getpid(), 12345):
            pytest.fail()
    former = subprocess.Popen([sys.executable, '-B', '-c', 'pass'])
    assert former.wait(10) == 0
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        listener.listen()
        with pytest.raises(OSError):
            with legacy_endpoint(former.pid, port):
                pytest.fail()
    with legacy_endpoint(former.pid, port), socket.socket() as racing_service:
        with pytest.raises(OSError):
            racing_service.bind(('127.0.0.1', port))


def test_protocol_two_never_calls_tree_acl_barrier(sample, monkeypatch):
    job, state, _ = sample
    def forbidden(*args, **kwargs):
        pytest.fail('Cooperative publication requested a tree ACL barrier')
    monkeypatch.setattr(TreeBarrier, 'restore', forbidden)
    monkeypatch.setattr(TreeBarrier, 'hold', forbidden)
    assert state['format'] == state['protection_protocol'] == 2
    state['previous'] = {'pid':os.getpid(), 'port':12345}
    job.save(state, state['phase'])
    # Historical PID may now belong to an unrelated live process. Protocol 2
    # must neither inspect nor terminate it on every maintenance operation.
    job.position(state['id'])
    with job.work(state['id']) as owner:
        with owner.request():
            (job.root / 'ordinary-result').write_text('retained')
    job.activate(state['id'], snapshot(job.root)['complete_sha256'])
    with DataAccess(job.root).request():
        assert (job.root / 'ordinary-result').read_text() == 'retained'


def test_legacy_positioned_adoption_is_explicit_and_version_bound(sample, monkeypatch):
    job, state, _ = sample
    job.position(state['id'])
    legacy = job.read()
    legacy['format'] = 1
    legacy.pop('protection_protocol')
    job.save(legacy, 'positioned')
    before = job.access.marker.read_bytes()
    with pytest.raises(ValueError, match='adopt-cooperative'):
        with job.work(state['id']):
            pytest.fail()
    current = snapshot(job.root)['complete_sha256']
    with pytest.raises(ValueError, match='generation changed'):
        job.adopt_cooperative(state['id'], state['source_sha'], '0' * 64)
    assert job.access.marker.read_bytes() == before
    with monkeypatch.context() as patch:
        patch.setattr(TreeBarrier, 'status', lambda self: {'rows':1, 'original':0, 'frozen':1,
            'unresolved':[{'path':'original', 'reason':'legacy frozen ACL needs restoration'}]})
        with pytest.raises(ValueError, match='Legacy ACL recovery'):
            job.adopt_cooperative(state['id'], state['source_sha'], current)
        assert job.access.marker.read_bytes() == before
    adopted = job.adopt_cooperative(state['id'], state['source_sha'], current)
    assert adopted['format'] == adopted['protection_protocol'] == 2
    assert adopted['phase'] == 'positioned' and job.access.paused()
    assert adopted['protection_transition']['from_format'] == 1
    assert adopted['candidate_id'] == state['candidate_id']
    with job.work(state['id']) as owner, owner.request():
        (job.root / 'after-adoption').write_text('ordinary write')


def test_already_original_legacy_acl_does_not_need_write_dac(tmp_path, monkeypatch):
    from pharos import publication_windows as windows
    tree = tmp_path / 'original-permissions'
    tree.mkdir()
    barrier = TreeBarrier(tmp_path / 'old.acl.sqlite')
    original = _dacl(tree)
    with barrier.database() as db, db:
        db.execute('INSERT INTO dirs VALUES(?,?,?,?)',
            (str(tree), json.dumps(windows.identity(tree)), original, 'not-the-current-descriptor'))
    assert barrier.status() == {'rows':1, 'original':1, 'frozen':0, 'unresolved':[]}
    def forbidden(*args, **kwargs):
        pytest.fail('Already original permissions requested WRITE_DAC')
    monkeypatch.setattr(windows, '_security_handle', forbidden)
    barrier.restore()
    assert barrier.status()['rows'] == 0 and _dacl(tree) == original


def test_accidental_direct_source_edit_is_detected_and_retained(sample):
    job, state, _ = sample
    job.position(state['id'])
    with pytest.raises(ValueError, match='generation changed'):
        with job.work(state['id']):
            # Unrelated apps are not blocked by ACL. An accidental direct edit
            # is detected, never converted into a successful private session.
            (Path(state['old']) / 'original.md').write_text('unexpected direct edit')
    assert job.read()['phase'] == 'positioned' and job.access.paused()
    assert (Path(state['old']) / 'original.md').read_text() == 'unexpected direct edit'


def test_in_place_edit_needs_no_tree_swap_and_rollback_preserves_results(tmp_path):
    import shutil
    root, backup = tmp_path / 'active', tmp_path / 'reviewed-backup'
    root.mkdir()
    (root / 'original.md').write_text('original')
    shutil.copytree(root, backup)
    job = Publication(root)
    original_id = snapshot(root)['identity']
    state = job.begin_edit(backup, snapshot(root)['complete_sha256'])
    assert state['layout'] == 'in_place' and state['phase'] == 'positioned'
    assert snapshot(root)['identity'] == original_id and backup.exists()
    with job.work(state['id']) as owner, owner.request():
        (root / 'new-research').write_text('preserve this new result')
    changed = snapshot(root)['complete_sha256']
    job.rollback(state['id'], reviewed_sha=changed)
    assert (root / 'original.md').read_text() == 'original'
    assert (Path(state['stage']) / 'new-research').read_text() == 'preserve this new result'
    job.finish_rollback(state['id'])
    assert not job.access.paused()

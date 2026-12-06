from __future__ import annotations

import json
import os
import subprocess
import time
import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from pathlib import Path

import pytest

import pharos.integrations.lean as lean_bridge


VERSION = "Lean (version 4.31.0-rc2, x86_64-w64-windows-gnu, commit test, Release)"


def test_literal_include_paths_follow_supported_lean_syntax(tmp_path):
    source = tmp_path / 'Demo.lean'
    code = r'''
/- include_str "ignored.txt" /- nested -/ -/
-- include_str "ignored.txt"
def quoted := "include_str \"ignored.txt\""
def raw := r##"include_str "ignored.txt""##
def quotedSyntax := `(include_str "ignored.txt")
def inTerm : (include_str "simple.txt") = "" := by rfl
def split := include_str -- comment
  ("inputs" / r#"with spaces.txt"#)
def duplicate := include_str ("inputs" / "with spaces.txt")
def interpolated := s!"value: {include_str "text.txt"}"
def escaped := include_str "un\u0069code.txt"
def calculated := include_str ("inputs" / (choose "other.txt"))
'''
    assert lean_bridge.lean_environment.literal_include_paths(source, code) == [
        tmp_path / 'simple.txt', tmp_path / 'inputs/with spaces.txt', tmp_path / 'text.txt', tmp_path / 'unicode.txt',
    ]


@pytest.fixture
def actual_paper_project(tmp_path):
    if os.name != 'nt':
        pytest.skip('The Pharos Lean runner and its evidence guard use Windows APIs')
    project = tmp_path / 'project'
    (project / 'Demo').mkdir(parents=True)
    (project / 'lean-toolchain').write_text('leanprover/lean4:v4.35.0\n')
    binary = lean_bridge.lean_environment.toolchain_bin(project)
    if not (binary / 'lean.exe').is_file():
        pytest.skip('Lean 4.35.0 is not installed for the live read-only regression')
    (project / 'lakefile.toml').write_text('name = "paper_fixture"\n[[lean_lib]]\nname = "Demo"\n')
    (project / 'lake-manifest.json').write_text(json.dumps({
        'version':'1.1.0', 'packagesDir':'.lake/packages', 'packages':[],
        'name':'paper_fixture', 'lakeDir':'.lake'}))
    for module, code in {
        'Leaf': 'module\npublic theorem seed : True := trivial\n',
        'Left': 'module\npublic import Demo.Leaf\npublic theorem left : True := seed\n',
        'Right': ('module\npublic import Demo.Leaf\n'
                  'public def rightText : String := include_str ("inputs" / r#"warm contents.txt"#)\n'
                  'public theorem right : True := seed\n'),
        'Warm': 'module\nimport Demo.Right\nimport Demo.Left\npublic theorem warm : True := right\n',
        'Cold': ('/- A header comment /- with a nested comment -/ -/\nmodule\n'
                 'import Demo.Right\nimport Demo.Left\n'
                 'public def expected : String := include_str "contents.txt"\n'
                 'public theorem cold : expected = "exact" := by decide\n'),
    }.items():
        (project / 'Demo' / (module + '.lean')).write_text(code, encoding='utf-8')
    (project / 'Demo/contents.txt').write_bytes(b'exact')
    (project / 'Demo/inputs').mkdir()
    (project / 'Demo/inputs/warm contents.txt').write_bytes(b'compiled')
    return project, binary


def test_real_research_and_paper_failures_keep_only_new_evidence(tmp_path, actual_paper_project, monkeypatch):
    from pharos.integrations import lean_check, lean_diagnostics

    project, binary = actual_paper_project
    monkeypatch.setenv('PHAROS_LEAN_TOOLCHAIN_BIN', str(binary))
    target = project / 'Demo/Broken.lean'
    original = 'module\nimport Demo.Leaf\npublic theorem broken : True := by exact 0\n'
    target.write_text(original, encoding='utf-8')
    options = {'source': 'project/Demo/Broken.lean', 'theorem': 'broken', 'project': project}
    first = lean_check.check_declaration(tmp_path, **options)
    assert first['status'] == 'error' and 'diagnostic' not in first, first['receipt'].get('error')
    partial = Path(first['receipt']['result'])
    assert partial.is_file()
    original_receipt = json.loads(partial.read_bytes())
    assert [row['module'] for row in lean_bridge._certified_modules(original_receipt)] == ['Demo.Leaf']
    assert Path(original_receipt['source_snapshot']['path']).read_bytes() == target.read_bytes()

    for paper in (False, True):
        if paper:
            for pointer in (tmp_path / 'formal/receipts/.pharos-owned/loads').glob('*.json'):
                pointer.unlink()
        target.write_text(original, encoding='utf-8')
        kwargs = {**options, 'paper_only': paper, 'runtime_root': tmp_path / 'runtime'}
        a = lean_check.check_declaration(tmp_path, **kwargs)
        b = lean_check.check_declaration(tmp_path, **kwargs)
        assert a['status'] == b['status'] == 'error', (a, b)
        assert a['receipt']['result'] is None and b['receipt']['result'] is None, (a, b)
        assert a['diagnostic']['id'] == b['diagnostic']['id'] and b['diagnostic']['count'] == 2, (a, b)
        target.write_text(original.replace('exact 0', 'exact 1'), encoding='utf-8')
        edited = lean_check.check_declaration(tmp_path, **kwargs)
        assert edited['status'] == 'error' and edited['receipt']['result'] is None, edited
        assert edited['diagnostic']['id'] != a['diagnostic']['id']
        assert not list((tmp_path / 'formal').glob('*/sources/' + hashlib.sha256(target.read_bytes()).hexdigest() + '.lean'))
    assert list((tmp_path / 'formal').glob('*/*.json')) == [partial]
    assert not list((tmp_path / 'runtime').glob('lean-checks/paper-*'))
    assert len(json.loads((tmp_path / lean_diagnostics.LOCATION).read_bytes())['entries']) == 4


def test_diagnostics_concurrent_updates_scope_and_unknown_environment(tmp_path, monkeypatch):
    from pharos.integrations import lean_diagnostics as notes

    proof = {'error': 'same error', 'source_sha256': 'fixed', 'target_input_fingerprint': 'exact'}
    task_id = 'a' * 24
    task = tmp_path / 'tasks' / task_id / 'task.json'
    task.parent.mkdir(parents=True)
    task.write_text('{}', encoding='utf-8')

    def record(receipt=proof, *, phase='compile', caller=task_id):
        result = notes.record(tmp_path, {**receipt, 'error_detail': {'stage': phase}}, 'error',
                            source='Proof.lean', theorem='x', mode='proof', paper_only=False,
                            caller=caller)
        assert 'diagnostic' in result, result
        return result['diagnostic']

    with ThreadPoolExecutor(max_workers=5) as pool:
        repeated = list(pool.map(lambda i: record(), range(15)))
    assert len({row['id'] for row in repeated}) == 1
    assert sorted(row['count'] for row in repeated) == list(range(1, 16))
    different = record(phase='publication')
    assert different['id'] != repeated[0]['id']
    unknown = {'error': 'same error'}
    assert record(unknown, caller='')['id'] != record(unknown, caller='')['id']
    assert len(notes.task_diagnostics(tmp_path, task_id)) == 2
    monkeypatch.setattr(notes, '_MAX_ENTRIES', 2)
    record(unknown, caller='')
    entries = json.loads((tmp_path / notes.LOCATION).read_bytes())['entries']
    assert len(entries) == 2 and all(row['task_id'] is None for row in entries)


def test_diagnostic_normalizes_only_generated_paths_and_keeps_errors(tmp_path):
    from pharos.integrations import lean_diagnostics as notes

    def record(name, original='Source.lean'):
        generated = tmp_path / name
        output = 'notice: ' + 'x' * 1700 + f'\n{generated}:1:1: error: actual failure in {original}'
        receipt = {'source_sha256': 'fixed', 'target_input_fingerprint': 'exact',
                   'stdout': output, 'diagnostic_transient_paths': {'check_source': str(generated)}}
        assert 'actual failure' in notes.compact_receipt(receipt)['stdout']
        return notes.record(tmp_path, receipt, 'error', source='Source.lean', theorem='x',
                            mode='proof', paper_only=False)['diagnostic']

    first = record('.pharos-check-one.lean')
    same = record('.pharos-check-two.lean')
    different = record('.pharos-check-three.lean', 'Different.lean')
    assert same == {**first, 'count': 2} and different['id'] != first['id']


def test_real_paper_check_leaves_guarded_project_unwritten(tmp_path, actual_paper_project, monkeypatch):
    from pharos.integrations import lean_check
    project, binary = actual_paper_project
    case = tmp_path / 'formal'
    runtime = tmp_path / 'runtime'
    monkeypatch.setenv('PHAROS_LEAN_TOOLCHAIN_BIN', str(binary))

    # Warm artifacts have an actual compiler receipt. Remove only the optional
    # lookup pointers to exercise a real private observation on the paper run.
    warm = lean_check.check_declaration(tmp_path, source='project/Demo/Warm.lean', theorem='warm', project=project)
    assert warm['status'] == 'verified', warm['receipt']
    for lookup in (case / 'receipts/.pharos-owned/loads').glob('*.json'):
        lookup.unlink()
    before = {path.relative_to(project): hashlib.sha256(path.read_bytes()).hexdigest()
              for path in project.rglob('*') if path.is_file()}
    starts = []
    original = lean_bridge._communicate_tree

    def capture(args, **kwargs):
        starts.append((args, kwargs['cwd']))
        if '--stdin' in args and Path(args[-1]).name == 'Cold.lean':
            with pytest.raises(PermissionError):
                (project / 'Demo/contents.txt').write_bytes(b'changed during Lean')
        return original(args, **kwargs)

    monkeypatch.setattr(lean_bridge, '_communicate_tree', capture)
    notices = lean_bridge.lean_evidence.ResolutionChanges([project], [project], [], lambda: None)
    try:
        cold = lean_check.check_declaration(tmp_path, source='project/Demo/Cold.lean', theorem='cold',
            project=project, paper_only=True, runtime_root=runtime)
        assert cold['status'] == 'verified', {key: cold['receipt'].get(key) for key in ('error', 'stdout', 'stderr')}
        hot = lean_check.check_declaration(tmp_path, source='project/Demo/Warm.lean', theorem='warm',
            project=project, paper_only=True, runtime_root=runtime)
        assert hot['status'] == 'verified', {key: hot['receipt'].get(key) for key in ('error', 'stdout', 'stderr')}
        notices.check()
    finally:
        notices.close()
    assert before == {path.relative_to(project): hashlib.sha256(path.read_bytes()).hexdigest()
                      for path in project.rglob('*') if path.is_file()}
    assert any('--stdin' in args and str(project / 'Demo/Cold.lean') == args[-1] for args, _ in starts)
    assert any(args[-1].endswith('Probe.lean') for args, _ in starts)
    assert all(Path(args[0]).name != 'lake.exe' and cwd.is_relative_to(runtime) for args, cwd in starts)
    assert not list((runtime / 'lean-checks').iterdir())
    for result in (cold, hot):
        path = tmp_path / result['receipt_file']
        assert path.parent == case / 'paper-receipts'
        receipt = json.loads(path.read_bytes())
        lean_bridge.lean_evidence.validate(receipt, receipt_path=path)
        assert receipt['source'] == str(tmp_path / result['source'])
        assert receipt['owned_build']['modules'] and all(not m['rebuilt'] for m in receipt['owned_build']['modules'])
    assert cold['declaration']['module'].startswith('source:')
    assert hot['declaration']['module'] == 'Demo.Warm'
    assert not (project / '.lake/build/lib/lean/Demo/Cold.olean').exists()

    # Deny mutation only on this disposable fixture, with its own user SID.
    # This also checks that the read leases request no write rights.
    import win32api
    import win32con
    import win32security
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    sid = win32security.ConvertSidToStringSid(win32security.GetTokenInformation(token, win32security.TokenUser)[0])
    account = '*' + sid
    subprocess.run(['icacls', str(project), '/deny', account + ':(OI)(CI)(WD,AD,WEA,WA,DE,DC)', '/q'],
                   check=True, capture_output=True)
    try:
        with pytest.raises(PermissionError):
            (project / 'denied.tmp').touch()
        with pytest.raises(PermissionError):
            (project / 'Demo/contents.txt').open('ab').close()
        read_only = lean_check.check_declaration(tmp_path, source='project/Demo/Cold.lean', theorem='cold',
            project=project, paper_only=True, runtime_root=runtime)
        assert read_only['status'] == 'verified', {key: read_only['receipt'].get(key) for key in ('error', 'stdout', 'stderr')}
    finally:
        subprocess.run(['icacls', str(project), '/remove:d', account, '/q'], check=True, capture_output=True)

    cold_path = tmp_path / cold['receipt_file']
    cold_receipt = json.loads(cold_path.read_bytes())
    assert cold_receipt['literal_includes'] == [
        {'path': str(project / 'Demo/contents.txt'), 'resolved': str(project / 'Demo/contents.txt'),
         'sha256': hashlib.sha256(b'exact').hexdigest()}]
    (project / 'Demo/contents.txt').write_bytes(b'now replaced')
    with pytest.raises(ValueError, match='Lean source attachment contents changed'):
        lean_bridge.lean_evidence.validate(cold_receipt, receipt_path=cold_path)

    hot_path = tmp_path / hot['receipt_file']
    hot_receipt = json.loads(hot_path.read_bytes())
    right = next(module for module in hot_receipt['owned_build']['modules'] if module['module'] == 'Demo.Right')
    assert right['literal_includes'][0]['sha256'] == hashlib.sha256(b'compiled').hexdigest()
    (project / 'Demo/inputs/warm contents.txt').write_bytes(b'now replaced')
    with pytest.raises(ValueError, match='Lean source attachment contents changed'):
        lean_bridge.lean_evidence.validate(hot_receipt, receipt_path=hot_path)
    stale_import = lean_check.check_declaration(tmp_path, source='project/Demo/Warm.lean', theorem='warm',
        project=project, paper_only=True, runtime_root=runtime)
    assert stale_import['status'] == 'error'
    assert 'current verified build of the imported module Demo.Right' in stale_import['receipt']['error']


def test_real_paper_check_refuses_cold_import(tmp_path, actual_paper_project):
    project, binary = actual_paper_project
    output = project / '.lake/build/lib/lean'
    output.mkdir(parents=True)
    source = project / 'Demo/Warm.lean'
    notices = lean_bridge.lean_evidence.ResolutionChanges([project], [project], [], lambda: None)
    try:
        result = lean_bridge.check_file(source, project, theorem='warm', toolchain_bin=binary,
            result_file=tmp_path / 'formal/paper-receipts/cold.json',
            read_only_project=True, runtime_root=tmp_path / 'run')
        assert result['status'] == 'error'
        assert 'needs a current verified build of the imported module Demo.Leaf' in result['error']
        notices.check()
    finally:
        notices.close()
    assert not list(output.iterdir())
    assert not (project / '.lake/config').exists()


def test_ordinary_and_paper_processes_share_alias_lock(tmp_path, actual_paper_project):
    import sys

    project, binary = actual_paper_project
    alias = tmp_path / 'alias'
    subprocess.run([os.environ['COMSPEC'], '/d', '/c', 'mklink', '/J', str(alias), str(project)],
                   check=True, capture_output=True)
    assert alias.resolve() == project
    entered, proceed = tmp_path / 'entered', tmp_path / 'proceed'
    harness = tmp_path / 'ordinary.py'
    harness.write_text(
        'from pathlib import Path\nimport json, sys, time\nfrom pharos.integrations import lean\n'
        'project, binary, entered, proceed, runtime, receipt = map(Path, sys.argv[1:])\n'
        'run = lean._communicate_tree\n'
        'def pause(args, **kwargs):\n'
        '    if Path(args[0]).name == "lake.exe" and not entered.exists():\n'
        '        entered.touch()\n'
        '        until = time.monotonic() + 20\n'
        '        while not proceed.exists() and time.monotonic() < until:\n'
        '            time.sleep(.01)\n'
        '    return run(args, **kwargs)\n'
        'lean._communicate_tree = pause\n'
        'result = lean.check_file(project / "Demo/Warm.lean", project, theorem="warm", toolchain_bin=binary,\n'
        '                         result_file=receipt, runtime_root=runtime)\n'
        'print(json.dumps({"status": result["status"], "error": result["error"]}, ensure_ascii=True))\n',
        encoding='utf-8')
    environment = {**os.environ, 'PYTHONPATH': str(Path(lean_bridge.__file__).parents[2])}
    worker = subprocess.Popen([sys.executable, '-B', str(harness), str(project), str(binary), str(entered),
        str(proceed), str(tmp_path / 'normal-run'), str(tmp_path / 'formal/receipts/ordinary.json')],
        env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8')
    try:
        wait_until = time.monotonic() + 20
        while not entered.is_file() and worker.poll() is None and time.monotonic() < wait_until:
            time.sleep(.02)
        assert entered.is_file()
        paper = lean_bridge.check_file(project / 'Demo/Warm.lean', alias, theorem='warm', toolchain_bin=binary,
            result_file=tmp_path / 'formal/paper-receipts/concurrent.json',
            read_only_project=True, runtime_root=tmp_path / 'paper-run', timeout=.40)
        assert paper['status'] == 'error' and 'timed out' in paper['error']
        assert paper['timings']['interrupted_stage']['stage'] == 'lock_wait'
        assert not (tmp_path / 'paper-run').exists()
    finally:
        proceed.touch()
        stdout, stderr = worker.communicate(timeout=80)
    assert not worker.returncode and json.loads(stdout)['status'] == 'verified', (stdout, stderr)


@pytest.mark.skipif(os.name != 'nt', reason='The test creates Windows directory junctions')
def test_distinct_projects_using_the_same_real_build_output_share_lock(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    environment = lean_bridge.lean_environment
    first, second, unrelated = (tmp_path / name for name in ('first', 'second', 'unrelated'))
    shared = tmp_path / 'compiled'
    shared.mkdir()
    for project in (first, second, unrelated):
        local = project / '.lake/build/lib'
        local.mkdir(parents=True)
        (project / 'lakefile.toml').write_text('name = "demo"\n[[lean_lib]]\nname = "Demo"\n')
        if project != unrelated:
            subprocess.run([os.environ['COMSPEC'], '/d', '/c', 'mklink', '/J', str(local / 'lean'), str(shared)],
                           check=True, capture_output=True)

    def attempt(project):
        with environment.project_lock(project) as acquired:
            return acquired

    with ThreadPoolExecutor(max_workers=1) as worker, environment.project_lock(first) as acquired:
        assert acquired
        assert not worker.submit(attempt, second).result()
        assert worker.submit(attempt, unrelated).result()
    assert attempt(second)


class FakeProcess:
    next_pid = 12345
    lake_stdout = ""
    timeout_lake = False
    timeout_cleanup = False
    killed = False

    def __init__(self, args, **kwargs):
        self.args = args
        self.pid = self.next_pid
        self.returncode = 0

    def communicate(self, timeout=None):
        if self.args[-1] == "--version":
            return VERSION, ""
        if self.timeout_cleanup:
            raise subprocess.TimeoutExpired(self.args, timeout, output="partial", stderr="")
        if self.timeout_lake:
            self.timeout_lake = False
            raise subprocess.TimeoutExpired(self.args, timeout, output="partial", stderr="")
        return self.lake_stdout, ""

    def kill(self):
        type(self).killed = True

    def wait(self, timeout=None):
        return 1


def project_and_source(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "lakefile.toml").write_text('name = "test"\n', encoding="utf-8")
    (project / "lean-toolchain").write_text("leanprover/lean4:v4.31.0-rc2\n", encoding="utf-8")
    (project / '.lake/build/lib/lean').mkdir(parents=True)
    source = tmp_path / "proof with spaces.lean"
    source.write_text("theorem demo : True := by trivial\n", encoding="utf-8")
    bin_dir = tmp_path / "leanprover--lean4---v4.31.0-rc2" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "lean.exe").touch()
    (bin_dir / "lake.exe").touch()
    return project, source, bin_dir


@pytest.mark.parametrize('budget,expected', [(None,3),(8,8),(90,30)])
def test_metadata_query_budget_keeps_success_values(tmp_path,monkeypatch,budget,expected):
    env=lean_bridge.lean_environment
    project=tmp_path/'project'; project.mkdir()
    package=project/'mathlib'; package.mkdir(); (package/'.git').mkdir()
    (project/'lake-manifest.json').write_text(json.dumps({'packages':[
        {'name':'mathlib','type':'path','dir':'mathlib'}]}),encoding='utf-8')
    calls=[]
    def query(args,**kw):
        calls.append(kw['timeout'])
        return SimpleNamespace(stdout='fixed-head\n' if kw.get('text') else b'')
    monkeypatch.setattr(env.subprocess,'run',query)
    diagnostics=[]
    original=env.project_build_metadata(project)
    current=env.project_build_metadata(project,remaining=(lambda:budget) if budget else None,
                                       diagnostics=diagnostics)
    assert original==current and diagnostics==[]
    assert calls==[3,3,expected,expected]
    assert set(current)=={'lean_toolchain','lake_manifest_sha256','mathlib'}


@pytest.mark.parametrize('query_kind',['revision','worktree_diff'])
def test_metadata_query_failure_diagnostic_is_not_valid_metadata(tmp_path,monkeypatch,query_kind):
    env=lean_bridge.lean_environment
    package=tmp_path/'mathlib'; package.mkdir(); (package/'.git').mkdir()
    (tmp_path/'lake-manifest.json').write_text(json.dumps({'packages':[
        {'name':'mathlib','type':'path','dir':'mathlib'}]}),encoding='utf-8')
    def query(args,**kw):
        if ('rev-parse' in args)==(query_kind=='revision'):
            raise subprocess.TimeoutExpired(args,kw['timeout'])
        return SimpleNamespace(stdout='head\n')
    monkeypatch.setattr(env.subprocess,'run',query)
    diagnostics=[]
    value=env.project_build_metadata(tmp_path,remaining=lambda:8,diagnostics=diagnostics)
    assert diagnostics==[{'query':query_kind,'path':str(package),'failure':'TimeoutExpired',
                         'timeout':8,'returncode':None}]
    assert 'worktree_diff_sha256' not in value['mathlib']
    assert not set(value).intersection({'diagnostics','query_errors'})
    with pytest.raises(ValueError,match='metadata query unavailable'):
        env.project_build_metadata(tmp_path)


def test_metadata_expired_query_returns_observed_diagnostics_before_deadline_recheck(tmp_path,monkeypatch):
    env=lean_bridge.lean_environment
    package=tmp_path/'mathlib'; package.mkdir(); (package/'.git').mkdir()
    (tmp_path/'lake-manifest.json').write_text(json.dumps({'packages':[
        {'name':'mathlib','type':'path','dir':'mathlib'}]}),encoding='utf-8')
    expired=False
    def remaining():
        if expired:
            raise subprocess.TimeoutExpired('whole-request deadline',0)
        return .001
    def query(args,**kw):
        nonlocal expired
        expired=True
        raise subprocess.TimeoutExpired(args,kw['timeout'])
    monkeypatch.setattr(env.subprocess,'run',query)
    diagnostics=[]
    observed=env.project_build_metadata(tmp_path,remaining=remaining,diagnostics=diagnostics)
    assert observed['mathlib']['path']==str(package)
    assert diagnostics[0]['failure']=='TimeoutExpired' and diagnostics[0]['timeout']==.001
    with pytest.raises(subprocess.TimeoutExpired):remaining()


def test_metadata_non_git_path_dependency_needs_no_registration(tmp_path,monkeypatch):
    package=tmp_path/'mathlib'; package.mkdir()
    (tmp_path/'lake-manifest.json').write_text(json.dumps({'packages':[
        {'name':'mathlib','type':'path','dir':'mathlib'}]}),encoding='utf-8')
    def forbidden(*args,**kwargs):
        raise AssertionError('A non-Git dependency must not require Git discovery')
    monkeypatch.setattr(lean_bridge.lean_environment.subprocess,'run',forbidden)
    diagnostics=[]
    result=lean_bridge.lean_environment.project_build_metadata(tmp_path,remaining=lambda:8,
                                                              diagnostics=diagnostics)
    assert result['mathlib']['path']==str(package) and diagnostics==[]


@pytest.mark.parametrize('when,kind',[('initial','unavailable'),('final','unavailable'),('final','changed')])
def test_metadata_failure_or_actual_drift_never_publishes_verified(tmp_path,monkeypatch,when,kind):
    project,source,binary=project_and_source(tmp_path)
    patch_process(monkeypatch,"'demo' does not depend on any axioms")
    actual_read=lean_bridge.lean_environment.project_build_metadata
    calls=0
    def read(*args,diagnostics=None,**kwargs):
        nonlocal calls
        calls+=1
        value=actual_read(*args,diagnostics=diagnostics,**kwargs)
        if when=='initial' or calls>1:
            if kind=='unavailable':
                diagnostics.append({'query':'revision','failure':'TimeoutExpired','timeout':8})
            else:
                (project/'lean-toolchain').write_text('a genuinely changed toolchain pin',encoding='utf-8')
                value=actual_read(*args,diagnostics=diagnostics,**kwargs)
        return value
    monkeypatch.setattr(lean_bridge.lean_environment,'project_build_metadata',read)
    dest=tmp_path/'metadata-failure.json'
    result=lean_bridge.check_file(source,project,theorem='demo',toolchain_bin=binary,result_file=dest)
    assert result['status']=='error' and result.get('proof_status')!='verified'
    if kind=='changed' and 'environment_check_failure' not in result:
        # The actual write is already refused by the original Windows input
        # pin before metadata can be reread. Keep that stronger refusal.
        assert os.name=='nt' and 'Permission denied' in result['error']
        assert (project/'lean-toolchain').read_text()=='leanprover/lean4:v4.31.0-rc2\n'
        assert result['error_detail']['code']=='publication_failed'
        assert not list(tmp_path.glob('metadata-failure.json.*.commit'))
        return
    failure=result['environment_check_failure']
    assert failure['query_diagnostics'] if kind=='unavailable' else failure['expected']!=failure['observed']
    assert json.loads(dest.read_bytes())['environment_check_failure']==failure
    assert not list(tmp_path.glob('metadata-failure.json.*.commit'))


def test_metadata_reader_observes_real_pin_change(tmp_path):
    pin=tmp_path/'lean-toolchain'
    pin.write_text('first-pin',encoding='utf-8')
    before=lean_bridge.lean_environment.project_build_metadata(tmp_path)
    pin.write_text('changed-pin',encoding='utf-8')
    after=lean_bridge.lean_environment.project_build_metadata(tmp_path)
    assert before['lean_toolchain']=='first-pin' and after['lean_toolchain']=='changed-pin'
    assert before!=after


def patch_process(monkeypatch, stdout=""):
    if stdout=='':
        stdout='PHAROS_DEPENDENCIES_V1:'+json.dumps({'schema_version':2,'root':'True','complete':True,
            'nodes':[{'name':'True','statement':'Prop','has_proof':False}],'edges':[],'imports':[]})
    if stdout.startswith("'demo'") or stdout.startswith('demo :') or stdout == 'unexpected Lean output':
        root = {'name': 'demo', 'statement': 'True', 'has_proof': True, 'has_value': True,
                'is_proposition': True, 'is_statement_definition': False}
        export = {'schema_version': 2, 'root': 'demo', 'complete': True, 'nodes': [root], 'edges': [], 'imports': []}
        stdout = 'PHAROS_DEPENDENCIES_V1:' + json.dumps(export) + '\n' + stdout.removeprefix('demo : True\n')
    monkeypatch.setattr(lean_bridge.lean_evidence, 'capture', lambda *a, **kw: {'complete': True, 'imports': []})
    FakeProcess.lake_stdout = stdout
    FakeProcess.timeout_lake = False
    FakeProcess.timeout_cleanup = False
    FakeProcess.killed = False
    monkeypatch.setattr(lean_bridge.subprocess, "Popen", FakeProcess)


def test_no_theorem_means_checked_not_verified(tmp_path, monkeypatch):
    project, source, bin_dir = project_and_source(tmp_path)
    patch_process(monkeypatch, "")

    result = lean_bridge.check_file(source, project, toolchain_bin=bin_dir, result_file=tmp_path / "r.json")

    assert result["status"] == "checked"
    assert result["axioms"] is None
    assert json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["status"] == "checked"


def test_named_declaration_is_captured_separately_from_axioms(tmp_path, monkeypatch):
    project, source, bin_dir = project_and_source(tmp_path)
    patch_process(monkeypatch, "demo : True\n'demo' does not depend on any axioms\n")
    receipt = lean_bridge.check_file(source, project, theorem="demo", toolchain_bin=bin_dir,
                                    capture_declaration=True, result_file=tmp_path / "r.json")
    assert receipt["status"] == "verified" and receipt["declaration"] == "demo : True"
    assert receipt["axioms"] == []


@pytest.mark.parametrize('interruption', ['serialization_timeout','source_change'])
def test_failed_private_receipt_never_publishes_verified(tmp_path, monkeypatch, interruption):
    project, source, binary = project_and_source(tmp_path)
    patch_process(monkeypatch, "'demo' does not depend on any axioms")
    path = tmp_path/'r.json'
    dumps = json.dumps
    link = os.link
    published = []
    interrupted = False

    def at_private_body(value, *args, **kwargs):
        nonlocal interrupted
        if value == 'verified' and not interrupted:
            interrupted = True
            assert not path.exists()
            assert list(tmp_path.glob('r.json.*.pending'))
            if interruption == 'serialization_timeout':
                raise subprocess.TimeoutExpired('private serialization', 0)
            source.write_text('theorem other : True := by trivial\n', encoding='utf-8')
        return dumps(value, *args, **kwargs)

    def observe_publication(candidate, destination):
        if Path(destination) == path:
            published.append(json.loads(Path(candidate).read_bytes())['status'])
        return link(candidate, destination)

    monkeypatch.setattr(json, 'dumps', at_private_body)
    monkeypatch.setattr(os, 'link', observe_publication)
    result = lean_bridge.check_file(source,project,theorem='demo',toolchain_bin=binary,result_file=path)
    assert published == ['error'] and json.loads(path.read_bytes()) == result
    assert result['proof_status'] == 'unchecked' and not list(tmp_path.glob('*.pending'))
    if interruption == 'serialization_timeout':
        assert result['error_detail'] == {'code':'timeout','stage':'receipt_serialize'}
    else:
        assert result['error_detail'] == {'code':'publication_failed','stage':'final_content_recheck'}
        assert 'changed' in result['error']


def test_cached_runner_uses_only_existing_import_directories(tmp_path, monkeypatch):
    project, source, bin_dir = project_and_source(tmp_path)
    compiled = project / ".lake/build/lib/lean"
    compiled.mkdir(parents=True, exist_ok=True)
    patch_process(monkeypatch, "'demo' does not depend on any axioms")
    receipt = lean_bridge.check_file(source, project, theorem="demo", toolchain_bin=bin_dir,
                                    runner="cached", result_file=tmp_path / "r.json")
    assert receipt["status"] == "verified" and receipt["runner"] == "cached"
    assert receipt["import_paths"] == [str(compiled.resolve())]


def test_wrong_declaration_cannot_be_promoted_by_an_axiom_line(tmp_path, monkeypatch):
    project, source, bin_dir = project_and_source(tmp_path)
    patch_process(monkeypatch, "other : True\n'demo' does not depend on any axioms")
    receipt = lean_bridge.check_file(source, project, theorem="demo", toolchain_bin=bin_dir,
                                    capture_declaration=True, result_file=tmp_path / "r.json")
    assert receipt["status"] == "error"


def test_allows_only_expected_foundation_axioms(tmp_path, monkeypatch):
    project, source, bin_dir = project_and_source(tmp_path)
    patch_process(monkeypatch, "'demo' depends on axioms: [propext, Classical.choice, Quot.sound]")

    result = lean_bridge.check_file(source, project, theorem="demo", toolchain_bin=bin_dir,
                                    result_file=tmp_path / "r.json")

    assert result["status"] == "verified"
    assert result["axioms"] == ["propext", "Classical.choice", "Quot.sound"]


def test_accepts_lean_no_axioms_output(tmp_path, monkeypatch):
    project, source, bin_dir = project_and_source(tmp_path)
    patch_process(monkeypatch, "'demo' does not depend on any axioms")

    result = lean_bridge.check_file(source, project, theorem="demo", toolchain_bin=bin_dir,
                                    result_file=tmp_path / "r.json")

    assert result["status"] == "verified"
    assert result["axioms"] == []


def test_rejects_sorry_ax_and_unknown_axiom_output(tmp_path, monkeypatch):
    project, source, bin_dir = project_and_source(tmp_path)
    for output in ("'demo' depends on axioms: [propext, sorryAx]", "unexpected Lean output"):
        patch_process(monkeypatch, output)
        result = lean_bridge.check_file(source, project, theorem="demo", toolchain_bin=bin_dir,
                                       result_file=tmp_path / (str(len(output)) + ".json"))
        assert result["status"] == "error"
        assert result["axioms"] is None or "sorryAx" in result["axioms"]
        assert result['proof_status'] == 'rejected'


def test_rejects_lexical_sorry_and_axiom(tmp_path):
    project, source, bin_dir = project_and_source(tmp_path)
    for text, phrase in (("theorem a : True := by sorry", "sorry"),
                         ("private axiom hidden : False", "declares an axiom")):
        source.write_text(text, encoding="utf-8")
        result = lean_bridge.check_file(source, project, toolchain_bin=bin_dir,
                                       result_file=tmp_path / (phrase+".json"))
        assert result["status"] == "error" and phrase in result["error"]


def test_timeout_terminates_process_tree(tmp_path, monkeypatch):
    project, source, bin_dir = project_and_source(tmp_path)
    patch_process(monkeypatch)
    FakeProcess.timeout_lake = True
    stopped = []
    monkeypatch.setattr(lean_bridge, "terminate_process_tree", lambda pid, grace: stopped.append((pid, grace)))

    result = lean_bridge.check_file(source, project, toolchain_bin=bin_dir, timeout=1,
                                    result_file=tmp_path / "timeout.json")

    assert result["status"] == "error" and "timed out" in result["error"]
    if os.name == "nt":
        assert FakeProcess.killed
    else:
        assert stopped == [(FakeProcess.next_pid, 0)]


def test_timeout_cleanup_does_not_wait_forever_for_inherited_pipe(tmp_path, monkeypatch):
    project, source, bin_dir = project_and_source(tmp_path)
    patch_process(monkeypatch)
    FakeProcess.timeout_lake = True
    FakeProcess.timeout_cleanup = True
    monkeypatch.setattr(lean_bridge, "terminate_process_tree", lambda pid, grace: None)

    result = lean_bridge.check_file(source, project, toolchain_bin=bin_dir, timeout=1,
                                    result_file=tmp_path / "timeout.json")

    assert result["status"] == "error" and "timed out" in result["error"]
    assert FakeProcess.killed


def test_receipt_records_project_toolchain_and_mathlib_manifest(tmp_path, monkeypatch):
    project, source, bin_dir = project_and_source(tmp_path)
    mathlib = project / "mathlib4"
    mathlib.mkdir()
    (mathlib / "lake-manifest.json").write_text('{"version":"1.2.0"}', encoding="utf-8")
    (project / "lake-manifest.json").write_text(
        json.dumps({"packages": [{"name": "mathlib", "type": "path", "dir": "mathlib4"}]}),
        encoding="utf-8")
    patch_process(monkeypatch)

    result = lean_bridge.check_file(source, project, toolchain_bin=bin_dir,
                                    result_file=tmp_path / "receipt.json")

    assert result["lean_toolchain"] == "leanprover/lean4:v4.31.0-rc2"
    assert result["lake_manifest_sha256"]
    assert result["mathlib"]["manifest_type"] == "path"
    assert result["mathlib"]["path"] == str(mathlib.resolve())
    assert result["mathlib"]["lake_manifest_sha256"]


def test_rejects_toolchain_mismatch(tmp_path, monkeypatch):
    project, source, bin_dir = project_and_source(tmp_path)
    (project / "lean-toolchain").write_text("leanprover/lean4:v4.99.0\n", encoding="utf-8")
    patch_process(monkeypatch)

    result = lean_bridge.check_file(source, project, toolchain_bin=bin_dir, result_file=tmp_path / "r.json")

    assert result["status"] == "error"
    assert "does not match project pin" in result["error"]


def test_frozen_source_preserves_exact_crlf_bytes(tmp_path):
    source = tmp_path / 'source.lean'
    source.write_bytes(b'theorem exact_bytes : True := by\r\n  trivial\r\n')
    receipt = tmp_path / 'receipts/check.json'
    initial = source.read_bytes()
    first = lean_bridge._freeze_source(source, receipt, initial)
    source.write_bytes(b'other version during freeze')
    second = lean_bridge._freeze_source(source, receipt, initial)
    source.write_bytes(initial)
    assert first == second
    assert Path(first['path']).read_bytes() == source.read_bytes()


def test_new_export_requires_actual_loaded_files():
    export = {'schema_version': 3, 'root': 'demo', 'complete': True,
              'scope': 'owned_source_closure_with_external_boundary',
              'nodes': [{'name': 'demo', 'statement': 'True', 'has_proof': True}],
              'edges': [], 'imports': [], 'loaded_artifacts': []}
    with pytest.raises(ValueError, match='loaded-file'):
        lean_bridge._dependency_output('PHAROS_DEPENDENCIES_V1:' + json.dumps(export), 'demo')


def test_namespace_shadow_missing_module_does_not_fall_through(tmp_path):
    from pharos.integrations import lean_evidence
    first, second = tmp_path / 'first', tmp_path / 'second'
    (first / 'Pkg').mkdir(parents=True)
    (second / 'Pkg').mkdir(parents=True)
    (second / 'Pkg/Missing.olean').write_bytes(b'shadowed')
    with pytest.raises(ValueError, match='Missing cached Lean module'):
        lean_evidence.resolve_module('Pkg.Missing', [str(first), str(second)], tmp_path / 'toolchain/bin')


def test_package_override_cannot_bypass_locked_external_preflight(tmp_path):
    (tmp_path / 'lake-manifest.json').write_text('{"packages":[]}', encoding='utf-8')
    (tmp_path / '.lake').mkdir()
    (tmp_path / '.lake/package-overrides.json').write_text(
        '[{"name":"new_remote","type":"git","url":"https://invalid.example/dependency"}]',
        encoding='utf-8')
    with pytest.raises(ValueError, match='Package overrides'):
        lean_bridge._preflight_dependencies(tmp_path)


def test_declaration_mode_reads_data_type_without_claiming_a_proof(tmp_path, monkeypatch):
    project, source, binary = project_and_source(tmp_path)
    node = {'name': 'demo', 'kind': 'inductive', 'statement': 'Type', 'has_proof': False}
    exported = {'schema_version': 2, 'root': 'demo', 'complete': True, 'nodes': [node],
                'edges': [], 'imports': []}
    patch_process(monkeypatch, 'PHAROS_DEPENDENCIES_V1:' + json.dumps(exported))
    target = tmp_path / 'receipt.json'
    checked = lean_bridge.check_file(source, project, theorem='demo', mode='declaration',
                                     toolchain_bin=binary, result_file=target)
    assert checked == json.loads(target.read_bytes())
    assert checked['status'] == 'checked' and checked['proof_status'] == 'not_checked'
    assert checked['axioms'] is None and checked['root_declaration'] == node
    refused = lean_bridge.check_file(source, project, theorem='demo', toolchain_bin=binary, result_file=target)
    assert refused['status'] == 'error'


def test_existing_deadline_includes_time_before_lean(tmp_path):
    project, source, binary = project_and_source(tmp_path)
    receipt = lean_bridge.check_file(source, project, theorem='demo', toolchain_bin=binary,
                                     result_file=tmp_path/'r.json', timeout=180, deadline=time.monotonic()-1)
    assert receipt['status'] == 'error' and 'timed out' in receipt['error']
    assert receipt['timings']['interrupted_stage']['stage'] == 'project_resolution'


def certificate(module, command, context, request, payload, status='verified'):
    env=lean_bridge.lean_environment
    key=lean_bridge._probe_key(context,request)
    content=env.fingerprint(payload)
    group={'group_id':env.group_identity(key,content,[]),'request_key':key,'request':request,
           'imports':[imp['module'] for imp in request['header']['imports']],'inventory_id':content,
           'owned_loaded':[],'probe_method':'lean_process'}
    entry={**module,'command':command,'environment_key':env.fingerprint(context),
           'external_group':group['group_id'],'own_inputs':request['owned'],'returncode':0,
           'binding_status':'complete','binding_version':5,'resolution_guard':lean_bridge.lean_evidence.RESOLUTION_GUARD}
    entry['input_fingerprint']=env.module_binding(entry['source_sha256'],group['group_id'],request['owned'],
                                                 entry['environment_key'],request['options'])
    return {'status':status,'probe_context':context,'owned_build':{'schema_version':2,'modules':[entry],
            'external_inputs':[group],'inventories':{content:payload}}},entry,group


def header(*names):
    return {'isModule':False,'imports':[{'module':n,'isMeta':False,'isExported':True,'importAll':False} for n in names]}


def test_build_locator_checks_original_and_exact_artifact_set(tmp_path):
    directory=tmp_path/'receipts'
    directory.mkdir()
    old=directory/'original.json'
    artifact=tmp_path/'Owned.olean'
    artifact.write_bytes(b'original')
    inventory=lean_bridge.lean_evidence.CheckFiles(lambda:None)
    module={'module':'Owned','source':str(tmp_path/'Owned.lean'),'source_sha256':'sha','artifact':str(artifact),
            'artifacts':[inventory.stamp(artifact)]}
    command=['lean','-o',str(artifact),module['source']]
    ctx={'protocol':5,'resolution_guard':lean_bridge.lean_evidence.RESOLUTION_GUARD,'tools':[{'path':'lib.dll','sha256':'runtime-A'}]}
    request={'header':header('Init'),'options':[],'owned':[]}
    original,entry,group=certificate(module,command,ctx,request,{'modules':[],'files':[]},status='error')
    original['result']=str(old)
    fp=entry['input_fingerprint']
    def write():
        old.write_text(json.dumps(original),encoding='utf-8')
    def history():
        start=time.monotonic()
        return lean_bridge._BuildHistory(directory/'target.json',[],lean_bridge._Timeline(start,start+5))
    write()
    assert history().find(module,fp,command,group,inventory)
    h=history()
    assert h.timeline.history_reads==0 and h.find(module,fp,command,group,inventory)
    assert h.timeline.history_reads==1
    # A later global failure may retain only a module that independently reached its binding check.
    entry.pop('binding_status')
    write()
    assert not history().find(module,fp,command,group,inventory)
    entry['binding_status']='complete'
    entry['binding_version']=4
    write()
    assert not history().find(module,fp,command,group,inventory)
    entry['binding_version']=5
    original.pop('status')
    write()
    assert not history().find(module,fp,command,group,inventory)
    original['status']='verified'
    write()
    assert not history().find(module,fp,command,group,inventory)  # An unwitnessed new success.
    original['status']='error'
    write()
    lean_bridge._write_locators(directory,{old.name:[['Owned','forged']]})
    assert not history().find(module,'forged',command,group,inventory)
    lean_bridge._locator_path(directory).write_text('invalid',encoding='utf-8')
    assert not history().find(module,fp,command,{'group_id':'other'},inventory)
    Path(str(artifact)+'.server').write_bytes(b'new part')
    assert not history().find(module,fp,command,group,inventory)


def test_read_only_history_does_not_rebuild_shared_cache_or_artifact(tmp_path, monkeypatch):
    research = tmp_path / 'formal' / 'receipts'
    research.mkdir(parents=True)
    cache = research / '.pharos-owned' / 'locators.json'
    cache.parent.mkdir()
    cache.write_text('stale test index', encoding='utf-8')
    artifact = tmp_path / 'Owned.olean'
    artifact.write_bytes(b'original')
    original = research / 'original.json'
    ctx = {'protocol': 5, 'resolution_guard': lean_bridge.lean_evidence.RESOLUTION_GUARD,
           'tools': [{'path': 'lib.dll', 'sha256': 'runtime-A'}]}
    files = lean_bridge.lean_evidence.CheckFiles(lambda: None)
    module = {'module': 'Owned', 'source': str(tmp_path / 'Owned.lean'), 'source_sha256': 'sha',
              'artifact': str(artifact), 'artifacts': [files.stamp(artifact)]}
    command = ['lean', '-o', str(artifact), module['source']]
    request = {'header': header('Init'), 'options': [], 'owned': []}
    receipt, entry, group = certificate(module, command, ctx, request, {'modules': [], 'files': []}, status='error')
    receipt['result'] = str(original)
    original.write_text(json.dumps(receipt), encoding='utf-8')
    before = {p: lean_bridge.lean_evidence.digest(p) for p in (cache, original, artifact)}
    def forbid_index(*args, **kwargs):
        pytest.fail('A read-only check tried to write a shared cache')
    monkeypatch.setattr(lean_bridge, '_index_observed', forbid_index)
    monkeypatch.setattr(lean_bridge, '_write_locators', forbid_index)
    start = time.monotonic()
    history = lean_bridge._BuildHistory(tmp_path / 'formal' / 'paper-receipts' / 'check.json', [],
                                      lean_bridge._Timeline(start, start + 5), read_only=True)
    assert history.find(module, entry['input_fingerprint'], command, group, files)
    assert {p: lean_bridge.lean_evidence.digest(p) for p in before} == before


@pytest.mark.parametrize('change',['valid','forged_digest','other_group','other_mode','same_time',
                                   'shadow','new_ir','vanished','source','order','dll','isModule','importAll','isExported'])
def test_cross_check_probe_pointer_requires_original_and_current_content(tmp_path,change,monkeypatch):
    directory=tmp_path/'receipts'
    directory.mkdir()
    root=tmp_path/'lib/.lake/build/lib/lean'
    first=tmp_path/'first'
    root.mkdir(parents=True)
    first.mkdir()
    paths=[str(first),str(root)]
    bin_dir=tmp_path/'bin'
    initial=lean_bridge.lean_evidence.CheckFiles(lambda:None)
    files,entries=[],[]
    for name in ('Init','Pkg'):
        artifact=root/(name+'.olean')
        artifact.write_bytes(b'data')
        files.append(initial.stamp(artifact))
        src=root.parents[3]/(name+'.lean')
        src.write_text('def x := 1',encoding='utf-8')
        entries.append({'module':name,'path':str(artifact),'available':[str(artifact)],'source':initial.stamp(src),
                        'has_data':True,'import_all':True,'module_is_module':False})
    req={'header':header('Init','Pkg'),'options':[],'owned':[]}
    ctx={'protocol':5,'resolution_guard':lean_bridge.lean_evidence.RESOLUTION_GUARD,'tools':[{'path':'lib.dll','sha256':'aaa'}]}
    module={'module':'Owned','source':'source','source_sha256':'source-sha','artifact':'artifact','artifacts':[files[0]]}
    old,entry,group=certificate(module,['lean'],ctx,req,{'modules':entries,'files':files},status='error')
    path=directory/'real.json'
    old['result']=str(path)
    path.write_text(json.dumps(old),encoding='utf-8')
    request=json.loads(json.dumps(req))
    context=json.loads(json.dumps(ctx))
    if change=='other_group': request['header']['imports'].pop()
    if change=='other_mode': request['header']['imports'][0]['isMeta']=True
    if change in ('importAll','isExported'):
        flag=request['header']['imports'][0]
        flag[change]=not flag[change]
    if change=='order': request['header']['imports'].reverse()
    if change=='isModule': request['header']['isModule']=True
    if change=='dll': context['tools'][0]['sha256']='bbb'
    key=lean_bridge._probe_key(context,request)
    pointer=lean_bridge._cache_file(directory,'loads',key+'.json')
    pointer.parent.mkdir(parents=True)
    pointer.write_text(json.dumps({'version':2,'receipt':path.name,'bindings_sha256':
        '0'*64 if change=='forged_digest' else lean_bridge._probe_body(old)}),encoding='utf-8')
    if change=='same_time':
        original=artifact.stat()
        artifact.write_bytes(b'edit')
        os.utime(artifact,ns=(original.st_atime_ns,original.st_mtime_ns))
    elif change=='shadow': (first/'Pkg.olean').write_bytes(b'data')
    elif change=='new_ir':
        artifact.with_suffix('.ir.sig').write_bytes(b'sig')
        artifact.with_suffix('.ir').write_bytes(b'ir')
    elif change=='vanished': artifact.unlink()
    elif change=='source': src.write_bytes(b'new')
    timeline=lean_bridge._Timeline(time.monotonic(),time.monotonic()+5)
    probe=lean_bridge._ProbeHistory(SimpleNamespace(directories=[directory],remember=lambda *a:None),timeline)
    hit=probe.get(request,context,lean_bridge.lean_evidence.CheckFiles(lambda:None),paths,bin_dir,[])
    if change=='valid':
        assert hit[0]['group_id']==group['group_id'] and hit[1]['files']==files
        second={'header':header('Pkg','Init'),'options':[],'owned':[]}
        receipt2,_,group2=certificate(module,['lean'],ctx,second,hit[1],status='error')
        path2=directory/'second.json'
        receipt2['result']=str(path2)
        pointer2=lean_bridge._cache_file(directory,'loads',group2['request_key']+'.json')
        def publish_second():
            path2.write_text(json.dumps(receipt2),encoding='utf-8')
            pointer2.write_text(json.dumps({'version':2,'receipt':path2.name,
                              'bindings_sha256':lean_bridge._probe_body(receipt2)}),encoding='utf-8')
        publish_second()
        calls=[]
        validate=lean_bridge.lean_evidence.check_group_inventory
        def inspect(*args):
            calls.append(args[0])
            return validate(*args)
        monkeypatch.setattr(lean_bridge.lean_evidence,'check_group_inventory',inspect)
        inventory=lean_bridge.lean_evidence.CheckFiles(lambda:None)
        inventory.guard=lean_bridge.lean_evidence.ResolutionChanges([first,root],paths,[],lambda:None)
        try:
            assert probe.get(request,context,inventory,paths,bin_dir,[])
            assert probe.get(second,context,inventory,paths,bin_dir,[])[0]['group_id']!=group['group_id']
            assert len(calls)==1
            with inventory.guard.writing([first/'Expected.olean']):
                (first/'Expected.olean').write_bytes(b'controlled')
            assert probe.get(second,context,inventory,paths,bin_dir,[]) and len(calls)==2
            # A second original must authenticate its own payload even in the same epoch.
            receipt2['owned_build']['inventories'][group2['inventory_id']]={'files':[],'modules':[]}
            publish_second()
            fresh=lean_bridge._ProbeHistory(probe.history,timeline)
            assert fresh.get(request,context,inventory,paths,bin_dir,[])
            assert fresh.get(second,context,inventory,paths,bin_dir,[]) is None
        finally:
            inventory.close()
    else:
        assert hit is None
        if change in ('other_group','order','dll','other_mode','isModule','importAll','isExported'):
            _,new_entry,new_group=certificate(module,['lean'],context,request,{'modules':entries,'files':files})
            assert new_group['group_id']!=group['group_id']
            assert new_entry['input_fingerprint']!=entry['input_fingerprint']


def test_slow_commit_is_timed_and_never_replaces_an_original(tmp_path,monkeypatch):
    project,source,binary=project_and_source(tmp_path)
    dest=tmp_path/'published.json'
    patch_process(monkeypatch,"'demo' does not depend on any axioms")
    link=os.link
    attempted=False
    def late(candidate,target):
        nonlocal attempted
        link(candidate,target)
        if Path(target)==dest and not attempted:
            attempted=True
            if os.name=='nt':
                with pytest.raises(PermissionError): dest.read_bytes()
            time.sleep(.20)
    monkeypatch.setattr(os,'link',late)
    timing={}
    result=lean_bridge.check_file(source,project,theorem='demo',toolchain_bin=binary,result_file=dest,
                                  timeout=.14,publication=timing)
    assert result['status']=='error' and result['error_detail']['stage']=='receipt_publication'
    assert timing['return_seconds']>=.20 and json.loads(dest.read_bytes())==result
    original=dest.read_bytes()
    collision=lean_bridge.check_file(source,project,theorem='demo',toolchain_bin=binary,result_file=dest)
    assert collision['status']=='error' and collision['result'] is None and dest.read_bytes()==original


@pytest.mark.parametrize('modern',[False,True])
@pytest.mark.parametrize('moment',['serialized','committing'])
def test_actual_external_input_across_final_publication(tmp_path,monkeypatch,modern,moment):
    project,source,binary=project_and_source(tmp_path)
    artifact=project/'.lake/build/lib/lean/Pkg.olean'
    artifact.write_bytes(b'first')
    imported={'module':'Pkg','path':str(artifact),'has_data':True,'import_all':True,'module_is_module':False}
    root={'name':'demo','statement':'True','has_proof':True}
    exported={'schema_version':3 if modern else 2,'root':'demo','nodes':[root],'edges':[],
              'complete':True,'imports':[imported]}
    if modern:
        monkeypatch.setattr(__import__(__name__,fromlist=['VERSION']),'VERSION','Lean (version 4.35.0, Release)')
        (project/'lean-toolchain').write_text('leanprover/lean4:v4.35.0\n',encoding='utf-8')
        exported.update(loaded_artifacts=[str(artifact)],scope='owned_source_closure_with_external_boundary')
    capture=lean_bridge.lean_evidence.capture
    patch_process(monkeypatch,'PHAROS_DEPENDENCIES_V1:'+json.dumps(exported)+"\n'demo' does not depend on any axioms")
    monkeypatch.setattr(lean_bridge.lean_evidence,'capture',capture)
    path=tmp_path/'result.json'
    changed=[]
    dumps=json.dumps
    link=os.link
    def write_during_serialization(value,*args,**kwargs):
        if moment=='serialized' and value=='verified' and not changed:
            artifact.write_bytes(b'other')
            changed.append(True)
        return dumps(value,*args,**kwargs)
    def change_during_publication(candidate,dest):
        if moment=='committing' and dest==path:
            with pytest.raises(PermissionError):
                artifact.write_bytes(b'other')
            changed.append(False)
        return link(candidate,dest)
    monkeypatch.setattr(json,'dumps',write_during_serialization)
    monkeypatch.setattr(os,'link',change_during_publication)
    result=lean_bridge.check_file(source,project,theorem='demo',runner='cached',result_file=path,toolchain_bin=binary)
    assert json.loads(path.read_bytes())==result
    if moment=='serialized':
        assert changed==[True] and result['status']=='error'
        assert result['error_detail']['stage']=='final_content_recheck'
    else:
        assert changed==[False] and result['status']=='verified'
        assert result['dependency_manifest']['schema_version']==(2 if modern else 1)


@pytest.mark.parametrize('mutation',['parts','source','runtime','mathlib_manifest'])
@pytest.mark.parametrize('phase',['link','unlock'])
def test_input_names_and_nested_configuration_until_receipt_is_readable(tmp_path,monkeypatch,mutation,phase):
    project,source,binary=project_and_source(tmp_path)
    (project/'lean-toolchain').write_text('leanprover/lean4:v4.35.0\n')
    monkeypatch.setattr(__import__(__name__,fromlist=['VERSION']),'VERSION','Lean (version 4.35.0, Release)')
    package=project/'mathlib'
    package.mkdir()
    nested=package/'lake-manifest.json'
    nested.write_text('{"packages":[]}')
    (project/'lake-manifest.json').write_text(json.dumps({'packages':[
        {'type':'path','name':'mathlib','dir':'mathlib'}]}))
    artifact=project/'.lake/build/lib/lean/Dep.olean'
    artifact.write_bytes(b'original')
    exported={'schema_version':3,'root':'demo','nodes':[{'name':'demo','statement':'True','has_proof':True}],
        'edges':[],'complete':True,'imports':[{'module':'Dep','path':str(artifact),'has_data':True,
        'import_all':True,'module_is_module':False}], 'loaded_artifacts':[str(artifact)],
        'scope':'owned_source_closure_with_external_boundary'}
    capture=lean_bridge.lean_evidence.capture
    patch_process(monkeypatch,'PHAROS_DEPENDENCIES_V1:'+json.dumps(exported)+"\n'demo' does not depend on any axioms")
    monkeypatch.setattr(lean_bridge.lean_evidence,'capture',capture)
    dest=tmp_path/'out.json'
    attempts=[]
    def change():
        attempts.append(True)
        if mutation=='parts':
            artifact.with_suffix('.ir.sig').write_bytes(b'sig')
            artifact.with_suffix('.ir').write_bytes(b'ir')
        elif mutation=='source':
            (project/'Dep.lean').write_bytes(b'new source')
        elif mutation=='runtime':
            (binary/'new.dll').write_bytes(b'new')
        else:
            with pytest.raises(PermissionError):
                nested.write_text('{"packages":[1]}')
    if phase=='link':
        original=os.link
        def link(candidate,path):
            if path==dest and not attempts:
                change()
            return original(candidate,path)
        monkeypatch.setattr(os,'link',link)
    else:
        original=lean_bridge.lean_evidence.private_publication
        @contextmanager
        def before_unlock(path):
            with original(path):
                yield
                change()
        monkeypatch.setattr(lean_bridge.lean_evidence,'private_publication',before_unlock)
    result=lean_bridge.check_file(source,project,theorem='demo',capture_dependencies=True,runner='cached',
                                  toolchain_bin=binary,result_file=dest)
    assert attempts==[True] and json.loads(dest.read_bytes())==result
    if mutation=='mathlib_manifest':
        assert result['status']=='verified'
        lean_bridge.lean_evidence.validate(result)
        if phase=='unlock':
            archive=tmp_path/'archive'
            archive.mkdir()
            sha=lean_bridge.lean_evidence.digest(dest)
            marker=lean_bridge.lean_evidence.publication_witness_path(dest,result['publication_protocol'])
            relocated=dest.rename(archive/dest.name)
            marker.rename(archive/marker.name)
            lean_bridge.lean_evidence.validate(result,receipt_path=relocated,receipt_sha256=sha)
            with pytest.raises(ValueError,match='witness'):
                lean_bridge.lean_evidence.validate(result)
    else:
        assert result['status']=='error' and not list(tmp_path.glob('*.commit'))


@pytest.mark.parametrize('delay_before_close',[True,False])
def test_independent_reader_distinguishes_delayed_unlock_from_late_return(tmp_path,monkeypatch,delay_before_close):
    project,source,binary=project_and_source(tmp_path)
    patch_process(monkeypatch,"'demo' does not depend on any axioms")
    dest=tmp_path/'out.json'
    original=lean_bridge.lean_evidence.private_publication
    @contextmanager
    def delayed(path):
        with original(path):
            yield
            if delay_before_close:
                with pytest.raises(PermissionError):
                    dest.read_bytes()
                time.sleep(.24)
        if not delay_before_close:
            time.sleep(.24)
    monkeypatch.setattr(lean_bridge.lean_evidence,'private_publication',delayed)
    timing={}
    result=lean_bridge.check_file(source,project,theorem='demo',toolchain_bin=binary,result_file=dest,
                                  timeout=.15,publication=timing)
    raw=json.loads(dest.read_bytes())
    assert timing['return_seconds']>.20 and result['status']=='error'
    if delay_before_close:
        assert raw['status']=='error' and result['error_detail']['stage']=='receipt_publication'
        assert 'usable_after_seconds' not in timing and not list(tmp_path.glob('*.commit'))
    else:
        assert raw['status']=='verified' and result['error_detail']['stage']=='release_after_commit'
        assert timing['visible_after_seconds'] <= timing['usable_after_seconds'] < .15
        lean_bridge.lean_evidence.require_publication(raw,dest)
        marker=lean_bridge.lean_evidence.publication_witness_path(dest,raw['publication_protocol'])
        marker.rename(tmp_path/'withheld')
        with pytest.raises(ValueError,match='witness'):
            lean_bridge.lean_evidence.require_publication(raw,dest)


def test_overdue_initial_witness_cannot_authorize_late_usable_receipt(tmp_path,monkeypatch):
    project,source,binary=project_and_source(tmp_path)
    patch_process(monkeypatch,"'demo' does not depend on any axioms")
    dest=tmp_path/'out.json'
    original=Path.open
    late_reads=[]
    @contextmanager
    def pause_before_close(path,*args,**kwargs):
        with original(path,*args,**kwargs) as stream:
            yield stream
        # The in-window record genuinely became readable, but the worker has not
        # observed both files. After the deadline it must be unusable without a final line.
        time.sleep(.24)
        raw=json.loads(dest.read_bytes())
        with pytest.raises(ValueError,match='witness'):
            lean_bridge.lean_evidence.require_publication(raw,dest)
        late_reads.append(True)
    def open_path(path,*args,**kwargs):
        if path.suffix=='.commit' and args and args[0]=='a':
            return pause_before_close(path,*args,**kwargs)
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'open',open_path)
    result=lean_bridge.check_file(source,project,theorem='demo',toolchain_bin=binary,result_file=dest,timeout=.15)
    assert late_reads==[True] and result['error_detail']['stage']=='receipt_publication'
    assert json.loads(dest.read_bytes())['status']=='error' and not list(tmp_path.glob('*.commit'))


@pytest.mark.parametrize('pause_at',[1,2,3,4])
def test_public_reader_only_accepts_irrevocable_confirmation(tmp_path,monkeypatch,pause_at):
    project,source,binary=project_and_source(tmp_path)
    patch_process(monkeypatch,"'demo' does not depend on any axioms")
    dest=tmp_path/'result.json'
    original=Path.open
    observed=[]
    @contextmanager
    def inject(path,*args,**kwargs):
        with original(path,*args,**kwargs) as out:
            yield out
        count=len(path.read_bytes().splitlines())
        if count==(pause_at if pause_at<3 else 4):
            raw=json.loads(dest.read_bytes())
            if count<3:
                with pytest.raises(ValueError,match='witness'):
                    lean_bridge.lean_evidence.require_publication(raw,dest)
                observed.append('rejected while still in budget')
                time.sleep(.30)
            else:
                lean_bridge.lean_evidence.require_publication(raw,dest)
                observed.append(dest.read_bytes())
                if pause_at==3:
                    raise OSError('Injected failure after permanent confirmation was already readable')
                time.sleep(.30)
    def open_path(path,*args,**kwargs):
        if path.suffix=='.commit' and args and args[0]=='a':
            return inject(path,*args,**kwargs)
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'open',open_path)
    result=lean_bridge.check_file(source,project,theorem='demo',toolchain_bin=binary,result_file=dest,timeout=.24)
    assert result['status']==('verified' if pause_at==3 else 'error')
    if pause_at<3:
        assert observed==['rejected while still in budget']
        assert json.loads(dest.read_bytes())['status']=='error' and not list(tmp_path.glob('*.commit'))
    else:
        assert observed==[dest.read_bytes()]
        lean_bridge.lean_evidence.require_publication(json.loads(dest.read_bytes()),dest)


@pytest.mark.parametrize('switch',['selector','intermediate'])
def test_external_package_junction_chain_pinned_through_actual_unlock(tmp_path,monkeypatch,switch):
    import _winapi
    caller=tmp_path/'caller'
    caller.mkdir()
    project,source,binary=project_and_source(caller)
    alpha,beta=tmp_path/'physical/Alpha',tmp_path/'physical/Beta'
    for target in (alpha,beta):
        (target/'.lake/build/lib/lean').mkdir(parents=True)
        (target/'lake-manifest.json').write_text(json.dumps({'name':target.name,'packages':[]}))
    intermediate=tmp_path/'external-routing/slot'
    selector=tmp_path/'outside-the-project/selector'
    for link,target in ((intermediate,alpha),(selector,intermediate)):
        link.parent.mkdir()
        _winapi.CreateJunction(str(target),str(link))
    (project/'lake-manifest.json').write_text(json.dumps({'packages':[{'type':'path','name':'example',
        'dir':str(selector),'manifestFile':'lake-manifest.json'}]}))
    layout=lean_bridge.lean_environment.package_resolution(project)
    assert {str(selector),str(intermediate)}.issubset({link['path'] for link in layout['links']})
    artifact=project/'.lake/build/lib/lean/Dep.olean'
    artifact.write_bytes(b'initial')
    exported={'schema_version':2,'root':'demo','nodes':[{'name':'demo','statement':'True','has_proof':True}],
              'edges':[],'complete':True,'imports':[{'module':'Dep','path':str(artifact)}]}
    capture=lean_bridge.lean_evidence.capture
    patch_process(monkeypatch,'PHAROS_DEPENDENCIES_V1:'+json.dumps(exported)+"\n'demo' does not depend on any axioms")
    monkeypatch.setattr(lean_bridge.lean_evidence,'capture',capture)
    original=lean_bridge.lean_evidence.private_publication
    chosen=selector if switch=='selector' else intermediate
    prior=chosen.with_name('prior')
    denied=[]
    @contextmanager
    def try_retarget(path):
        with original(path):
            yield
            with pytest.raises(PermissionError):
                chosen.rename(prior)
            denied.append(True)
    monkeypatch.setattr(lean_bridge.lean_evidence,'private_publication',try_retarget)
    dest=caller/'result.json'
    result=lean_bridge.check_file(source,project,theorem='demo',toolchain_bin=binary,result_file=dest,runner='cached')
    assert denied==[True] and result['status']=='verified'
    lean_bridge.lean_evidence.validate(result)
    chosen.rename(prior)
    _winapi.CreateJunction(str(beta),str(chosen))
    with pytest.raises(ValueError,match='package configuration|package or search path|import search'):
        lean_bridge.lean_evidence.validate(result)


@pytest.mark.parametrize('when',['before','after'])
def test_actual_third_write_straddles_deadline_without_creating_late_history(tmp_path,monkeypatch,when):
    project,source,binary=project_and_source(tmp_path)
    patch_process(monkeypatch,"'demo' does not depend on any axioms")
    dest=tmp_path/'result.json'
    original=Path.open
    observations=[]
    def test_gate(expected):
        raw=json.loads(dest.read_bytes())
        try:
            lean_bridge.lean_evidence.require_publication(raw,dest)
            accepted=True
        except ValueError:
            accepted=False
        observations.append(accepted)
        assert accepted is expected
    @contextmanager
    def delay(path,*args,**kwargs):
        third=len(path.read_bytes().splitlines())==2
        if third and when=='before':
            time.sleep(.65)
            test_gate(False)
        with original(path,*args,**kwargs) as stream:
            yield stream
        if third and when=='before':
            test_gate(False)
        if third and when=='after':
            time.sleep(.08)
            test_gate(False)
            time.sleep(.57)
            test_gate(False)
    def open_path(path,*args,**kwargs):
        if path.suffix=='.commit' and args and args[0]=='a':
            return delay(path,*args,**kwargs)
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'open',open_path)
    timing={}
    result=lean_bridge.check_file(source,project,theorem='demo',result_file=dest,toolchain_bin=binary,
                                  timeout=.4,publication=timing)
    assert result['status']=='error' and timing['return_seconds']>.65
    raw=json.loads(dest.read_bytes())
    if when=='before':
        assert observations==[False,False] and raw['status']=='error' and not list(tmp_path.glob('*.commit'))
    else:
        assert observations==[False,False] and result['error_detail']['stage']=='late_durable_publication'
        assert timing['candidate_observed_seconds']<.4 and timing['usable_after_seconds']>.65
        lean_bridge.lean_evidence.require_publication(raw,dest)


@pytest.mark.parametrize('fault',['before_once','before_always','partial_once','partial_always','after_complete'])
def test_archive_failure_never_retracts_a_public_mathematical_original(tmp_path,monkeypatch,fault):
    project,source,binary=project_and_source(tmp_path)
    patch_process(monkeypatch,"'demo' does not depend on any axioms")
    dest=tmp_path/'result.json'
    original=Path.open
    attempts=[]
    accepted=[]
    def gate():
        raw=json.loads(dest.read_bytes())
        try:
            lean_bridge.lean_evidence.require_publication(raw,dest)
            return True
        except ValueError:
            return False
    @contextmanager
    def inject(path,*args,**kwargs):
        if len(path.read_bytes().splitlines())<3:
            with original(path,*args,**kwargs) as out:
                yield out
            return
        accepted.append(gate())
        attempts.append(True)
        if fault.startswith('before') and (len(attempts)==1 or fault.endswith('always')):
            raise OSError('Injected archive write/open failure before any byte')
        if fault.startswith('partial') and (len(attempts)==1 or fault.endswith('always')):
            with original(path,*args,**kwargs) as out:
                class Prefix:
                    def write(self,data):
                        out.write(data[:7])
                        raise OSError('Injected partial archive write')
                yield Prefix()
            return
        with original(path,*args,**kwargs) as out:
            yield out
        accepted.append(gate())
        if fault=='after_complete':
            raise OSError('Injected close failure following a fully readable archive')
    def open_path(path,*args,**kwargs):
        if path.suffix=='.commit' and args and args[0] in ('a','ab'):
            return inject(path,*args,**kwargs)
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'open',open_path)
    result=lean_bridge.check_file(source,project,theorem='demo',toolchain_bin=binary,result_file=dest,timeout=2)
    if fault.endswith('always'):
        assert accepted==[False,False] and not gate()
        assert result['status']=='error' and result['retained_candidate']==str(dest)
    else:
        assert accepted[0] is False and accepted[-1] is True and gate() and result['status']=='verified'
        assert len(attempts)==(1 if fault=='after_complete' else 2)

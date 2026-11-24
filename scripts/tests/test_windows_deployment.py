"""Temporary-directory and mocked-process tests; never install into MathTools."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from zipfile import ZipFile

import pytest


SCRIPTS = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")


def load_script(name):
    spec = importlib.util.spec_from_file_location("test_" + name.replace("-", "_"), SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def paths(tmp_path):
    return {key: tmp_path / name for key, name in {
        "data_root": "research", "output_root": "output", "runtime_root": "state",
        "lean_project": "lean project", "lean_bin": "lean toolchain bin",
    }.items()}


def write(path, text="fixture"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_configuration_is_portable_and_does_not_copy_credentials_or_operator(tmp_path, monkeypatch):
    root = tmp_path / "program"
    write(root / "OPERATOR.md", "Custom operator preferences")
    write(root / "runtime" / "codex-home" / "auth.json", "DO-NOT-COPY-CREDENTIAL")
    monkeypatch.setenv("OPENAI_API_KEY", "DO-NOT-COPY-CREDENTIAL")
    result = load_script("configure-windows").configure(root, **paths(tmp_path))
    config = json.loads((root / "config" / "pharos.json").read_text(encoding="utf-8"))
    assert config["default_executor"] == config["review_executor"] == "host_agent"
    assert config["model_api"]["model"] is None
    assert config["model_api"]["api_key_env"] == "OPENAI_API_KEY"
    assert config["lean_environment"]["PHAROS_LEAN_RUNNER"] == "cached"
    assert config["lean_environment"]["PHAROS_LEAN_MAX_TIMEOUT"] == 180
    assert (root / "OPERATOR.md").read_text() == "Custom operator preferences"
    assert "DO-NOT-COPY" not in json.dumps(config) + json.dumps(result)
    example = json.loads((root / "config" / "mcp.json.example").read_text(encoding="utf-8"))
    mcp = example["mcpServers"]["pharos"]
    assert mcp["args"] == ["-m", "pharos.gateway"]
    assert mcp["env"] == {"PHAROS_API_URL": "http://127.0.0.1:8765", "PHAROS_ROLE": "researcher"}
    assert not paths(tmp_path)["data_root"].exists()


def test_configuration_preserves_explicit_api_configuration(tmp_path):
    root = tmp_path / "program"
    existing = {"default_executor": "model_api", "review_executor": "host_agent", "model_api": {
        "protocol": "openai_chat", "base_url": "https://configured.example/v1", "model": "chosen-model", "api_key_env": "MY_KEY",
    }, "projects_root": str(tmp_path / "old-root"),
       "lean_environment": {"PHAROS_LEAN_TOOLCHAIN_BIN": "old-fixed-compiler"}}
    write(root / "config" / "pharos.json", json.dumps(existing))
    selected = paths(tmp_path)
    selected.pop("lean_bin")
    load_script("configure-windows").configure(root, **selected)
    configured = json.loads((root / "config" / "pharos.json").read_text(encoding="utf-8"))
    assert configured["model_api"] == existing["model_api"]
    assert configured["default_executor"] == "model_api"
    assert "projects_root" not in configured
    assert configured["data_root"] == str(selected["data_root"].resolve())
    assert configured["lean_environment"]["PHAROS_LEAN_TOOLCHAIN_BIN"] == ""


def program_fixture(tmp_path):
    source, target = tmp_path / "source", tmp_path / "installed"
    for tree in ("pharos", "scripts", "docs", ".agents", "agents"):
        write(source / tree / "new.txt", "new " + tree)
        write(target / tree / "retired.txt", "old " + tree)
    shutil.copy2(SCRIPTS / "configure-windows.py", source / "scripts" / "configure-windows.py")
    for name in ("start-service.ps1", "stop-service.ps1"):
        shutil.copy2(SCRIPTS / name, source / "scripts" / name)
    write(source / "pharos" / "api.py", "# tested source fixture")
    write(source / "skill.md", "canonical use guide")
    write(source / "modify.md", "canonical modification guide")
    write(source / "OPERATOR.md", "New current API instructions")
    write(target / "OPERATOR.md", "Old CLI instructions")
    write(source / "pyproject.toml", '[project.scripts]\npharos-serve = "pharos.api:main"\n')
    write(source / "requirements-windows.lock", "offline fixture")
    write(target / "config" / "pharos.env", 'PHAROS_AGENTS_ROOT="' + str(tmp_path / "research") + '"\n')
    write(target / "runtime" / "venv" / "Scripts" / "python.exe", "existing interpreter fixture")
    write(target / "runtime" / "venv" / "Scripts" / "codex.exe", "retired entry")
    write(target / "runtime" / "venv" / "Scripts" / "pharos.exe", "retired entry")
    write(target / "runtime" / "sessions" / "evidence.txt", "Do not modify runtime evidence")
    write(tmp_path / "research" / "proof.md", "Do not modify mathematics")
    return source, target


def test_upgrade_backs_up_program_and_replaces_retired_code_only(tmp_path, monkeypatch):
    installer = load_script("install-windows")
    source, target = program_fixture(tmp_path)
    backup = tmp_path / "backup.zip"
    commands = []

    def no_install(command, root, *, probe=False):
        commands.append([str(item) for item in command])
        if "-e" in commands[-1]:
            write(target / "runtime" / "venv" / "Scripts" / "pharos-serve.exe", "new entry fixture")

    monkeypatch.setattr(installer, "_run", no_install)
    result = installer.install(source, target, upgrade=True, backup_zip=backup, **paths(tmp_path))
    with ZipFile(backup) as archive:
        assert archive.read("pharos/retired.txt") == b"old pharos"
        assert archive.read("OPERATOR.md") == b"Old CLI instructions"
        assert archive.read("config/pharos.env")
        assert not any(name.startswith("runtime/") for name in archive.namelist())
    assert not (target / "pharos" / "retired.txt").exists()
    assert not (target / "agents" / "retired.txt").exists()
    assert (target / "agents" / "new.txt").exists()
    assert (target / "skill.md").read_bytes() == (source / "skill.md").read_bytes()
    assert (target / "modify.md").read_bytes() == (source / "modify.md").read_bytes()
    assert (target / "OPERATOR.md").read_text() == "New current API instructions"
    assert (target / "runtime" / "sessions" / "evidence.txt").read_text() == "Do not modify runtime evidence"
    assert (tmp_path / "research" / "proof.md").read_text() == "Do not modify mathematics"
    assert not (target / "runtime" / "venv" / "Scripts" / "codex.exe").exists()
    assert not (target / "runtime" / "venv" / "Scripts" / "pharos.exe").exists()
    editable = next(command for command in commands if "-e" in command)
    assert "--no-index" in editable and "--no-deps" in editable and "--no-build-isolation" in editable
    assert result["models_started"] is False


def test_upgrade_rejects_data_inside_managed_program_tree_before_backup(tmp_path):
    installer = load_script("install-windows")
    source, target = program_fixture(tmp_path)
    settings = paths(tmp_path)
    settings["data_root"] = target / "agents"
    backup = tmp_path / "backup.zip"
    with pytest.raises(ValueError, match="overlap"):
        installer.install(source, target, upgrade=True, backup_zip=backup, **settings)
    assert not backup.exists() and (target / "pharos" / "retired.txt").exists()


def test_broken_venv_fails_before_deployment_and_never_copies_credentials(tmp_path, monkeypatch):
    installer = load_script("install-windows")
    source, target = program_fixture(tmp_path)

    def broken(*args, **kwargs):
        raise RuntimeError("The venv base Python moved; rebuild the venv")

    monkeypatch.setattr(installer, "_run", broken)
    with pytest.raises(RuntimeError, match="rebuild"):
        installer.install(source, target, upgrade=True, backup_zip=tmp_path / "backup.zip", **paths(tmp_path))
    assert (target / "pharos" / "retired.txt").exists()
    assert not (tmp_path / "backup.zip").exists()


def test_old_configuration_research_path_is_protected_during_migration(tmp_path):
    installer = load_script("install-windows")
    source, target = program_fixture(tmp_path)
    write(target / "config" / "pharos.env", 'PHAROS_AGENTS_ROOT="' + str(target / "agents") + '"\n')
    with pytest.raises(ValueError, match="overlap"):
        installer.install(source, target, upgrade=True, backup_zip=tmp_path / "backup.zip", **paths(tmp_path))
    assert (target / "agents" / "retired.txt").exists()


def test_upgrade_refuses_recorded_running_service_before_any_mutation(tmp_path):
    installer = load_script("install-windows")
    source, target = program_fixture(tmp_path)
    write(paths(tmp_path)["runtime_root"] / "api" / "service.json", '{"pid":1234}')
    with pytest.raises(ValueError, match="Stop the recorded"):
        installer.install(source, target, upgrade=True, backup_zip=tmp_path / "backup.zip", **paths(tmp_path))
    assert not (tmp_path / "backup.zip").exists()
    assert (target / "pharos" / "retired.txt").exists()


def test_upgrade_does_not_overwrite_existing_backup(tmp_path):
    installer = load_script("install-windows")
    source, target = program_fixture(tmp_path)
    backup = tmp_path / "backup.zip"
    write(backup, "Existing backup must survive")
    with pytest.raises(ValueError, match="new .zip"):
        installer.install(source, target, upgrade=True, backup_zip=backup, **paths(tmp_path))
    assert backup.read_text(encoding="utf-8") == "Existing backup must survive"
    assert (target / "pharos" / "retired.txt").exists()


def test_new_install_without_offline_wheels_refuses_downloads(tmp_path):
    installer = load_script("install-windows")
    source = tmp_path / "source"
    source.mkdir()
    target = tmp_path / "installed"
    with pytest.raises(ValueError, match="downloads are disabled"):
        installer.install(source, target, **paths(tmp_path))
    assert not target.exists()


def quoted(value):
    return "'" + str(value).replace("'", "''") + "'"


def run_powershell(tmp_path, code):
    if not POWERSHELL or os.name != "nt":
        pytest.skip("Native Windows PowerShell is required")
    script = tmp_path / ("runner-" + str(time.monotonic_ns()) + ".ps1")
    script.write_text("$ErrorActionPreference='Stop'\n" + code, encoding="utf-8-sig")
    environment = os.environ.copy()
    environment["PHAROS_HTTP_TOKEN"] = "service-test-secret"
    return subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-File", str(script)],
                          capture_output=True, encoding="utf-8", errors="replace", timeout=20, env=environment)


@pytest.mark.parametrize("name", ["start-service.ps1", "stop-service.ps1"])
def test_service_scripts_parse_as_windows_powershell(tmp_path, name):
    code = "$tokens=$null; $issues=$null\n$null=[Management.Automation.Language.Parser]::ParseFile(" + quoted(SCRIPTS / name) + ", [ref]$tokens, [ref]$issues)\nif($issues.Count){ throw ($issues | Out-String) }\n"
    result = run_powershell(tmp_path, code)
    assert result.returncode == 0, result.stderr


def service_fixture(tmp_path):
    root = tmp_path / "service program"
    for name in ("start-service.ps1", "stop-service.ps1"):
        write(root / "scripts" / name, (SCRIPTS / name).read_text(encoding="utf-8"))
    settings = paths(tmp_path)
    load_script("configure-windows").configure(root, **settings)
    python = root / "runtime" / "venv" / "Scripts" / "python.exe"
    base = root / "base python" / "python.exe"
    write(python, "fake venv launcher; never executed")
    write(base, "fake base interpreter; never executed")
    write(root / "runtime" / "venv" / "pyvenv.cfg", "executable = " + str(base) + "\n")
    config = root / "config" / "pharos.json"
    command = '"' + str(python) + '" -m pharos.api --config "' + str(config) + '" --port 8765'
    record = {
        "schema_version": 1, "service": "pharos.api", "pid": 200, "launcher_pid": 100,
        "creation_time_utc": "2026-10-30T01:02:03.0000000Z", "executable_path": str(base),
        "command_line_sha256": hashlib.sha256(command.encode()).hexdigest(),
        "python_path": str(python), "config_path": str(config), "api_url": "http://127.0.0.1:8765",
    }
    return root, settings, record, command


def process_mocks(record, command, marker, *, deny=False, changed=False):
    created = "2026-10-31T01:02:03.0000000Z" if changed else record["creation_time_utc"]
    return "\n".join([
        "function Get-CimInstance { [CmdletBinding()]param($ClassName,$Filter)",
        "throw 'CIM permission denied'" if deny else (
            "if($Filter -like 'ParentProcessId*'){return @()}\n"
            "$n=[int]([regex]::Match($Filter,'[0-9]+').Value)\n"
            "[pscustomobject]@{ProcessId=$n;ParentProcessId=100;ExecutablePath=" + quoted(record["executable_path"]) + ";CommandLine=" + quoted(command) + ";CreationDate=[datetime]" + quoted(created) + "}"
        ),
        "}",
        "function Get-Process { [CmdletBinding()]param($Id) [pscustomobject]@{Id=$Id;Handle=123;Path=" + quoted(record["executable_path"]) + ";StartTime=([datetime]" + quoted(record["creation_time_utc"]) + ").AddTicks(7)} }",
        "function Stop-Process { [CmdletBinding()]param($InputObject,[switch]$Force) [IO.File]::WriteAllText(" + quoted(marker) + ",[string]$InputObject.Id) }",
        "function Wait-Process { [CmdletBinding()]param($InputObject,$Timeout) }",
    ])


@pytest.mark.parametrize("condition", ["matching", "changed", "denied"])
def test_stop_requires_recorded_process_identity_and_never_guesses(tmp_path, condition):
    root, settings, record, command = service_fixture(tmp_path)
    record_path = settings["runtime_root"] / "api" / "service.json"
    write(record_path, json.dumps(record))
    marker = tmp_path / "stopped.txt"
    code = process_mocks(record, command, marker, deny=condition == "denied", changed=condition == "changed")
    code += "\n& " + quoted(root / "scripts" / "stop-service.ps1")
    result = run_powershell(tmp_path, code)
    if condition == "matching":
        assert result.returncode == 0, result.stderr
        assert marker.read_text() == "200" and not record_path.exists()
    else:
        assert result.returncode != 0 and not marker.exists() and record_path.exists()
        assert "No process was stopped" in result.stderr or "no process was stopped" in result.stderr


@contextmanager
def deferred_health_server(marker, data_root, program_root):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Authorization") != "Bearer service-test-secret":
                self.send_error(401)
                return
            body = json.dumps({"ok": True, "result": {"status": "ok", "pid": 200, "api_version": "2", "data_root": str(data_root), "program_release":{"program_root":str(program_root)}}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler, bind_and_activate=False)
    server.server_bind()  # Reserve the port, but do not listen before Start-Process.
    stop = threading.Event()
    activated = threading.Event()

    def serve():
        while not marker.exists() and not stop.wait(0.01):
            pass
        if not stop.is_set():
            server.server_activate()
            activated.set()
            server.serve_forever(poll_interval=0.02)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        stop.set()
        if activated.is_set():
            server.shutdown()
        thread.join(timeout=3)
        server.server_close()


def test_start_uses_hidden_window_and_records_actual_health_pid(tmp_path):
    root, settings, record, command = service_fixture(tmp_path)
    marker = tmp_path / "launch.json"
    with deferred_health_server(marker, settings["data_root"], root) as port:
        command = command.rsplit(" ", 1)[0] + " " + str(port)
        code = process_mocks(record, command, tmp_path / "must-not-stop.txt")
        code += "\nfunction Start-Process { [CmdletBinding()]param($FilePath,$ArgumentList,$WorkingDirectory,$WindowStyle,$RedirectStandardOutput,$RedirectStandardError,[switch]$PassThru)\n"
        code += "[IO.File]::WriteAllText(" + quoted(marker) + ",(@{file=$FilePath;args=$ArgumentList;cwd=$WorkingDirectory;window=$WindowStyle}|ConvertTo-Json -Compress))\n[IO.File]::WriteAllText($RedirectStandardOutput,'100')\n$p=[pscustomobject]@{Id=99;HasExited=$true;ExitCode=0};$p|Add-Member ScriptMethod WaitForExit {param($ms) return $true};$p\n}\n"
        code += "& " + quoted(root / "scripts" / "start-service.ps1") + " -Port " + str(port) + " -StartupTimeoutSeconds 3\n"
        result = run_powershell(tmp_path, code)
    assert result.returncode == 0, result.stderr
    launched = json.loads(marker.read_text(encoding="utf-8"))
    assert launched["window"] == "Hidden" and launched["cwd"] == str(root)
    assert launched["args"][0:2] == ["-B", "-c"]
    assert "'pharos.api'" in launched["args"][2] and 'close_fds=True' in launched["args"][2]
    assert 'subprocess.DEVNULL' in launched["args"][2] and 'subprocess.CREATE_NO_WINDOW' in launched["args"][2]
    saved = json.loads((settings["runtime_root"] / "api" / "service.json").read_text(encoding="utf-8-sig"))
    assert saved["pid"] == 200 and saved["launcher_pid"] == 100
    assert saved["executable_path"] == record["executable_path"]
    assert "service-test-secret" not in result.stdout + result.stderr + json.dumps(saved)


def test_start_detects_moved_base_python_before_launching(tmp_path):
    root, settings, record, command = service_fixture(tmp_path)
    Path(record["executable_path"]).unlink()
    marker = tmp_path / "must-not-stop.txt"
    code = process_mocks(record, command, marker)
    code += "\nfunction Start-Process { throw 'MUST-NOT-LAUNCH' }\n& " + quoted(root / "scripts" / "start-service.ps1")
    result = run_powershell(tmp_path, code)
    assert result.returncode != 0 and "base Python has moved" in result.stderr
    assert "MUST-NOT-LAUNCH" not in result.stderr and not marker.exists()


@pytest.mark.skipif(os.name != 'nt' or os.environ.get('PHAROS_RUN_ORDINARY_LEAN') != '1',
                    reason='explicit ordinary-account real Lean acceptance')
def test_ordinary_start_http_real_lean_and_stop():
    """One tiny real proof; preserve its original receipt and commit in place."""
    import secrets
    import socket
    import _winapi
    from pharos.client import Client
    from pharos.integrations import lean_evidence
    source = SCRIPTS.parent
    workspace = source.parent.parent
    import tempfile
    # This user's normal Temp is writable without changing any project ACL.
    # It is not pytest's auto-cleaned base; retain original evidence here.
    evidence = Path(tempfile.mkdtemp(prefix='pharos-cooperative-default-'))
    program, data, runtime = evidence/'program', evidence/'data', evidence/'runtime'
    catalog = json.loads((source/'modules.json').read_bytes())
    names = {name for unit in catalog['modules'].values() for name in unit['files']}
    names.update(('modules.json','scripts/start-service.ps1','scripts/stop-service.ps1'))
    for name in names:
        target=program/name
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source/name,target)
    venv=program/'runtime/venv'
    venv.parent.mkdir(parents=True)
    _winapi.CreateJunction(sys.prefix,str(venv))
    project=data/'lean'
    (project/'.lake/build/lib/lean').mkdir(parents=True)
    (project/'lean-toolchain').write_text('leanprover/lean4:v4.35.0\n',encoding='utf-8')
    (project/'lakefile.toml').write_text('name="ordinaryProof"\n[[lean_lib]]\nname="Demo"\n',encoding='utf-8')
    (project/'lake-manifest.json').write_text('{"version":"1.1.0","packagesDir":".lake/packages","packages":[],"name":"ordinaryProof","lakeDir":".lake"}',encoding='utf-8')
    fact_id='ae8a528167ebab26'
    fact=data/'fact_graph/facts'/(fact_id+'.md')
    fact.parent.mkdir(parents=True)
    original=workspace/'研究资料/Pharos/fact_graph/facts'/(fact_id+'.md')
    shutil.copyfile(original,fact)
    cfg=program/'config/pharos.json'
    cfg.parent.mkdir()
    cfg.write_text(json.dumps({'data_root':str(data),'runtime_root':str(runtime),'output_root':str(evidence/'output'),
        'lean_project':str(project),'default_executor':'host_agent','review_executor':'host_agent',
        'lean_environment':{'PHAROS_LEAN_MAX_TIMEOUT':180,'PHAROS_LEAN_RUNNER':'cached',
        'PHAROS_LEAN_TOOLCHAIN_BIN':'C:/Users/示例/.elan/toolchains/leanprover--lean4---v4.35.0/bin'}},ensure_ascii=False),encoding='utf-8')
    with socket.socket() as reserve:
        reserve.bind(('127.0.0.1',0));port=reserve.getsockname()[1]
    token=secrets.token_urlsafe(32)
    env={**os.environ,'PYTHONUTF8':'1','PYTHONIOENCODING':'utf-8','PHAROS_HTTP_TOKEN':token,
         'PHAROS_BLUEPRINT_PYTHON':str(venv/'Scripts/python.exe')}
    report={'evidence_root':str(evidence),'scope':'use_default; ordinary process handles, HTTP and one real Lean proof; no UAC/CIM permission grant',
            'copied_fact_sha256':hashlib.sha256(fact.read_bytes()).hexdigest()}
    def script(name,*args):
        started=time.monotonic()
        result=subprocess.run([POWERSHELL,'-NoProfile','-NonInteractive','-File',str(program/'scripts'/name),*args],
            capture_output=True,encoding='utf-8',errors='replace',timeout=40,env=env)
        report[name]={'returncode':result.returncode,'stdout':result.stdout,'stderr':result.stderr,
                      'capture_seconds':time.monotonic()-started}
        (evidence/'acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        assert result.returncode==0,report[name]['stderr']
        return result
    script('start-service.ps1','-Port',str(port),'-StartupTimeoutSeconds','30')
    client=Client('http://127.0.0.1:'+str(port),token_env='PHAROS_HTTP_TOKEN',timeout=210)
    previous=os.environ.get('PHAROS_HTTP_TOKEN')
    os.environ['PHAROS_HTTP_TOKEN']=token
    try:
        health=client.health()
        assert Path(health['program_release']['program_root'])==program and Path(health['data_root'])==data
        report['health']=health
        read=client.call('fact_get',{'fact_id':fact_id,'with_proof':True})
        assert 'error' not in read and read
        report['fact_read']={'fact_id':fact_id,'returned_keys':list(read)}
        write_result=client.call('file_write',{'path':'ordinary-research.txt','text':'ordinary HTTP result'})
        assert 'error' not in write_result
        got=client.call('file_read',{'path':'ordinary-research.txt'})
        assert 'ordinary HTTP result' in json.dumps(got)
        report['ordinary_write_readback']=True
        source_result=client.call('file_write',{'path':'lean/Demo.lean','text':'namespace Demo\ntheorem add_zero (n : Nat) : n + 0 = n := Nat.add_zero n\nend Demo\n'})
        assert 'error' not in source_result
        started=time.monotonic()
        result=client.call('lean_check',{'source':'lean/Demo.lean','theorem':'Demo.add_zero','timeout':180})
        report['lean_seconds']=time.monotonic()-started
        report['lean_result']=result
        (evidence/'acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        assert result.get('status')=='verified',result
        receipt_path=Path(result['receipt']['result'])
        raw=receipt_path.read_bytes();receipt=json.loads(raw)
        lean_evidence.require_publication(receipt,receipt_path=receipt_path,receipt_sha256=hashlib.sha256(raw).hexdigest())
        modules=receipt['owned_build']['modules']
        assert modules and all(row.get('binding_version')==5 and row.get('binding_status')=='complete' for row in modules)
        report['original_receipt']=str(receipt_path)
        report['permanent_commit']=str(lean_evidence.publication_witness_path(receipt_path,receipt['publication_protocol']))
        report['axioms']=receipt['axioms']
        report['source_binding_versions']=[row['binding_version'] for row in modules]
        report['ordinary_acceptance_passed']=True
    finally:
        script('stop-service.ps1')
        if previous is None:os.environ.pop('PHAROS_HTTP_TOKEN',None)
        else:os.environ['PHAROS_HTTP_TOKEN']=previous
        (evidence/'acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')


def bash_executable():
    git_bash = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Git/bin/bash.exe"
    found = str(git_bash) if git_bash.is_file() else shutil.which("bash")
    if not found:
        pytest.skip("A Bash interpreter is required for retired shell entry-point checks")
    return found


@pytest.mark.parametrize("name", ["bootstrap.sh", "setup-codex.sh", "keep-mains.sh"])
def test_retired_shell_entrypoints_refuse_without_creating_runtime_or_credentials(tmp_path, name):
    bash = bash_executable()
    script = tmp_path / name
    shutil.copy2(SCRIPTS / name, script)
    environment = {**os.environ, "PATH": "", "BASH_ENV": "", "ENV": ""}
    before = {p.relative_to(tmp_path) for p in tmp_path.rglob("*")}
    result = subprocess.run(
        [bash, "--noprofile", "--norc", script.as_posix()], cwd=tmp_path,
        env=environment, capture_output=True, text=True, timeout=3,
    )
    assert result.returncode == 2, result.stderr
    assert "retired" in result.stderr
    assert {p.relative_to(tmp_path) for p in tmp_path.rglob("*")} == before

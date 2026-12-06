"""Isolated modules and real Python subprocesses; the production tree is never a target."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv

import pytest


SOURCE = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("module_maintenance_tests", SOURCE / "scripts/manage-modules.py")
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def module(files, imports=(), requires=None):
    return {"interface": 1, "requires": requires or {}, "files": files, "imports": list(imports)}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    src, target = tmp_path / "checkout", tmp_path / "program"
    write(src / "pharos/__init__.py", "from .release_runtime import bind_installation\nbind_installation()\n")
    shutil.copyfile(SOURCE / "pharos/release_runtime.py", src / "pharos/release_runtime.py")
    write(src / "pharos/piece.py", "VALUE = 1\n")
    write(src / "docs/use.md", "first guide")
    manifest = {"schema": 1, "modules": {
        "platform": module(["pharos/__init__.py", "pharos/release_runtime.py"]),
        "piece": module(["pharos/piece.py"], ["pharos.piece"], {"platform": 1}),
        "guides": module(["docs/use.md"])}}
    write(src / "modules.json", json.dumps(manifest))
    shutil.copytree(src, target)
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(target / "runtime/venv")
    site = (target / "runtime/venv/Lib/site-packages" if os.name == "nt" else
            next((target / "runtime/venv/lib").glob("python*/site-packages")))
    write(site / "test_editable.pth", str(target) + "\n")
    # OS process enumeration for old binaries is separately exercised on the
    # installation. The fixture creates its own interpreter and launches all its readers.
    monkeypatch.setattr(M, "inspect_legacy_processes", lambda root: None)
    return src, target, tmp_path / "reviewed.json"


def enroll(setup):
    src, root, audit_file = setup
    audit = M.audit(src, root)
    audit_file.write_bytes(M.encoded(audit))
    baseline = M.digest(audit_file.read_bytes())
    M.bootstrap(src, root, audit_file, baseline)
    return baseline


def issue(src, root, *names):
    preview, _, _ = M.plan(root, src, names, False)
    return M.apply(root, src, names, False, preview["plan_id"])


def test_changed_added_and_removed_files_and_repeated_upgrades_rollback(setup):
    src, root, _ = setup
    initial = enroll(setup)
    write(src / "pharos/piece.py", "VALUE = 2\n")
    second = issue(src, root, "piece")
    assert len(second["changes"]) == 1 and M.clean_state(root)["head"] == second["head"]
    manifest = M.read_json(src / "modules.json")
    manifest["modules"]["piece"] = module(["pharos/moved.py"], ["pharos.moved"], {"platform": 1})
    write(src / "modules.json", json.dumps(manifest))
    (src / "pharos/piece.py").unlink()
    write(src / "pharos/moved.py", "VALUE = 3\n")
    third = issue(src, root, "piece")
    assert not (root / "pharos/piece.py").exists() and (root / "pharos/moved.py").exists()
    assert M.rollback(root, third["head"])["head"] == second["head"]
    assert (root / "pharos/piece.py").read_text() == "VALUE = 2\n"
    assert not (root / "pharos/moved.py").exists()
    assert M.rollback(root, second["head"])["head"] == initial
    assert (root / "pharos/piece.py").read_text() == "VALUE = 1\n"


def test_legacy_audit_pin_unowned_and_drift(setup):
    src, root, audit_file = setup
    write(root / "pharos/piece.py", "legacy = True\n")
    audit = M.audit(src, root)
    assert not audit["modules"]["piece"]["known"]
    audit_file.write_bytes(M.encoded(audit))
    sha = M.digest(audit_file.read_bytes())
    with pytest.raises(ValueError, match="SHA-256"):
        M.bootstrap(src, root, audit_file, "0" * 64)
    write(root / "pharos/surprise.py", "unknown\n")
    with pytest.raises(ValueError, match="Unknown"):
        M.bootstrap(src, root, audit_file, sha)
    assert not (root / M.CONTROL).exists()
    (root / "pharos/surprise.py").unlink()
    M.bootstrap(src, root, audit_file, sha)
    write(root / "pharos/piece.py", "another local edit")
    with pytest.raises(ValueError, match="Unknown installed changes"):
        M.plan(root, src, ["guides"], False)


def test_missing_source_dependency_interface_and_failed_probe_restore_original(setup):
    src, root, _ = setup
    initial = enroll(setup)
    manifest = M.read_json(src / "modules.json")
    manifest["modules"]["platform"]["interface"] = 2
    manifest["modules"]["piece"]["requires"]["platform"] = 2
    write(src / "modules.json", json.dumps(manifest))
    with pytest.raises(ValueError, match="piece requires platform interface"):
        M.plan(root, src, ["platform"], False)
    (src / "pharos/piece.py").unlink()
    with pytest.raises(ValueError, match="Source file missing"):
        M.plan(root, src, [], True)
    write(src / "pharos/piece.py", "import intentionally_missing_module_for_pharos_tests\n")
    with pytest.raises(ValueError, match="intentionally_missing_module"):
        issue(src, root, "platform", "piece")
    assert M.clean_state(root)["head"] == initial
    assert (root / "pharos/piece.py").read_text() == "VALUE = 1\n"
    assert not (root / M.CONTROL / "pending.json").exists()


def test_via_actual_child_reader_only_guides_can_change(setup):
    src, root, _ = setup
    baseline = enroll(setup)
    cmd = ("import pharos; from pharos.release_runtime import startup_release; "
           "print(startup_release()['head'], flush=True); input(); print(startup_release()['head'])")
    child = subprocess.Popen([M.python_for(root), "-IB", "-c", cmd], cwd=root.parent,
                             text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert child.stdout.readline().strip() == baseline
        write(src / "pharos/piece.py", "VALUE = 5\n")
        with pytest.raises(ValueError, match="in use"):
            issue(src, root, "piece")
        write(src / "docs/use.md", "new guide")
        result = issue(src, root, "guides")
        assert result["guides_only"] and (root / "docs/use.md").read_text() == "new guide"
        assert M.rollback(root, result["head"])["guides_only"]
        out, err = child.communicate("\n", timeout=10)
        assert out.strip() == baseline and child.returncode == 0, err
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_record_blocks_legacy_runtime_but_guides_can_update(setup):
    src, root, _ = setup
    state_dir = root.parent / "runtime-state"
    data = root.parent / "private-research"
    write(data / "keep.txt", "evidence")
    write(state_dir / "api/service.json", "{}")
    config = root / "config/pharos.json"
    write(config, json.dumps({"runtime_root": str(state_dir), "data_root": str(data)}))
    original_config = config.read_bytes()
    enroll(setup)
    write(src / "pharos/piece.py", "VALUE = 9\n")
    with pytest.raises(ValueError, match="process record"):
        issue(src, root, "piece")
    write(src / "docs/use.md", "second")
    assert issue(src, root, "guides")["guides_only"]
    assert config.read_bytes() == original_config and (data / "keep.txt").read_text() == "evidence"


def test_crash_recovery_checks_third_party_change(setup):
    src, root, _ = setup
    enroll(setup)
    write(src / "pharos/piece.py", "VALUE = 2\n")
    out = issue(src, root, "piece")
    control = root / M.CONTROL
    received = M.read_json(control / "receipts" / (out["head"] + ".json"))
    M.write_atomic(control / "state.json", M.encoded(received["before"]))
    M.write_atomic(control / "pending.json", M.encoded(received))
    with pytest.raises(ValueError, match="recover"):
        M.clean_state(root)
    write(root / "pharos/piece.py", "third party")
    with pytest.raises(ValueError, match="Unrecognized file"):
        M.recover(root)
    assert (control / "pending.json").is_file() and (root / "pharos/piece.py").read_text() == "third party"
    write(root / "pharos/piece.py", "VALUE = 2\n")
    assert M.recover(root)["side"] == "before"
    assert (root / "pharos/piece.py").read_text() == "VALUE = 1\n"


def test_venv_shadowing_refused_and_pinned_manager_can_upgrade_and_revert(setup):
    src, root, _ = setup
    enroll(setup)
    candidate = src / "next-manager.py"
    candidate.write_bytes(Path(M.__file__).read_bytes() + b"\n# next compatible manager\n")
    v1 = M.manager_plan(root, candidate)
    M.manager_apply(root, candidate, v1["plan_id"])
    boot = root / M.CONTROL / M.MANAGER
    live = root / M.CONTROL / "managers" / (v1["after"] + ".py")
    assert hashlib.sha256(live.read_bytes()).hexdigest() == v1["after"]
    observed = subprocess.run([sys.executable, "-IB", boot, "verify", "--target", root],
                              capture_output=True, timeout=20)
    assert observed.returncode == 0, observed.stderr
    spec = importlib.util.spec_from_file_location("next_release_manager", live)
    new = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(new)
    new.inspect_legacy_processes = lambda target: None
    reverse = new.manager_plan(root, boot)
    new.manager_apply(root, boot, reverse["plan_id"])
    assert M.clean_state(root)["manager"] == v1["before"]
    pth = next((root / "runtime/venv").rglob("test_editable.pth"))
    write(pth, str(src) + "\n")
    with pytest.raises(ValueError, match="probe failed"):
        M.probe(root)


def test_blueprint_exact_resources_can_plan_apply_and_reject_unowned_types(setup):
    src, root, _ = setup
    config = 'agents/resources/default-style/plastex.cfg'
    guide = 'agents/resources/writing-blueprint/Writing-the-blueprint.html'
    sty = 'agents/resources/default-style/blueprint.sty'
    for base in (src, root):
        write(base / config, '[general]\nrenderer=HTML5\n')
        write(base / guide, '<html>Original guide</html>')
        write(base / sty, '\\ProvidesPackage{blueprint}\n')
    manifest = M.read_json(src / 'modules.json')
    manifest['modules']['blueprint_assets'] = module([config, guide, sty])
    write(src / 'modules.json', json.dumps(manifest))
    enroll(setup)
    write(src / config, '[general]\nrenderer=HTML5\n[document]\ntoc-depth=2\n')
    plan, _, _ = M.plan(root, src, ['blueprint_assets'], False)
    assert any(change['path'] == config for change in plan['changes'])
    applied = M.apply(root, src, ['blueprint_assets'], False, plan['plan_id'])
    assert applied['head'] and (root / config).read_bytes() == (src / config).read_bytes()
    assert (root / guide).read_bytes() == (src / guide).read_bytes()
    assert not M.managed('agents/resources/other.html')
    assert (root / sty).read_bytes() == (src / sty).read_bytes()
    assert not M.managed('agents/resources/default-style/other.sty')
    assert not M.managed('agents/resources/default-style/other.cfg')
    assert not M.managed('agents/resources/default-style/evil.exe')


def test_actual_catalog_manages_exact_publication_script():
    source = Path(__file__).resolve().parents[2]
    record = M.catalog(source)['platform']
    name = 'scripts/publish-data.py'
    assert record['files'][name] == M.digest((source / name).read_bytes())
    assert not M.managed('scripts/arbitrary.py')


def test_mathbox_resources_have_exact_ownership_without_widening_unknown_files(tmp_path):
    names=['agents/resources/default-style/pharos-mathboxes.css',
           'agents/resources/default-style/native-templates/pharos.jinja2s']
    for name in names: write(tmp_path/name,'fixture resource')
    manifest={'schema':1,'modules':{'paper_style':module(names)}}
    write(tmp_path/'modules.json',json.dumps(manifest))
    assert set(M.catalog(tmp_path)['paper_style']['files'])==set(names)
    manifest['modules']['paper_style']['files']=names[:1]
    write(tmp_path/'modules.json',json.dumps(manifest))
    with pytest.raises(ValueError,match='without an owner'):M.catalog(tmp_path)
    assert not M.managed('agents/resources/default-style/unregistered.css')
    assert not M.managed('agents/resources/default-style/native-templates/unregistered.jinja2s')


def test_root_guides_replace_legacy_paths_and_rollback_restores_them(setup):
    src, root, _ = setup
    enroll(setup)
    manifest = M.read_json(src / "modules.json")
    files = manifest["modules"]["guides"]["files"]
    files.append("docs/modify.md")
    write(src / "docs/modify.md", "old maintenance guide")
    write(src / "modules.json", json.dumps(manifest))
    legacy = issue(src, root, "guides")

    files[:] = ["docs/use.md"]
    (src / "docs/modify.md").unlink()
    write(src / "modules.json", json.dumps(manifest))
    with pytest.raises(ValueError, match="both program-root guides"):
        M.plan(root, src, ["guides"], False)

    files[:] = ["skill.md", "modify.md"]
    (src / "docs/use.md").unlink()
    write(src / "modules.json", json.dumps(manifest))
    write(src / "skill.md", "canonical use")
    write(src / "modify.md", "canonical maintenance")
    preview, _, _ = M.plan(root, src, ["guides"], False)
    assert preview["guides_only"]
    result = M.apply(root, src, ["guides"], False, preview["plan_id"])
    assert (root / "skill.md").read_text() == "canonical use"
    assert (root / "modify.md").read_text() == "canonical maintenance"
    assert not (root / "docs/use.md").exists() and not (root / "docs/modify.md").exists()
    assert M.clean_state(root)["modules"]["guides"]["files"]["skill.md"] == M.digest(b"canonical use")

    files.remove("modify.md")
    (src / "modify.md").unlink()
    write(src / "modules.json", json.dumps(manifest))
    with pytest.raises(ValueError, match="both program-root guides"):
        M.plan(root, src, ["guides"], False)
    assert M.rollback(root, result["head"])["head"] == legacy["head"]
    assert not (root / "skill.md").exists() and not (root / "modify.md").exists()
    assert (root / "docs/use.md").read_text() == "first guide"
    assert (root / "docs/modify.md").read_text() == "old maintenance guide"

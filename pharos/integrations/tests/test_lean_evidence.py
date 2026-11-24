"""Freshness binds the real imported files, not just dependency version labels."""
import time
import subprocess
import os
from copy import deepcopy

import pytest

from pharos.integrations import lean_environment, lean_evidence
from pharos.integrations.tests import evidence
from pharos.request import CURRENT


def _simple_receipt(config):
    project, binary, library, module, metadata = config
    manifest = lean_evidence.capture([{'module': 'DemoImport', 'path': str(module)}],
                                     [str(library)], binary, time.time_ns() + 10**9)
    return {**metadata, 'project': str(project), 'runner': 'cached',
            'import_paths': [str(library)], 'dependency_manifest': manifest,
            'toolchain_bin': str(binary), 'lean_binary_sha256': evidence.digest(binary / 'lean.exe')}


def _owned_receipt_pair(tmp_path, monkeypatch):
    project, binary, library, external, metadata = evidence.environment(tmp_path, monkeypatch)
    (project / 'lakefile.toml').write_text('name = "example"\n[[lean_lib]]\nname = "Owned"\n', encoding='utf-8')
    source, artifact = project / 'Owned.lean', library / 'Owned.olean'
    source.write_text('def owned := True\n', encoding='utf-8')
    artifact.write_bytes(b'owned compiled artifact')
    roots = lean_environment.library_specs(project)
    configuration = lean_environment.build_configuration(project)
    compiler = evidence.digest(binary / 'lean.exe')
    files = [{'path': str(external), 'sha256': evidence.digest(external)}]
    group = {'group_id': lean_environment.fingerprint(files), 'files': files}
    entry = {'module': 'Owned', 'source': str(source), 'source_sha256': evidence.digest(source),
             'artifact': str(artifact), 'artifacts': [{'path': str(artifact), 'sha256': evidence.digest(artifact)}],
             'external_group': group['group_id'], 'own_inputs': [], 'returncode': 0}
    entry['input_fingerprint'] = lean_environment.fingerprint({'source': entry['source_sha256'],
        'external': group['group_id'], 'owned': [], 'configuration': configuration,
        'compiler': compiler, 'options': roots[0]['lean_args']})
    manifest = lean_evidence.capture([{'module': 'Owned', 'path': str(artifact)}],
        [str(library)], binary, time.time_ns() + 10**9,
        loaded_artifacts=[str(artifact)], source_roots=roots)
    first = {**metadata, 'project': str(project), 'runner': 'cached', 'source_roots': roots,
             'import_paths': [str(library)], 'dependency_manifest': manifest, 'toolchain_bin': str(binary),
             'lean_binary_sha256': compiler, 'build_configuration_sha256': configuration,
             'owned_build': {'schema_version': 1, 'configuration_sha256': configuration,
                             'modules': [entry], 'external_inputs': [group]}}
    second = deepcopy(first)
    second['owned_build']['modules'][0]['reused_from'] = 'another-real-check.receipt.json'
    return first, second, external


@pytest.mark.parametrize('readonly', [True, False])
def test_owned_external_group_reuse_is_limited_to_one_read_request(tmp_path, monkeypatch, readonly):
    first, second, external = _owned_receipt_pair(tmp_path, monkeypatch)
    token = CURRENT.set({'readonly_evidence_cache': {}} if readonly else {})
    try:
        lean_evidence.validate(first)
        external.write_bytes(b'changed external build input after the first snapshot')
        if readonly:
            lean_evidence.validate(second)
        else:
            with pytest.raises(ValueError, match='Owned build input changed'):
                lean_evidence.validate(second)
    finally:
        CURRENT.reset(token)
    token = CURRENT.set({'readonly_evidence_cache': {}})
    try:
        with pytest.raises(ValueError, match='Owned build input changed'):
            lean_evidence.validate(second)
    finally:
        CURRENT.reset(token)


def test_forged_group_id_cannot_reuse_another_file_inventory(tmp_path, monkeypatch):
    first, second, external = _owned_receipt_pair(tmp_path, monkeypatch)
    other = external.with_name('Other.olean')
    other.write_bytes(external.read_bytes())
    second['owned_build']['external_inputs'][0]['files'][0]['path'] = str(other)
    token = CURRENT.set({'readonly_evidence_cache': {}})
    try:
        lean_evidence.validate(first)
        with pytest.raises(ValueError, match='external-input inventory changed'):
            lean_evidence.validate(second)
    finally:
        CURRENT.reset(token)


def test_readonly_evidence_memo_does_not_survive_a_request(tmp_path, monkeypatch):
    config = evidence.environment(tmp_path, monkeypatch)
    receipt = _simple_receipt(config)
    token = CURRENT.set({'readonly_evidence_cache': {}})
    try:
        lean_evidence.validate(receipt)
        lean_evidence.validate(receipt)
    finally:
        CURRENT.reset(token)
    config[3].write_bytes(b'changed dependency between read requests')
    token = CURRENT.set({'readonly_evidence_cache': {}})
    try:
        with pytest.raises(ValueError, match='contents changed'):
            lean_evidence.validate(receipt)
    finally:
        CURRENT.reset(token)


def test_review_without_readonly_memo_detects_same_context_changes(tmp_path, monkeypatch):
    config = evidence.environment(tmp_path, monkeypatch)
    receipt = _simple_receipt(config)
    token = CURRENT.set({})
    try:
        lean_evidence.validate(receipt)
        config[3].write_bytes(b'changed dependency during review')
        with pytest.raises(ValueError, match='contents changed'):
            lean_evidence.validate(receipt)
    finally:
        CURRENT.reset(token)


def test_check_inventory_rehashes_changed_content_at_the_end(tmp_path):
    dependency = tmp_path / 'Dependency.olean'
    dependency.write_bytes(b'original artifact')
    before = dependency.stat()
    inventory = lean_evidence.CheckFiles(lambda: None)
    first = inventory.stamp(dependency)
    dependency.write_bytes(b'modified artifact')
    os.utime(dependency, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert inventory.stamp(dependency) == first  # Shared only until the mandatory final pass.
    with pytest.raises(ValueError, match='input changed'):
        inventory.recheck()


def test_successfully_recompiled_owned_output_can_replace_its_old_fingerprint(tmp_path):
    artifact = tmp_path / 'Owned.olean'
    artifact.write_bytes(b'previous output')
    inventory = lean_evidence.CheckFiles(lambda: None)
    old = inventory.stamp(artifact)
    artifact.write_bytes(b'new compiler output')
    new = inventory.stamp(artifact, refresh=True)
    assert new['sha256'] != old['sha256']
    inventory.recheck()


def test_first_use_batch_preserves_inventory_order_and_shares_duplicate_files(tmp_path):
    first, second = tmp_path / 'First.olean', tmp_path / 'Second.olean'
    first.write_bytes(b'first')
    second.write_bytes(b'second')
    inventory = lean_evidence.CheckFiles(lambda: None)
    stamps = inventory.stamps([first, second, first])
    assert [item['path'] for item in stamps] == [str(first), str(second), str(first)]
    assert stamps[0] == stamps[2] and len(inventory.files) == 2
    inventory.recheck()


@pytest.mark.parametrize('change', ['artifact', 'source', 'part_added', 'part_removed', 'binary', 'resolution'])
def test_actual_dependency_changes_require_rechecking(tmp_path, monkeypatch, change):
    config = evidence.environment(tmp_path, monkeypatch)
    project, binary, library, module, _ = config
    source = project / 'DemoImport.lean'
    source.write_text('def imported := True\n', encoding='utf-8')
    server = module.with_name(module.name + '.server')
    server.write_bytes(b'server content')
    manifest = lean_evidence.capture([{'module': 'DemoImport', 'path': str(module)}],
                                     [str(library)], binary, time.time_ns() + 1_000_000_000)
    receipt = {**config[-1], 'project': str(project), 'runner': 'cached',
               'import_paths': [str(library)], 'dependency_manifest': manifest,
               'lean_binary_sha256': evidence.digest(binary / 'lean.exe')}
    lean_evidence.validate(receipt)
    if change == 'artifact': module.write_bytes(b'new compiled content')
    elif change == 'source': source.write_text('def imported := False\n', encoding='utf-8')
    elif change == 'part_added': module.with_name(module.name + '.private').write_bytes(b'private content')
    elif change == 'part_removed': server.unlink()
    elif change == 'binary': (binary / 'lean.exe').write_bytes(b'changed executable')
    else:
        shadow = project / 'shadow'
        shadow.mkdir()
        (shadow / module.name).write_bytes(module.read_bytes())
        monkeypatch.setattr(lean_environment, 'cached_import_paths', lambda *a: [str(shadow), str(library)])
        receipt['import_paths'] = [str(shadow), str(library)]
    with pytest.raises(ValueError): lean_evidence.validate(receipt)


def test_incomplete_manifests_and_dependencies_changed_during_check_are_rejected(tmp_path, monkeypatch):
    project, binary, library, module, _ = evidence.environment(tmp_path, monkeypatch)
    with pytest.raises(ValueError): lean_evidence.validate({'dependency_manifest': {}})
    with pytest.raises(ValueError): lean_evidence.capture([], [str(library)], binary, time.time_ns())
    with pytest.raises(ValueError):
        lean_evidence.capture([{'module': 'DemoImport', 'path': str(module)}], [str(library)], binary, 0)


@pytest.mark.parametrize('loaded', [False, True])
def test_inventory_scan_obeys_the_same_check_budget(tmp_path, monkeypatch, loaded):
    project, binary, library, module, _ = evidence.environment(tmp_path, monkeypatch)

    def expired():
        raise subprocess.TimeoutExpired('shared check budget', 0)

    with pytest.raises(subprocess.TimeoutExpired):
        lean_evidence.capture([{'module': 'DemoImport', 'path': str(module)}],
            [str(library)], binary, time.time_ns() + 10**9,
            loaded_artifacts=[str(module)] if loaded else None, budget=expired)


@pytest.mark.parametrize('change', ['ir', 'signature', 'source', 'config', 'missing_ir'])
def test_loaded_inventory_binds_new_ir_parts_and_build_configuration(tmp_path, monkeypatch, change):
    project, binary, library, module, metadata = evidence.environment(tmp_path, monkeypatch)
    (project / 'lakefile.toml').write_text('name = "example"\n', encoding='utf-8')
    source = project / 'DemoImport.lean'
    source.write_text('def imported := True\n', encoding='utf-8')
    signature, ir = module.with_suffix('.ir.sig'), module.with_suffix('.ir')
    signature.write_bytes(b'signature')
    ir.write_bytes(b'IR implementation')
    files = [module, signature, ir]
    imports = [{'module': 'DemoImport', 'path': str(module), 'has_data': True,
                'module_is_module': False, 'import_all': True, 'ir_loaded': True}]
    manifest = lean_evidence.capture(imports, [str(library)], binary, time.time_ns() + 10**9,
                                     loaded_artifacts=[str(p) for p in files], source_roots=[])
    receipt = {**metadata, 'project': str(project), 'runner': 'cached', 'source_roots': [],
               'import_paths': [str(library)], 'dependency_manifest': manifest,
               'build_configuration_sha256': lean_environment.build_configuration(project),
               'toolchain_bin': str(binary), 'lean_binary_sha256': evidence.digest(binary / 'lean.exe')}
    lean_evidence.validate(receipt)
    if change == 'ir': ir.write_bytes(b'different IR')
    elif change == 'signature': signature.write_bytes(b'different signature')
    elif change == 'source': source.write_text('def imported := False\n', encoding='utf-8')
    elif change == 'config': (project / 'lakefile.toml').write_text('name = "changed"\n', encoding='utf-8')
    else: ir.unlink()
    with pytest.raises((OSError, ValueError)):
        lean_evidence.validate(receipt)


def test_unloaded_neighbor_ir_does_not_change_a_recorded_import(tmp_path, monkeypatch):
    project, binary, library, module, metadata = evidence.environment(tmp_path, monkeypatch)
    (project / 'lakefile.toml').write_text('name = "example"\n', encoding='utf-8')
    ir = module.with_suffix('.ir')
    ir.write_bytes(b'not loaded')
    manifest = lean_evidence.capture([{'module': 'DemoImport', 'path': str(module),
                                      'has_data': True, 'module_is_module': False,
                                      'import_all': False, 'ir_loaded': False}],
              [str(library)], binary, time.time_ns() + 10**9,
              loaded_artifacts=[str(module)], source_roots=[])
    receipt = {**metadata, 'project': str(project), 'runner': 'cached', 'source_roots': [],
               'import_paths': [str(library)], 'dependency_manifest': manifest,
               'build_configuration_sha256': lean_environment.build_configuration(project),
               'toolchain_bin': str(binary), 'lean_binary_sha256': evidence.digest(binary / 'lean.exe')}
    ir.write_bytes(b'still not loaded')
    lean_evidence.validate(receipt)


def test_recorded_toolchain_survives_a_different_global_default(tmp_path, monkeypatch):
    project, binary, library, module, metadata = evidence.environment(tmp_path, monkeypatch)
    manifest = lean_evidence.capture([{'module': 'DemoImport', 'path': str(module)}],
                                     [str(library)], binary, time.time_ns() + 10**9)
    receipt = {**metadata, 'project': str(project), 'runner': 'cached',
               'import_paths': [str(library)], 'dependency_manifest': manifest,
               'toolchain_bin': str(binary), 'lean_binary_sha256': evidence.digest(binary / 'lean.exe')}
    monkeypatch.setattr(lean_environment, 'toolchain_bin', lambda _: tmp_path / 'different-default/bin')
    lean_evidence.validate(receipt)


def test_srcdir_source_is_required_for_owned_import(tmp_path, monkeypatch):
    project, binary, library, module, _ = evidence.environment(tmp_path, monkeypatch)
    shared = tmp_path / 'shared'
    shared.mkdir()
    (project / 'lakefile.toml').write_text(
        'name = "example"\n[[lean_lib]]\nname = "DemoImport"\nsrcDir = "../shared"\n', encoding='utf-8')
    roots = lean_environment.library_specs(project)
    with pytest.raises(ValueError, match='Missing or escaped owned Lean source'):
        lean_evidence.capture([{'module': 'DemoImport', 'path': str(module)}],
            [str(library)], binary, time.time_ns() + 10**9,
            loaded_artifacts=[str(module)], source_roots=roots)


@pytest.mark.parametrize('change', ['shadow', 'new_ir', 'same_time_content'])
def test_end_of_check_re_resolves_search_prefix_ir_and_content(tmp_path, change):
    first, second = tmp_path/'earlier', tmp_path/'later'
    first.mkdir()
    (second/'Pkg').mkdir(parents=True)
    artifact = second/'Pkg/Demo.olean'
    artifact.write_bytes(b'original')
    stamp = artifact.stat()
    inventory = lean_evidence.CheckFiles(lambda: None)
    lean_evidence.capture(
        [{'module':'Pkg.Demo', 'path':str(artifact), 'has_data':True,
          'module_is_module':False, 'ir_loaded':False, 'import_all':True}],
        [str(first),str(second)], tmp_path/'toolchain/bin',time.time_ns()+10**9,
        loaded_artifacts=[str(artifact)], source_roots=[], inventory=inventory)
    if change == 'shadow':
        (first/'Pkg').mkdir()
        (first/'Pkg/Demo.olean').write_bytes(b'original')
    elif change == 'new_ir':
        artifact.with_suffix('.ir.sig').write_bytes(b'signature')
        artifact.with_suffix('.ir').write_bytes(b'body')
    else:
        artifact.write_bytes(b'modified')
        os.utime(artifact, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    with pytest.raises(ValueError, match='changed'):
        inventory.recheck()
def test_manifest_declared_nested_package_files_and_git_subdir(tmp_path):
    from pharos.integrations import lean_environment
    import json
    package = tmp_path/'.lake/packages/demo/subproject'
    config = package/'config/custom.lean'
    manifest = package/'locks/nested.json'
    for path in (config,manifest):
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text('original',encoding='utf-8')
    (tmp_path/'lake-manifest.json').write_text(json.dumps({'packages':[{
        'type':'git','name':'demo','subDir':'subproject','configFile':'config/custom.lean',
        'manifestFile':'locks/nested.json'}]}),encoding='utf-8')
    assert {config,manifest}.issubset(lean_environment.configuration_files(tmp_path))
    manifest.unlink()
    assert manifest not in lean_environment.configuration_files(tmp_path)
    assert manifest.parent in lean_environment.package_roots(tmp_path)


@pytest.mark.parametrize('event',['source','private','namespace','external_ir','reparse','self_output'])
def test_continuous_resolution_changes_survive_disappearance(tmp_path,event):
    import _winapi
    root=tmp_path/'imports'
    outside=tmp_path/'external'
    root.mkdir()
    outside.mkdir()
    link=root/'Pkg'
    _winapi.CreateJunction(str(outside),str(link))
    guard=lean_evidence.ResolutionChanges([root],[root],[],lambda:None)
    try:
        if event=='reparse':
            with pytest.raises(PermissionError):
                link.rename(root/'revoked')
            guard.check()
            return
        target=(root/'Expected.olean' if event=='self_output' else
                outside/'Child.ir.sig' if event=='external_ir' else root/'FreshNamespace' if event=='namespace'
                else root/('Dep.lean' if event=='source' else 'Dep.olean.private'))
        if event=='self_output':
            with guard.writing([target]):
                target.write_bytes(b'legitimate')
            guard.check()
            target.write_bytes(b'late unexpected mutation')
        elif event=='namespace':
            target.mkdir()
            target.rmdir()
        else:
            target.write_bytes(b'transient')
            target.unlink()
        with pytest.raises(ValueError,match='resolution changed'):
            guard.check()
        with pytest.raises(ValueError,match='resolution changed'):
            guard.check()  # sticky even after the directory was restored
    finally:
        guard.close()


def test_unreadable_change_buffer_cannot_certify(tmp_path,monkeypatch):
    guard=lean_evidence.ResolutionChanges([tmp_path],[tmp_path],[],lambda:None)
    try:
        (tmp_path/'ordinary.lean').write_bytes(b'')
        with monkeypatch.context() as m:
            m.setattr(guard.file,'GetOverlappedResult',lambda *args:0)
            with pytest.raises(ValueError,match='overflow'):
                guard.check()
        with pytest.raises(ValueError,match='overflow'):
            guard.check()
    finally:
        guard.close()


def test_generated_lean_inputs_bound_and_read_only(tmp_path):
    path=tmp_path/'Generated.lean'
    path.write_bytes(b'def expected := 1')
    with pytest.raises(ValueError,match='before execution'):
        with lean_evidence.pinned_bytes(path,b'different'):
            pytest.fail('Changed bytes accepted')
    with lean_evidence.pinned_bytes(path,path.read_bytes()):
        with pytest.raises(PermissionError):
            path.write_bytes(b'changed')


def test_experimental_owned_v4_does_not_authorize_a_current_proof():
    historical={'status':'verified','owned_build':{'modules':[{'module':'A','binding_version':4}]}}
    with pytest.raises(ValueError,match='fresh check'):
        lean_evidence.require_publication(historical)
    prior={'status':'verified','owned_build':{'modules':[{'module':'A'}]}}
    lean_evidence.require_publication(prior)

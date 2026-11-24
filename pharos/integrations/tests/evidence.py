"""Small real files for receipt/freshness tests; no mocked freshness validator."""
import hashlib
import time

from pharos.integrations import lean_environment, lean_evidence


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def environment(root, monkeypatch):
    project = root / 'lake'
    library = project / '.lake/build/lib/lean'
    library.mkdir(parents=True)
    module = library / 'DemoImport.olean'
    module.write_bytes(b'compiled test dependency')
    binary = root / 'toolchain/bin'
    binary.mkdir(parents=True)
    (binary / 'lean.exe').write_bytes(b'test executable')
    metadata = {'lean_toolchain': 'pin', 'lake_manifest_sha256': 'manifest', 'mathlib': None}
    monkeypatch.setattr(lean_environment, 'project_build_metadata', lambda _: dict(metadata))
    monkeypatch.setattr(lean_environment, 'toolchain_bin', lambda _: binary)
    return project, binary, library, module, metadata


def receipt(source, destination, theorem, config, export, *, proved=True):
    project, binary, library, module, metadata = config
    root = next(node for node in export['nodes'] if node['name'] == theorem)
    imports = [{'module': 'DemoImport', 'path': str(module)}]
    export.update(schema_version=2, imports=imports)
    root.update(has_proof=proved, has_value=True, is_statement_definition=not proved,
                is_proposition=proved, expanded_statement='True')
    if not proved:
        root.update(kind='definition', definition_body='True')
    return {'schema_version': 2, 'status': 'verified' if proved else 'formalized',
            'source': str(source), 'source_sha256': digest(source), 'project': str(project),
            'result': str(destination), 'theorem': theorem, 'declaration': theorem + ' : ' + root['statement'],
            'root_declaration': root, 'proof_status': 'verified' if proved else 'unproved',
            'axioms': [], 'checked_at': 'test', 'lean_version': 'test', 'runner': 'cached',
            'import_paths': [str(library)], 'lean_binary_sha256': digest(binary / 'lean.exe'),
            'dependencies': export,
            'dependency_manifest': lean_evidence.capture(imports, [str(library)], binary, time.time_ns() + 1_000_000_000),
            **metadata}


def correct(*args):
    return {'verdict': 'correct', 'verification_report': {
        'summary': 'Test verifier confirms the explicitly supplied correspondence.', 'critical_errors': [], 'gaps': []}}

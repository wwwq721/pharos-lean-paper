"""Versioned draft builds and explicit paper acceptance for all harnesses."""
from __future__ import annotations

import json
import re
import shutil
import tempfile
from contextlib import ExitStack
from pathlib import Path

from pharos.core._util import atomic_text, utc_now
from pharos.platform import file_lock
from pharos.resources import route_files
from pharos.tasks import digest
from .paper_structure import check_structure, raw_hash, source_set
from .paper_formalization import (PROOF_STATUS_TEXT, dependency_inventory, proof_statuses,
                                  requirements, validate as validate_formalization)

ROOT = Path(__file__).resolve().parents[2]


GUIDE = 'agents/resources/writing-blueprint/Writing-the-blueprint.html'
GUIDE_SHA256 = 'e9fdaff96ac48fc18e988bf6ca5904ed837ee28a28d401f56499195600c4f081'


def policy():
    rows = route_files('paper_writing', 'acceptance', root=ROOT, required_resource='paper_interface')
    rows += route_files('paper_style', 'presentation', root=ROOT)
    rules = {name: (ROOT / name).read_bytes().decode('utf-8')
             for name in dict.fromkeys(row['source'] for row in rows)}
    if not all(text.strip() for text in rules.values()):
        raise ValueError('Empty required paper review guidance')
    if raw_hash(ROOT / GUIDE) != GUIDE_SHA256:
        raise ValueError('The fixed Writing the blueprint snapshot changed')
    value = {'schema_version': 5, 'kind': 'blueprint_paper_acceptance',
             'publication':{'mode':'windows_native_create_only','expected_sha256':'conflict check only; never overwrite permission'},
             'rules': rules, 'guide': {'path': GUIDE, 'sha256': GUIDE_SHA256,
                 'html': (ROOT / GUIDE).read_bytes().decode('utf-8')},
             'adaptation': {'interface': 'docs/paper.md',
                            'sha256': raw_hash(ROOT / 'docs/paper.md')}}
    return value, digest(value)


def _compile(root, path, snapshot, workspace):
    from .paper import (tex_compile, tex_engine, blueprint_web, external_graph_payload,
                        presentation_files, prepare_print_presentation, annotate_proof_targets, execution_identity)
    builder_identity = execution_identity()
    projection = snapshot['blueprint']['build_projection']
    if projection.get('unresolved_external'):
        raise ValueError('Unresolved cross-document Blueprint dependencies cannot be built')
    engine = tex_engine()
    if not engine:
        raise ValueError('No configured TeX compiler is available')
    staged = workspace / 'inputs'
    for row in snapshot['files']:
        copy = staged / row['path']
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / row['path'], copy)
        if raw_hash(copy) != row['raw_sha256']:
            raise ValueError('Blueprint input changed while staging: ' + row['path'])
    for name, text in projection['projected_files'].items():
        copy = (staged / name).resolve()
        if not copy.is_relative_to(staged.resolve()):
            raise ValueError('Blueprint projection escaped its isolated directory')
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(text.encode('utf-8'))
    web_entry = (staged / projection['web_entry']).resolve()
    print_entry = (staged / projection['print_entry']).resolve()
    if not all(p.is_relative_to(staged.resolve()) and p.is_file() for p in (web_entry, print_entry)):
        raise ValueError('Blueprint web/print entries must be staged inputs')
    presentation = presentation_files()
    status_text = {key: PROOF_STATUS_TEXT[value] for key, value in snapshot.get('proof_statuses', {}).items()}
    annotate_proof_targets(staged, snapshot['blueprint'], status_text)
    web = workspace / 'web'
    graph_payload=external_graph_payload(snapshot,staged)
    environment = (blueprint_web(web_entry,web,graph_projection=graph_payload) if graph_payload is not None
                   else blueprint_web(web_entry,web))
    environment['execution_identity'] = builder_identity
    environment['program_root'] = str(ROOT)
    environment['paper_delivery_module'] = str(Path(__file__).resolve())
    environment['presentation'] = prepare_print_presentation(staged, print_entry,
        [node['type'] for node in snapshot['blueprint']['nodes']])
    if presentation != presentation_files() or environment['presentation']['resources'] != presentation:
        raise ValueError('Paper presentation resources changed during rendering')
    staged_snapshot={str(p.resolve()):raw_hash(p) for p in staged.rglob('*') if p.is_file()}
    pdf_dir = workspace / 'print'
    pdf_dir.mkdir()
    error = tex_compile(engine, pdf_dir, print_entry.name, source_directory=print_entry.parent, recorder=True)
    if error:
        raise ValueError('TeX compilation failed: ' + error)
    output = pdf_dir / print_entry.with_suffix('.pdf').name
    if not output.is_file() or not output.stat().st_size:
        raise ValueError('Document compiler produced no PDF')
    with output.open('rb') as stream:
        header = stream.read(8)
        stream.seek(max(0, output.stat().st_size - 1024))
        if not header.startswith(b'%PDF-') or b'%%EOF' not in stream.read():
            raise ValueError('Document compiler produced an incomplete PDF')
    import subprocess
    environment['tex_inputs'] = _audit_tex_inputs(root, staged, pdf_dir, print_entry, engine, expected_files=staged_snapshot)
    environment['tex_engine'] = str(Path(engine).resolve())
    environment['tex_engine_sha256'] = raw_hash(Path(engine))
    environment['tex_version'] = subprocess.run([engine, '--version'], capture_output=True,
        text=True, encoding='utf-8', errors='replace', timeout=15).stdout.splitlines()[:2]
    return output, web, staged, environment



def _audit_tex_inputs(data_root,staged,output_dir,entry,engine,*,expected_files=None):
    """Check the engine's actual recorder inputs, not only a TeX text scan."""
    import os
    import subprocess
    fls=output_dir/entry.with_suffix('.fls').name
    if not fls.is_file(): raise ValueError('TeX recorder did not produce an actual input list')
    staged=staged.resolve();output_dir=output_dir.resolve();data_root=data_root.resolve()
    system_roots=[]
    kpse=Path(engine).with_name('kpsewhich.exe' if os.name=='nt' else 'kpsewhich')
    if kpse.is_file():
        for name in ('TEXMFROOT','TEXMFDIST','TEXMFLOCAL','TEXMFHOME','TEXMFVAR','TEXMFSYSVAR','TEXMFSYSCONFIG'):
            result=subprocess.run([str(kpse),'--var-value='+name],capture_output=True,text=True,
                encoding='utf-8',errors='replace',timeout=10)
            for value in re.split(r'[;,{}]',result.stdout.strip()):
                value=value.strip().lstrip('!')
                if value and '$' not in value:
                    path=Path(value).expanduser()
                    if path.is_absolute() and path.is_dir(): system_roots.append(path.resolve())
    font_roots=[Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts'] if os.name=='nt' else [Path('/usr/share/fonts'),Path('/usr/local/share/fonts')]
    generated={'.aux','.out','.toc','.lof','.lot','.log','.fls','.synctex','.bbl'}
    working=entry.parent;rows={}
    for line in fls.read_text(encoding='utf-8',errors='replace').splitlines():
        if line.startswith('PWD '): working=Path(line[4:]).resolve()
        if not line.startswith('INPUT '): continue
        name=line[6:].strip().strip('"');path=Path(name)
        path=(path if path.is_absolute() else working/path).resolve()
        if path.is_relative_to(staged):
            if expected_files is not None and (str(path) not in expected_files or raw_hash(path)!=expected_files[str(path)]):
                raise ValueError('TeX read an unregistered or changed staged input: '+str(path))
            kind='frozen_local'
        elif path.is_relative_to(output_dir) and path.suffix.lower() in generated: kind='generated_auxiliary'
        elif path.is_relative_to(data_root):
            raise ValueError('TeX read the original data root instead of staged inputs: '+str(path))
        elif any(path.is_relative_to(root) for root in system_roots): kind='system_tex'
        elif any(path.is_relative_to(root.resolve()) for root in font_roots if root.is_dir()): kind='system_font'
        else: raise ValueError('TeX read an unregistered local input: '+str(path))
        if not path.is_file(): raise ValueError('Recorded TeX input is missing: '+str(path))
        rows[str(path)]={'path':str(path),'kind':kind,'sha256':raw_hash(path)}
    if not any(row['kind']=='frozen_local' for row in rows.values()):
        raise ValueError('TeX recorder listed no staged source inputs')
    return {'scope':'actual engine -recorder .fls; staged sources, generated auxiliary files, resolved TeX roots and system fonts',
            'recorder_sha256':raw_hash(fls),'inputs':list(rows.values()),'system_roots':sorted(set(map(str,system_roots)))}


def _check_output(target, expected_sha256):
    if target.exists() or target.is_symlink():
        if not expected_sha256 or not target.is_file() or raw_hash(target)!=expected_sha256:
            raise ValueError('An existing PDF requires its current expected_sha256 for conflict checking; choose a new output path')
        raise ValueError('Create-only PDF publication never overwrites an existing target, even when expected_sha256 matches; choose a new output path')
    if expected_sha256 is not None:
        raise ValueError('The expected PDF no longer exists; a new output path must not carry its old fingerprint')


def _paper_output(service, source, output):
    relative = source.relative_to(service.root)
    source_parts = tuple(p.casefold() for p in relative.parts)
    standard_source = source_parts[:3] == ('lean', 'blueprint', 'src')
    paper_print = (source.parent.parent / 'print' if source_parts[:2] == ('blueprint', 'papers')
                   and source_parts[-2] == 'src' and len(source_parts) >= 5 else None)
    if paper_print is not None:
        default = paper_print / source.with_suffix('.pdf').name
    elif standard_source:
        default = service.root / 'lean/blueprint/print' / source.with_suffix('.pdf').name
    else:
        default = source.with_suffix('.pdf')
    target = service._inside(output if output else default.relative_to(service.root))
    parts = tuple(p.casefold() for p in target.relative_to(service.root).parts)
    protected = {'fact_graph', 'global_memory', 'tasks', 'formal'}
    if (paper_print is not None and target.is_relative_to(paper_print) and target.suffix.lower() == '.pdf'
            and not any(p in protected for p in parts)):
        return target
    if parts[0] != 'lean':
        return service._writable(target)
    if (parts[:3] != ('lean', 'blueprint', 'print') or target.suffix.lower() != '.pdf'
            or any(p in protected for p in parts)):
        raise PermissionError('Lean paper outputs are restricted to lean/blueprint/print/**/*.pdf')
    return target


def build_paper(service, task_id, source, output=None, expected_sha256=None, labels=None):
    from .paper_publication import pdf_identity, publish_new_pdf
    task = service._store().get(task_id)
    if task['input']['kind'] != 'paper':
        raise ValueError('An explicitly created paper task is required')
    if digest(task['input']) != task['input_sha256']:
        raise ValueError('Paper task inputs changed after creation')
    path = service._inside(source)
    if path.suffix.lower() not in {'.tex', '.json'}:
        raise ValueError('Formal paper builds require a Blueprint TeX entry or manifest; Markdown is preview only')
    from pharos.blueprint.registry import is_paper_document
    if path.suffix.lower() == '.tex':
        from pharos.blueprint import register_document
        register_document(service.root, path, paper_task_id=task_id)
    document_role = 'paper' if is_paper_document(service.root, path) else 'reference_source'
    target = _paper_output(service, path, output)
    if target.suffix.lower() != '.pdf' or target == path:
        raise ValueError('PDF output must differ from the source')
    target.parent.mkdir(parents=True, exist_ok=True)
    store = service._store()
    # The staged inputs retain data-root-relative paths. Nesting the stage below
    # a paper's print directory would duplicate long paths in Win32 subprocess cwd.
    with (file_lock(store.path(task_id) / '.paper.lock'),
          file_lock(target.with_name(target.name + '.lock')),
          tempfile.TemporaryDirectory(prefix='.pharos-paper-', dir=store.directory) as workspace):
        _check_output(target, expected_sha256)
        with file_lock(service.root / '.blueprint.lock'):
            before = source_set(service.root, path)
        structure = check_structure(before)
        if structure['status'] != 'pass':
            raise ValueError('Blueprint structure is invalid: ' + '; '.join(map(str, structure['issues'])))
        requested = requirements(task['input'].get('paper_requirements'))
        statuses = proof_statuses(before['blueprint'], requested['level'], labels)
        compiled, web, staged, environment = _compile(
            service.root, path, {**before, 'proof_statuses': statuses}, Path(workspace))
        with file_lock(service.root / '.blueprint.lock'):
            after = source_set(service.root, path)
            if after['source_fingerprint'] != before['source_fingerprint']:
                raise ValueError('Source changed during compilation; no build was published')
            rules, rule_hash = policy()
            if any(raw_hash(ROOT/name)!=sha for name,sha in environment['presentation']['resources'].items()):
                raise ValueError('Paper presentation resources changed before freezing policy')
            policy_path = service.root / 'tasks/policies' / (rule_hash + '.json')
            policy_text = json.dumps(rules, ensure_ascii=False, indent=2) + '\n'
            if policy_path.exists() and policy_path.read_text(encoding='utf-8') != policy_text:
                raise ValueError('Stored paper policy differs from its fingerprint')
            if not policy_path.exists():
                atomic_text(policy_path, policy_text)
            web_files = [{'path': p.relative_to(web).as_posix(), 'sha256': raw_hash(p)}
                         for p in sorted(web.rglob('*')) if p.is_file()]
            projection = before['blueprint']['build_projection']
            record = {'schema_version': 4, 'task_id': task_id, 'status': 'compiled',
                      'document_role': document_role,
                      'task_input_sha256': task['input_sha256'],
                       'paper_requirements': requested, 'proof_statuses': statuses,
                      'formalization_inventory': dependency_inventory(service.root, after),
                      'publication':{'mode':'windows_native_create_only','file_identity':pdf_identity(compiled)},
                      'source': path.relative_to(service.root).as_posix(), 'format': 'blueprint',
                      'document_id': before['document_id'], 'document_revision': before['document_revision'],
                      'parser':before['blueprint']['parser'],
                      'pdf': target.relative_to(service.root).as_posix(), 'pdf_sha256': raw_hash(compiled),
                      'sources': after['files'], 'source_fingerprint': after['source_fingerprint'],
                      'policy_sha256': rule_hash, 'policy': policy_path.relative_to(service.root).as_posix(),
                      'structure': structure, 'projection': {k: v for k, v in projection.items() if k != 'projected_files'},
                      'projection_sha256': digest(projection), 'web_files': web_files,
                      'environment': environment, 'created_at': utc_now()}
            build_id = digest(record)
            record['build_id'] = build_id
            build_dir = store.path(task_id) / 'paper/builds' / build_id
            build_path = store.path(task_id) / 'paper/builds' / (build_id + '.json')
            _check_output(target, expected_sha256)
            if any(raw_hash(service.root / row['path']) != row['raw_sha256'] for row in after['files']):
                raise ValueError('Paper changed before publication')
            if build_dir.exists() or build_path.exists():
                raise ValueError('Build identity already exists; refusing to overwrite evidence')
            build_dir.mkdir(parents=True)
            shutil.copytree(web, build_dir / 'web')
            shutil.copytree(staged, build_dir / 'projection')
            originals = build_dir / 'sources'
            for row in after['files']:
                copy = originals / row['path']
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(service.root / row['path'], copy)
                if raw_hash(copy)!=row['raw_sha256']:
                    raise ValueError('Source changed while freezing evidence: '+row['path'])
            shutil.copyfile(compiled, build_dir / 'document.pdf')
            if raw_hash(build_dir/'document.pdf')!=record['pdf_sha256']:
                raise ValueError('PDF changed while freezing build evidence')
            with publish_new_pdf(compiled,target,expected_pdf_sha256=record['pdf_sha256'],
                    expected_identity=record['publication']['file_identity']):
                # The OS no-replace rename is the publication point. Both the
                # complete target object and directory stay guarded through its record.
                atomic_text(build_path, json.dumps(record, ensure_ascii=False, indent=2) + '\n')
                store.event(task_id, 'paper_built', {'build_id': build_id, 'status': 'compiled'})
    paths = [row['path'] for row in after['files'] if row['text_sha256'] is not None]
    paths += [record['policy'], build_path.relative_to(service.root).as_posix()]
    return {'output': str(target), 'scope': 'Blueprint web and PDF compilation only',
            'build_id': build_id, 'build_record': build_path.relative_to(service.root).as_posix(),
             'web': (build_dir / 'web').relative_to(service.root).as_posix(), 'proof_statuses': statuses,
            'structure': structure, 'policy_sha256': rule_hash,
            'review_materials': [{'path': p} for p in dict.fromkeys(paths)]}


def _report(service, review_id, paper_task, record, build_path, *, independent=True):
    review = service._store().get(review_id)
    if review['status'] != 'completed':
        raise ValueError('Paper review must be an actually completed task')
    service._fresh(review)
    result, provenance = review.get('result'), review.get('provenance')
    expected = digest({'result': result, 'provenance': provenance, 'status': 'completed'})
    if review.get('result_sha256') != expected:
        raise ValueError('Paper review result fingerprint is invalid')
    execution = review.get('execution') or {}
    if not execution.get('run_id') or not provenance or any(
            execution.get(k) != provenance.get(k) for k in ('run_id', 'harness')):
        raise ValueError('Paper review needs its actual execution provenance')
    authors = {paper_task.get('creator', {}).get('caller'),
               (paper_task.get('execution') or {}).get('run_id')}
    if execution['run_id'] in {'unknown', ''} or (independent and execution['run_id'] in authors):
        raise ValueError('Paper mathematical review must be independent of its authoring run')
    if execution.get('source') == 'host_tool':
        receipt = provenance.get('receipt') or {}
        if receipt.get('run_id') != execution['run_id'] or digest(receipt.get('output')) != digest(result):
            raise ValueError('Paper review needs the actual matching host result receipt')
    elif execution.get('source') != 'direct_api':
        raise ValueError('Unsupported paper review provenance')
    required = {row['path']: row['text_sha256'] for row in record['sources']
                if row['text_sha256'] is not None}
    for p in [record['policy'], build_path.relative_to(service.root).as_posix()]:
        required[p] = digest(service._inside(p).read_text(encoding='utf-8'))
    supplied = {str(Path(m['path']).as_posix()): m.get('sha256')
                for m in review['input'].get('materials', []) if m.get('path')}
    if any(supplied.get(p) != sha for p, sha in required.items()):
        raise ValueError('Paper review must freeze every built text source, policy and build record')
    if isinstance(result, dict) and isinstance(result.get('text'), str):
        result = json.loads(result['text'])
    report = result.get('paper_review') if isinstance(result, dict) else None
    if not isinstance(report, dict) or type(report.get('schema_version')) is not int or report['schema_version'] != 3:
        raise ValueError('A versioned paper_review report is required')
    for key in ('build_id', 'policy_sha256', 'source_fingerprint', 'document_revision', 'pdf_sha256'):
        if report.get(key) != record[key]:
            raise ValueError('Paper review does not bind the current ' + key)
    if (report.get('verdict') != 'pass' or report.get('issues') != [] or
            not isinstance(report.get('summary'), str) or not report['summary'].strip()):
        raise ValueError('Paper review has unresolved findings or lacks its actual scope')
    if not isinstance(report.get('checks'), dict) or not isinstance(report.get('nodes'), dict):
        raise ValueError('Paper review needs structured checks and node audits')
    return report


def _paper_task(service, task_id):
    store = service._store()
    task = store.get(task_id)
    if task['input']['kind'] != 'paper':
        raise ValueError('Paper delivery requires a paper task')
    if digest(task['input']) != task['input_sha256']:
        raise ValueError('Paper task inputs changed after creation')
    return store, task


def _paper_record(directory, identifier, field, *, ignored=()):
    if not isinstance(identifier, str) or not re.fullmatch(r'[a-f0-9]{64}', identifier):
        raise ValueError('Invalid paper ' + field)
    path = directory / (identifier + '.json')
    row = json.loads(path.read_bytes())
    if (not isinstance(row, dict) or row.get(field) != identifier
            or digest({key: value for key, value in row.items() if key != field and key not in ignored}) != identifier):
        raise ValueError('Stored paper record was changed: ' + field)
    return path, row


def _paper_build_record(directory, task, build_id):
    path, record = _paper_record(directory / 'builds', build_id, 'build_id')
    if (record.get('task_id') != task['task_id'] or record.get('task_input_sha256') != task['input_sha256']
            or record.get('schema_version') != 4 or record.get('format') != 'blueprint'
            or record.get('publication', {}).get('mode') != 'windows_native_create_only'):
        raise ValueError('Paper record requires a protected Blueprint build for this task')
    return path, record


def _paper_acceptance(directory, task, acceptance_id):
    _, acceptance = _paper_record(directory / 'acceptances', acceptance_id, 'acceptance_id', ignored=('accepted_at',))
    build_path, record = _paper_build_record(directory, task, acceptance['build_id'])
    keys = ('task_input_sha256', 'source_fingerprint', 'document_revision', 'policy_sha256', 'pdf_sha256')
    if (acceptance.get('status') != 'accepted' or acceptance.get('schema_version') != 4
            or any(acceptance.get(k) != record.get(k) for k in keys)):
        raise ValueError('Stored acceptance does not bind this frozen paper build')
    return acceptance, build_path, record


def _latest_record(directory, time_field):
    try:
        entries = list(directory.iterdir())
    except FileNotFoundError:
        return None
    rows = []
    for path in entries:
        if path.suffix == '.json':
            row = json.loads(path.read_bytes())
            rows.append((row[time_field], path.stem))
    return max(rows, default=(None, None))[1]


def _output_root(service):
    return Path(service.config.get('output_root') or service.root / 'output')


def paper_task_status(service, task, *, acceptance_id=None, verify=True):
    """Read the recorded acceptance independently of the author task's execution."""
    from .paper_publication import paper_delivery_status

    directory = service._store().path(task['task_id']) / 'paper'
    state = {'execution_status': task['status']}
    latest = None
    try:
        latest = _latest_record(directory / 'builds', 'created_at')
        if latest is not None:
            _paper_build_record(directory, task, latest)
        state['latest_build_id'] = latest
    except (OSError, ValueError, TypeError, KeyError) as error:
        state['latest_build_error'] = str(error)
    try:
        selected = acceptance_id or _latest_record(directory / 'acceptances', 'accepted_at')
        if selected is None:
            return {**state, 'acceptance': {'status': 'not_accepted'}, 'delivery': {'status': 'not_accepted'}}
        acceptance, _, record = _paper_acceptance(directory, task, selected)
    except (OSError, ValueError, TypeError, KeyError) as error:
        return {**state, 'acceptance': {'status': 'unavailable', 'reason': str(error)},
                'delivery': {'status': 'unavailable'}}
    state['acceptance'] = {key: acceptance[key] for key in (
        'status', 'acceptance_id', 'build_id', 'accepted_at', 'policy_sha256', 'document_revision', 'scope')}
    state['latest_build_accepted'] = latest == record['build_id'] if 'latest_build_id' in state else None
    if verify:
        try:
            match = all(raw_hash(service._inside(row['path'])) == row['raw_sha256'] for row in record['sources'])
            state['active_source_files'] = 'match' if match else 'changed'
        except (OSError, ValueError):
            state['active_source_files'] = 'unavailable'
        try:
            state['acceptance']['current_policy'] = policy()[1] == record['policy_sha256']
        except (OSError, ValueError):
            state['acceptance']['current_policy'] = None
    state['delivery'] = paper_delivery_status(_output_root(service), record, verify=verify)
    return state


def resume_paper_delivery(service, task_id, acceptance_id):
    """Republish only an already accepted snapshot, independent of later drafts."""
    from .paper_publication import deliver_paper, paper_delivery_status

    store, task = _paper_task(service, task_id)
    with file_lock(store.path(task_id) / '.paper.lock'):
        acceptance, build_path, record = _paper_acceptance(store.path(task_id) / 'paper', task, acceptance_id)
        output_root = _output_root(service)
        state = paper_delivery_status(output_root, record, verify=True)
        if state['status'] == 'delivered':
            return {**acceptance, 'delivery': {key: state[key] for key in ('html', 'pdf')}}
        if state['status'] != 'missing':
            raise ValueError('Cannot restore paper delivery: ' + state.get('reason', state['status']))
        frozen_policy = json.loads(service._inside(record['policy']).read_bytes())
        if digest(frozen_policy) != record['policy_sha256']:
            raise ValueError('Frozen paper policy differs from the accepted build')
        build_dir = build_path.with_suffix('')
        for row in record['sources']:
            if raw_hash(build_dir / 'sources' / row['path']) != row['raw_sha256']:
                raise ValueError('Frozen build source changed: ' + row['path'])
        return {**acceptance, 'delivery': deliver_paper(output_root, build_dir, record)}


def accept_paper(service, task_id, build_id, review_task_id, pdf_review_task_id=None):
    from .paper_publication import guard_pdf, verify_pdf_links, deliver_paper
    store, task = _paper_task(service, task_id)
    with file_lock(store.path(task_id) / '.paper.lock'):
        build_path, record = _paper_build_record(store.path(task_id) / 'paper', task, build_id)
        target = service._inside(record['pdf'])
        with (file_lock(target.with_name(target.name + '.lock')), file_lock(service.root / '.blueprint.lock'),
              guard_pdf(target,record['pdf_sha256'],record['publication']['file_identity']), ExitStack() as evidence_guard):
            current = source_set(service.root, service._inside(record['source']))
            if current['source_fingerprint'] != record['source_fingerprint']:
                raise ValueError('Paper sources changed; build and review the new version')
            if policy()[1] != record['policy_sha256'] or raw_hash(target) != record['pdf_sha256']:
                raise ValueError('Paper policy or PDF changed; current acceptance is unavailable')
            frozen_policy = json.loads(service._inside(record['policy']).read_text(encoding='utf-8'))
            if digest(frozen_policy) != record['policy_sha256']:
                raise ValueError('Frozen paper policy differs from its build fingerprint')
            structure = check_structure(current)
            if structure['status'] != 'pass':
                raise ValueError('Paper structure is incomplete: ' + '; '.join(map(str, structure['issues'])))
            build_dir = build_path.with_suffix('')
            current_web = [{'path': p.relative_to(build_dir / 'web').as_posix(), 'sha256': raw_hash(p)}
                           for p in sorted((build_dir / 'web').rglob('*')) if p.is_file()]
            if current_web != record['web_files']:
                raise ValueError('Frozen Blueprint HTML or dependency graph changed')
            if digest(current['blueprint']['build_projection']) != record['projection_sha256']:
                raise ValueError('Blueprint build projection changed')
            if raw_hash(build_dir / 'document.pdf') != record['pdf_sha256']:
                raise ValueError('Frozen build PDF changed')
            for row in record['sources']:
                if raw_hash(build_dir / 'sources' / row['path']) != row['raw_sha256']:
                    raise ValueError('Frozen build source changed: ' + row['path'])
            math = _report(service, review_task_id, task, record, build_path)
            for check in ('mathematics', 'structure', 'references'):
                if math.get('checks', {}).get(check) is not True:
                    raise ValueError('Paper reviewer did not pass ' + check)
            written_route = math.get('written_proof_route')
            if (not isinstance(written_route, dict) or written_route.get('passed') is not True
                    or not isinstance(written_route.get('summary'), str)
                    or not written_route['summary'].strip()):
                raise ValueError('Paper reviewer must pass and explain the written proof route')
            audited = math['nodes']
            expected_nodes = {n['node_id'] for n in structure['nodes']}
            if set(audited) != expected_nodes:
                raise ValueError('Reviewer must audit exactly the built Blueprint nodes')
            for node_id in expected_nodes:
                row = audited[node_id]
                if (not isinstance(row, dict) or row.get('passed') is not True
                        or not isinstance(row.get('scope'), str) or not row['scope'].strip()):
                    raise ValueError('Reviewer must audit each node and its actual scope: ' + node_id)
            claim = math.get('formalization')
            claim = claim.get('manuscript_claim') if isinstance(claim, dict) else None
            levels = {requirements(task['input'].get('paper_requirements'))['level'],
                      claim.get('level') if isinstance(claim, dict) else None}
            positive_labels = any(value != 'unverified' for value in record.get('proof_statuses', {}).values())
            if levels & {'statements', 'proof_route'} or positive_labels:
                from pharos.integrations import lean_environment
                lean_root = service.root / 'lean'
                project = lean_environment.configured_project(service.config) or lean_root
                acquired = evidence_guard.enter_context(lean_environment.project_lock(project, source_root=lean_root))
                if not acquired:
                    raise ValueError('Lean sources are busy; retry paper acceptance with Lean evidence')
            formalization = validate_formalization(service.root, task, record, math,
                store.get(review_task_id)['input']['materials'], current, project_locks=evidence_guard)
            visual = math if not pdf_review_task_id or pdf_review_task_id == review_task_id else _report(
                service, pdf_review_task_id, task, record, build_path, independent=False)
            if visual.get('checks', {}).get('pdf') is not True:
                raise ValueError('Actual PDF review is incomplete')
            try:
                from pypdf import PdfReader
            except ImportError as exc:
                raise ValueError('Formal PDF acceptance needs the optional paper dependency pypdf') from exc
            pdf_reader = PdfReader(target)
            verify_pdf_links(pdf_reader)
            pages = len(pdf_reader.pages)
            checked = visual.get('checked_pages')
            if (not isinstance(checked, list) or any(type(p) is not int for p in checked)
                    or sorted(checked) != list(range(1, pages + 1))):
                raise ValueError('PDF review must cover every actual page exactly once')
            if (any(raw_hash(service.root / row['path']) != row['raw_sha256'] for row in record['sources'])
                    or raw_hash(target) != record['pdf_sha256']):
                raise ValueError('Paper changed during acceptance')
            accepted = {'schema_version': 4, 'status': 'accepted', 'build_id': build_id,
                        'task_input_sha256': task['input_sha256'], 'formalization': formalization,
                        'source_fingerprint': record['source_fingerprint'],
                        'document_revision': record['document_revision'],
                        'policy_sha256': record['policy_sha256'], 'pdf_sha256': record['pdf_sha256'],
                        'review_task_id': review_task_id,
                        'pdf_review_task_id': pdf_review_task_id or review_task_id, 'pages': pages,
                        'scope': formalization['scope'] + '; host-forwarded or direct-API review, not cryptographic host identity'}
            acceptance_id = digest(accepted)
            accepted.update(acceptance_id=acceptance_id, accepted_at=utc_now())
            acceptance_path = store.path(task_id) / 'paper/acceptances' / (acceptance_id + '.json')
            if acceptance_path.exists():
                previous = json.loads(acceptance_path.read_text(encoding='utf-8'))
                if {k: v for k, v in previous.items() if k != 'accepted_at'} != {
                        k: v for k, v in accepted.items() if k != 'accepted_at'}:
                    raise ValueError('Stored acceptance record was changed')
                accepted = previous
            else:
                atomic_text(acceptance_path, json.dumps(accepted, ensure_ascii=False, indent=2) + '\n')
                store.event(task_id, 'paper_accepted', accepted)
            delivery = deliver_paper(_output_root(service), build_dir, record)
    return {**accepted, 'delivery': delivery}

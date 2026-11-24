"""Stable document registration and standalone research drafts."""
from __future__ import annotations
import hashlib
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from .document import _DERIVED, _manifest, _path, parse_document as _parse_document, BlueprintTimeout


_ENTRY_FIELDS = ('entry', 'web_entry', 'print_entry')
_PROTECTED = {'fact_graph', 'global_memory', 'tasks', 'formal'}
_PAPER_INPUT = 'paper_editable_input'


@contextmanager
def _deadline_lock(path, deadline):
    from pharos.platform import file_lock
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise BlueprintTimeout('node_lock_wait', 'Timed out waiting to create the Blueprint node')
        with file_lock(path, blocking=False) as acquired:
            if acquired:
                yield
                return
        time.sleep(min(0.05, max(0, deadline - time.monotonic())) if deadline is not None else 0.05)


def register_document(root, entry, *, paper_task_id=None):
    """Persist an ID once, next to the source; concurrent registration is serialized."""
    from pharos.platform import file_lock
    from pharos.core._util import atomic_text
    root = Path(root).resolve()
    entry = _path(root, entry)
    if not entry.is_file():
        raise ValueError('Blueprint source entry does not exist')
    manifest_path = entry.with_suffix(entry.suffix + '.blueprint.json')
    check_document_write_path(root, manifest_path)
    with file_lock(root / '.blueprint.lock'):
        if manifest_path.exists():
            return json.loads(manifest_path.read_text(encoding='utf-8'))
        directory = entry.parent
        def relative(p):
            return p.relative_to(root).as_posix()
        web = directory / 'web.tex'
        printing = directory / 'print.tex'
        data = {'schema_version': 1, 'document_id': str(uuid4()),
                'entry': relative(entry), 'web_entry': relative(web if web.is_file() else entry),
                'print_entry': relative(printing if printing.is_file() else entry),
                'primary_proofs': {}, 'fact_bindings': {}}
        if paper_task_id is not None:
            data['paper_task_id'] = paper_task_id
        inputs = _declared_paths(root, data, _ENTRY_FIELDS)
        legacy_ids = legacy_paper_ids(root)
        if is_paper_document(root, manifest_path, manifest=data, legacy_ids=legacy_ids):
            local = (path for path in inputs if path.is_relative_to(directory))
            check_paper_source_paths(root, manifest_path, local, discover=True)
        else:
            ownership = {}
            check_research_source_paths(root, inputs, legacy_ids=legacy_ids, ownership=ownership)
            # A malformed working draft can still be registered for repair.
            # Successful native discovery must not enroll paper inputs.
            try:
                snapshot = _parse_document(root, data, _resolve_cross=False)
            except (OSError, RuntimeError, ValueError):
                pass
            else:
                check_research_source_paths(root, (item['path'] for item in snapshot['files']),
                                            legacy_ids=legacy_ids, ownership=ownership)
        atomic_text(manifest_path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')
        return data


def check_document_write_path(root, path):
    relative = _path(root, path).relative_to(root)
    if any(part.casefold() in _PROTECTED for part in relative.parts):
        raise PermissionError('Blueprint cannot write into the knowledge, task or evidence stores')


def check_ordinary_blueprint_write(root, path, text):
    """Keep ordinary writes from replacing or fabricating an active registration."""
    if path.suffix.casefold() == '.tex':
        check_research_source_paths(root, [path])
        return
    if path.suffix.casefold() != '.json':
        return
    for candidate in (text, path.read_text(encoding='utf-8-sig') if path.is_file() else ''):
        try:
            data = json.loads(candidate.removeprefix('\ufeff'))
            if not isinstance(data, dict) or _DERIVED.intersection(data):
                continue
            _manifest(root, data)
        except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError):
            continue
        raise PermissionError('Use the dedicated Blueprint tools to register or change a manifest')

def _request_ownership(root):
    from pharos.request import CURRENT
    context = CURRENT.get()
    if isinstance(context, dict) and 'readonly_evidence_cache' in context:
        return context.setdefault('blueprint_ownership', {}).setdefault(Path(root).resolve(), {})
    return {}


def _legacy_papers(root):
    """Identify recorded manuscripts without enrolling research-source builds."""
    from pharos.tasks import digest

    cache = _request_ownership(root)
    if 'legacy' in cache:
        return cache['legacy']
    ids, sources = set(), set()
    for path in (Path(root) / 'tasks').glob('*/paper/builds/*.json'):
        task_id = path.parents[2].name
        try:
            record = json.loads(path.read_bytes())
            if (record.get('document_role', 'paper') == 'paper' and record.get('task_id') == task_id
                    and record.get('format') == 'blueprint' and record.get('build_id') == path.stem
                    and digest({k: v for k, v in record.items() if k != 'build_id'}) == path.stem):
                ids.add(record['document_id'])
                if isinstance(record.get('source'), str):
                    sources.add(record['source'])
        except (AttributeError, OSError, ValueError, KeyError, TypeError):
            continue
    cache['legacy'] = (ids, sources)
    return cache['legacy']


def legacy_paper_ids(root):
    return _legacy_papers(root)[0]


def is_paper_document(root, document, *, manifest=None, legacy_ids=None):
    """Identify a manuscript by its location, first registration, or old build."""
    root = Path(root).resolve()
    path = _path(root, document)
    if _paper_directory(root, path):
        return True
    if manifest is None:
        if path.suffix.casefold() != '.json':
            path = path.with_suffix(path.suffix + '.blueprint.json')
        try:
            manifest = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return False
    if not isinstance(manifest, dict):
        return False
    if manifest.get('paper_task_id'):
        return True
    return manifest.get('document_id') in (legacy_paper_ids(root) if legacy_ids is None else legacy_ids)


def _paper_directory(root, path):
    parts = tuple(part.casefold() for part in path.relative_to(root).parts)
    return parts[:2] == ('blueprint', 'papers') or parts[:3] == ('lean', 'blueprint', 'src')


def _declared_paths(root, manifest, fields, *, strict=True):
    paths = set()
    for name in fields:
        values = [manifest[name]] if name in _ENTRY_FIELDS else manifest.get(name, [])
        if not isinstance(values, list):
            continue
        for value in values:
            if isinstance(value, str) and value.strip():
                try:
                    paths.add(_path(root, value))
                except (OSError, ValueError):
                    if strict:
                        raise
    return paths


def _registered_documents(root, legacy_sources, local=None, nearby=None, *, discover=False):
    """Find active manifests, including older registrations outside Blueprint."""
    ignored = _PROTECTED | {'.git', '.lake', '.source-registry', '__pycache__'}
    candidates = []
    if nearby is None:
        for base, directories, files in os.walk(root):
            parent = Path(base)
            directories[:] = [name for name in directories if name.casefold() not in ignored
                              and not name.casefold().startswith('.pharos-paper-')
                              and (parent / name).resolve() == parent / name]
            candidates.extend(parent / name for name in files if name.casefold().endswith('.blueprint.json') or
                              ((discover or parent == local) and name.casefold().endswith('.json')))
        candidates.extend(legacy_sources)
    else:
        for parent in nearby:
            candidates.extend(path for path in parent.glob('*') if path.suffix.casefold() == '.json')
    seen = set()
    for candidate in candidates:
        try:
            manifest, path, _ = _manifest(root, candidate)
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            continue
        if path in seen:
            continue
        seen.add(path)
        yield path, manifest


def _paper_source_owners_at(root, directory, legacy_ids, ownership):
    if directory in ownership:
        return ownership[directory]
    owners = {}
    for path, manifest in _registered_documents(root, (), nearby=(directory,)):
        if path.parent != directory or not is_paper_document(root, path, manifest=manifest, legacy_ids=legacy_ids):
            continue
        fields = (*_ENTRY_FIELDS, 'editable_sources')
        for source in _declared_paths(root, manifest, fields, strict=False):
            if source.suffix.casefold() == '.tex' and source.is_relative_to(path.parent):
                owners[source] = path
    ownership[directory] = owners
    return owners


def _research_conflicts(root, sources, *, legacy_ids=None, ownership=None):
    root = Path(root).resolve()
    tex_sources = sorted({path for source in sources if (path := _path(root, source)).suffix.casefold() == '.tex'})
    if not tex_sources:
        return []
    legacy_ids = legacy_paper_ids(root) if legacy_ids is None else legacy_ids
    ownership = _request_ownership(root).setdefault('sources', {}) if ownership is None else ownership
    conflicts = []
    for source in tex_sources:
        # A paper can only edit sources below its manifest's physical directory,
        # so ancestors suffice even for manuscripts with older JSON names.
        owner = None
        for parent in source.parents:
            if not parent.is_relative_to(root):
                break
            owner = _paper_source_owners_at(root, parent, legacy_ids, ownership).get(source)
            if owner is not None:
                break
        if owner is not None or _paper_directory(root, source):
            conflicts.append({'code': _PAPER_INPUT, 'path': source.relative_to(root).as_posix(),
                              **({'owner': owner.relative_to(root).as_posix()} if owner else {})})
    return conflicts


def check_research_source_paths(root, sources, *, legacy_ids=None, ownership=None):
    conflicts = _research_conflicts(root, sources, legacy_ids=legacy_ids, ownership=ownership)
    if conflicts:
        paths = ', '.join(item['path'] for item in conflicts)
        raise PermissionError(f'Research Blueprint cannot use editable paper TeX: {paths}')


def frozen_snapshot_sha(root, path):
    """Recognize the existing content-addressed Blueprint source snapshot store."""
    relative = _path(root, path).relative_to(root)
    parts = tuple(part.casefold() for part in relative.parts)
    if len(parts) != 4 or parts[:3] != ('formal', 'blueprint', 'snapshots'):
        return None
    sha = relative.name
    return sha if len(sha) == 64 and all(c in '0123456789abcdef' for c in sha) else None


def check_frozen_snapshot(path, sha):
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
        raise ValueError(f'Frozen Blueprint source snapshot is missing or changed: {sha}')


def _rejected_snapshot(manifest, problems):
    # No node, source hash, revision or TeX projection may derive from the paper.
    return {'document_id': manifest['document_id'], 'document_revision': None, 'files': [],
            'nodes': [], 'manifest': manifest, 'problems': problems, 'unresolved': [], 'source_origins': {},
            'build_projection': {'web_entry': manifest['web_entry'], 'print_entry': manifest['print_entry'],
                                 'projected_files': {}, 'primary_proof_ids': {}}}


def parse_document(root, manifest_or_entry, *, deadline=None, _resolve_cross=True):
    """Read a native snapshot subject to active paper/research source ownership."""
    root = Path(root).resolve()
    manifest, manifest_path, _ = _manifest(root, manifest_or_entry)
    legacy_ids = legacy_paper_ids(root)
    document_path = manifest_path or _path(root, manifest['entry'])
    paper = is_paper_document(root, document_path, manifest=manifest, legacy_ids=legacy_ids)
    if not paper:
        ownership = _request_ownership(root).setdefault('sources', {})
        declared = _declared_paths(root, manifest, (*_ENTRY_FIELDS, 'editable_sources', 'supplementary_inputs'))
        conflicts = _research_conflicts(root, declared, legacy_ids=legacy_ids, ownership=ownership)
        if conflicts:
            return _rejected_snapshot(manifest, conflicts)
    snapshots = {source: sha for source in _declared_paths(root, manifest, ('supplementary_inputs',))
                 if (sha := frozen_snapshot_sha(root, source)) is not None}
    for source, sha in snapshots.items():
        check_frozen_snapshot(source, sha)
    snapshot = _parse_document(root, manifest_or_entry, deadline=deadline, _resolve_cross=_resolve_cross)
    if not paper:
        conflicts = _research_conflicts(root, (item['path'] for item in snapshot['files']),
                                        legacy_ids=legacy_ids, ownership=ownership)
        if conflicts:
            return _rejected_snapshot(manifest, conflicts)
    for item in snapshot['files']:
        sha = snapshots.get(_path(root, item['path']))
        if sha is not None and item['sha256'] != sha:
            raise ValueError(f'Frozen Blueprint source snapshot changed during parsing: {sha}')
    return snapshot


def check_paper_source_paths(root, manifest_path, sources, *, discover=False):
    """Restrict paper writes to owned local paths, including across directories."""
    root = Path(root).resolve()
    manifest_path = _path(root, manifest_path)
    sources = {_path(root, source) for source in sources}
    directory = manifest_path.parent
    if any(not source.is_relative_to(directory) for source in sources):
        raise PermissionError('External paper inputs are read-only')
    if not sources:
        return
    nearby = None
    if not discover and _paper_directory(root, manifest_path):
        # Reserved manuscript directories cannot be active inputs of research
        # documents. Only neighboring or nested owners can contest an edit.
        nearby = {parent for source in sources for parent in source.parents
                  if parent.is_relative_to(directory)}
    ids, legacy_sources = _legacy_papers(root) if nearby is None else (set(), set())
    for other, declared in _registered_documents(root, legacy_sources, local=directory, nearby=nearby, discover=discover):
        if other == manifest_path:
            continue
        if other.parent != directory and other.parent.is_relative_to(directory) and any(
                source.is_relative_to(other.parent) for source in sources):
            raise PermissionError('Another Blueprint document owns this source directory')
        if other.parent != directory and is_paper_document(root, other, manifest=declared, legacy_ids=ids):
            continue
        inputs = _declared_paths(root, declared, (*_ENTRY_FIELDS, 'editable_sources', 'supplementary_inputs'), strict=False)
        # Ordinary edits preserve ownership. A new claim may also take a path
        # implicitly discovered by a research draft in a different directory.
        if not sources & inputs and (discover or other.parent == directory):
            try:
                snapshot = _parse_document(root, other, _resolve_cross=False)
            except (OSError, TimeoutError, RuntimeError, ValueError):
                # A previous successful read remains a dependency witness if
                # another draft is currently malformed. Its edits stay repairable.
                registry = root / 'blueprint' / '.source-registry' / (declared['document_id'] + '.json')
                try:
                    saved = json.loads(registry.read_bytes())
                    if (saved.get('document_id') == declared['document_id'] and
                            saved.get('manifest') == other.relative_to(root).as_posix()):
                        inputs.update(_path(root, name) for name in saved.get('paths', []))
                except (AttributeError, OSError, TypeError, ValueError):
                    pass
            else:
                inputs.update(_path(root, item['path']) for item in snapshot['files'])
        if sources & inputs:
            raise PermissionError('Shared Blueprint source is read-only for the paper: ' +
                                  other.relative_to(root).as_posix())


def create_research_document(root, lean_name, *, deadline=None, paper_task_id=None):
    """Create a standalone editable research node without requiring a fact or task."""
    from pharos.platform import file_lock
    from pharos.core._util import atomic_text
    root = Path(root).resolve()
    if (not isinstance(lean_name, str) or not lean_name.strip() or
            any(c in lean_name for c in '\\{}%#$&^~,\r\n')):
        raise ValueError('Invalid Lean declaration name for TeX source')
    lean_name = lean_name.strip()
    ident = str(uuid4())
    directory = (root / 'blueprint' / 'research' / ident if paper_task_id is None else
                 root / 'blueprint' / 'papers' / paper_task_id / ident / 'src')
    relative = directory.relative_to(root).as_posix()
    # A unique directory and one lock prevent a half-published registration.
    # The manifest is written last and is the registration point.
    manifest = {'schema_version': 1, 'document_id': ident,
        'entry': relative + '/content.tex', 'web_entry': relative + '/web.tex',
        'print_entry': relative + '/print.tex', 'fact_bindings': {}, 'primary_proofs': {},
        'editable_sources': [relative + '/' + name for name in ('content.tex', 'web.tex', 'print.tex', 'common.tex')]}
    if paper_task_id is not None:
        manifest['paper_task_id'] = paper_task_id
    common = r'\newtheorem{declaration}{Declaration}' + '\n'
    body = (r'\begin{declaration}\label{lean:result}\lean{' + lean_name + '}\n'
            + 'The mathematical description has not yet been supplied.\n'
            + r'\end{declaration}' + '\n')
    prefix = (r'\documentclass{article}' + '\n' + r'\usepackage{amsthm,amsmath}' + '\n')
    web = (prefix + r'\usepackage[thms=definition+lemma+proposition+theorem+corollary+declaration]{blueprint}'
           + '\n' + r'\input{common.tex}' + '\n' + r'\begin{document}' + '\n'
           + r'\input{content.tex}' + '\n' + r'\end{document}' + '\n')
    printing = (prefix + r'\newcommand{\lean}[1]{}' + '\n' + r'\input{common.tex}' + '\n'
                + r'\begin{document}' + '\n' + r'\input{content.tex}' + '\n'
                + r'\end{document}' + '\n')
    sources = {'common.tex': common, 'content.tex': body, 'web.tex': web, 'print.tex': printing}
    if paper_task_id is not None:
        style = Path(__file__).resolve().parents[2] / 'agents/resources/default-style'
        try:
            sources['print.tex'] = (style / 'print.tex').read_text(encoding='utf-8').replace(
                r'\input{macros/common.tex}', r'\input{common.tex}')
            sources['macros/print.tex'] = (style / 'macros/print.tex').read_text(encoding='utf-8')
        except FileNotFoundError as exc:
            raise ValueError('Creating a paper draft requires the default Pharos paper style') from exc
        manifest['editable_sources'].append(relative + '/macros/print.tex')
    with _deadline_lock(root / '.blueprint.lock', deadline):
        if directory.exists():
            raise ValueError('Research document UUID collision')
        directory.mkdir(parents=True)
        for name, text in sources.items():
            if deadline is not None and time.monotonic() >= deadline:
                raise BlueprintTimeout('node_creation', 'Timed out creating the Blueprint node')
            atomic_text(directory / name, text)
        if deadline is not None and time.monotonic() >= deadline:
            raise BlueprintTimeout('node_creation', 'Timed out creating the Blueprint node')
        atomic_text(directory / 'content.tex.blueprint.json', json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    return {'manifest_path': relative + '/content.tex.blueprint.json', 'document_id': ident,
            'entry': manifest['entry'], 'label': 'lean:result'}

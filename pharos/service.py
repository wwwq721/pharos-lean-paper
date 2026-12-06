"""Common application service for HTTP, MCP and host-native research agents."""
from __future__ import annotations

import inspect
import hashlib
import json
import os
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Optional, get_type_hints

from pydantic import ConfigDict, create_model

from pharos.components import Components, PDF_COMPONENTS
from pharos.core._util import atomic_text, bound_file_page, page_size, stream_fingerprint, utc_now, utf8_text
from pharos.gateway import server as tools
from pharos.gateway.roles import tools_for
from pharos.materials import TaskMaterials
from pharos.maintenance import DataAccess
from pharos.request import CURRENT, ReviewPending
from pharos.release_runtime import startup_release
from pharos.tasks import TaskStore, digest, paper_requirements as validate_paper_requirements

API_VERSION = '2'
INLINE_FILE_BYTES = 1 << 20


def _argument_model(name, function):
    hints = get_type_hints(function)
    fields = {}
    for key, parameter in inspect.signature(function).parameters.items():
        if key == 'self':
            continue
        fields[key] = (hints.get(key, Any), ... if parameter.default is inspect.Parameter.empty else parameter.default)
    return create_model(name + 'Arguments', __config__=ConfigDict(strict=True, extra='forbid'), **fields)


def _schema(name, function):
    schema = _argument_model(name, function).model_json_schema()
    definition = {'type': 'function', 'name': name, 'strict': False,
                  'description': (inspect.getdoc(function) or name),
                  'parameters': schema}
    if name in tools._TOOL_ANNOTATIONS:
        definition['annotations'] = tools._TOOL_ANNOTATIONS[name]
    return definition


class ResearchService:
    def __init__(self, root: Path, config: dict | None = None):
        # Keep the configured namespace even while its directory is missing or
        # occupied by a foreign junction. The gate lives beside this name.
        self.root = Path(os.path.abspath(root))
        self.config = config or {}
        self.access = DataAccess(self.root)
        self._materials = None
        self.components = Components()
        self.program_release = startup_release()
        self._threads = {}
        self._schemas = {}
        self._models = {}
        self._lock = threading.Lock()
        self._extra = {name: getattr(self, name) for name in (
            'file_read', 'file_write', 'blueprint_source_write', 'blueprint_sources_configure', 'blueprint_document_create',
            'blueprint_document_get', 'blueprint_check', 'blueprint_bind_fact',
            'task_create', 'task_get', 'task_list', 'task_start', 'task_result', 'task_message',
            'task_cancel', 'task_continue', 'review_complete', 'paper_build', 'paper_accept', 'paper_deliver')}
        self._extra['task_resolve'] = self.task_resolve

    @property
    def materials(self):
        # Constructors that consult storage run only inside an admitted call.
        if self._materials is None:
            self._materials = TaskMaterials(self.root)
        return self._materials

    def capabilities(self):
        api = self.config.get('model_api', {})
        configured = bool(api.get('model') and api.get('base_url') and
                          os.environ.get(api.get('api_key_env', 'OPENAI_API_KEY')))
        return {'api_version': API_VERSION, 'program_release': self.program_release, 'executors': {
            'host_agent': {'available': True, 'dispatch': 'calling conversation uses its host tools',
                           'receipt_assurance': 'host_forwarded; no cryptographic host authentication'},
            'model_api': {**self.components.status['model_api'], 'configured': configured,
                          'available': self.components.available('model_api') and configured,
                          'protocol': api.get('protocol'), 'model': api.get('model')}},
            'components': self.components.status,
            'paper_formats': ['.tex', '.json'] if self.components.supports('paper_build') else [],
            'data_root': str(self.root),
            'paths': {name: str(self.root / name) for name in
                      ('fact_graph', 'formal', 'lean', 'global_memory', 'tasks', 'blueprint')},
            'paper_trigger': 'explicit user task',
            'legacy_cli_backend': False, 'registration_required': False}

    def describe_tools(self, role='researcher'):
        if role in self._schemas:
            return self._schemas[role]
        base = tools_for(role)
        reads = {'file_read', 'task_get', 'task_list'}
        extra = reads if role in {'reader', 'verifier'} else set(self._extra)
        if role not in {'researcher', 'worker', 'main', 'all', 'reader', 'verifier'}:
            return []
        # This is the role contract, not a cached machine-capability verdict.
        # Actual dependencies and exact parser versions are checked when used.
        result = [_schema(name, tools._TOOLS[name]) for name in base] + [
            _schema(name, self._extra[name]) for name in sorted(extra)]
        for definition in result:
            self.components.describe(definition)
        self._schemas[role] = result
        return result

    def call(self, name, arguments, *, author='unknown', role='researcher', caller='unknown'):
        with self.access.request():
            return self._call(name, arguments, author=author, role=role, caller=caller)

    def _call(self, name, arguments, *, author, role, caller):
        if name not in {t['name'] for t in self.describe_tools(role)}:
            raise PermissionError('Tool is not available to this role: ' + name)
        if not isinstance(arguments, dict):
            raise ValueError('Tool arguments must be an object')
        arguments = dict(arguments)
        function = self._extra.get(name) or tools._TOOLS[name]
        if name not in self._models:
            self._models[name] = _argument_model(name, function)
        arguments = self._models[name].model_validate(arguments).model_dump()
        context = {'data_root': self.root, 'author': author, 'role': role,
                   'caller': caller, 'seen': set(), 'config': self.config,
                   'reviewer': lambda s, p: self._review(name, arguments, s, p)}
        if name in {'fact_search', 'fact_get', 'relation_list', 'relation_get', 'fact_evidence'}:
            context['readonly_evidence_cache'] = {}
        result = self._invoke(name, arguments, context)
        if name == 'fact_get' and 'usage' in (arguments.get('fields') or ()) and 'error' not in result:
            target = result.pop('_usage_target', result)
            result['usage'] = self._usage(arguments, target)
        return result

    def _usage(self, arguments, result):
        """Derive explicit references without turning search or reviews into usage."""
        from pharos.core import FactGraph
        from pharos.core.fact_files import AmbiguousLegacyFact
        from pharos.knowledge.task_inputs import scan_inputs

        fact_ids = set(result.get('fact_ids', []))
        if arguments.get('fact_id'):
            fact_ids.add(arguments['fact_id'])
        graph = FactGraph(self.root)
        facts, unavailable = [], []
        for fact_id in graph.list() if fact_ids else ():
            try:
                predecessors = graph.predecessors(fact_id)
            except AmbiguousLegacyFact as exc:
                unavailable.append({'fact_id': fact_id, 'reason': str(exc)})
                continue
            for predecessor in sorted(fact_ids.intersection(predecessors)):
                facts.append({'fact_id': fact_id, 'references': {'fact_id': predecessor},
                              'relation': 'declared_predecessor'})
        module = arguments.get('module') or result.get('node', {}).get('module')
        name = arguments.get('name') or result.get('node', {}).get('name')
        revision = arguments.get('revision') or result.get('node', {}).get('revision')
        tasks = {}
        for frozen in scan_inputs(self.root, fact_ids, unavailable, module=module, name=name,
                                  revision=revision, graph_id=arguments.get('graph_id')):
            task = frozen.task
            group = tasks.setdefault(task['task_id'], {'task_id': task['task_id'], 'kind': task['input'].get('kind'),
                'status': task['status'], 'relation': 'input_reference', 'references': []})
            group['references'].extend(frozen.references)
        usage = {'scope': 'explicit_inputs_and_declared_predecessors', 'facts': facts, 'tasks': list(tasks.values())}
        if unavailable:
            usage['unavailable'] = unavailable
        return usage

    def _invoke(self, name, arguments, context):
        token = CURRENT.set(context)
        try:
            return (self._extra.get(name) or tools._TOOLS[name])(**arguments)
        finally:
            CURRENT.reset(token)

    def _ctx(self):
        return CURRENT.get()

    def _store(self):
        return TaskStore(self.root)

    def _inside(self, relative):
        root = self.root
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or path == root:
            raise ValueError('File path escapes the data root')
        return path

    def _writable(self, path):
        relative = path.relative_to(self.root)
        protected = {'fact_graph', 'global_memory', 'tasks', 'formal', 'diagnostics'}
        if any(part.casefold() in protected for part in relative.parts):
            raise PermissionError('Use the dedicated evidence/store tools for this path')
        if any(part.casefold() == 'blueprint' for part in relative.parts) or relative.name.casefold() == '.blueprint.lock':
            raise PermissionError('Use the dedicated Blueprint source writer; generated files and configuration remain protected')
        if relative.name.casefold().endswith('.blueprint.json'):
            raise PermissionError('Use the dedicated Blueprint tools to register or change a manifest')
        in_lean = relative.parts[0].casefold() == 'lean'
        if in_lean != (path.suffix.casefold() == '.lean'):
            raise PermissionError('Public Lean sources belong under lean/; compiled files are protected')
        return path

    def _fresh(self, task):
        return self.materials.verified(task, require_current=task['input'].get('kind') == 'review')

    def file_read(self, path: str, expected_sha256: Optional[str] = None,
                  offset: int = 0, limit: Optional[int] = None, verify_only: bool = False) -> dict:
        """Read a UTF-8 file. Large files return raw_sha256 for bounded character pages.
        verify_only streams the whole file and checks expected_sha256 without returning its text.
        The ordinary small-file sha256 still identifies text for file_write.
        """
        source = self._inside(path)
        if verify_only:
            if offset or limit is not None:
                raise ValueError('verify_only does not accept file page offsets')
            with source.open('rb') as stream:
                raw, size = stream_fingerprint(stream)
            if expected_sha256 is not None and raw != expected_sha256:
                raise ValueError('Evidence bytes differ from the bound SHA-256')
            return {'path': path, 'status': 'verified' if expected_sha256 else 'fingerprinted',
                    'raw_sha256': raw, 'size_bytes': size}
        if expected_sha256 is not None:
            page_limit = 4000 if limit is None else limit
            page_size(offset, page_limit, 16000)
            return {'path':path, 'sha256':expected_sha256, 'raw_sha256':expected_sha256,
                    **bound_file_page(source, expected_sha256, '', 'raw', offset, page_limit)}
        if offset or limit is not None:
            raise ValueError('Paged file reading requires the frozen expected_sha256')
        with source.open('rb') as stream:
            data = stream.read(INLINE_FILE_BYTES + 1)
            if len(data) > INLINE_FILE_BYTES:
                raw, size = stream_fingerprint(stream, data)
                return {'path': path, 'status': 'page_required', 'raw_sha256': raw, 'size_bytes': size}
        text = data.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
        return {'path':path, 'text':text, 'sha256':digest(text),
                'raw_sha256': hashlib.sha256(data).hexdigest(), 'size_bytes': len(data)}

    def file_write(self, path: str, text: str, expected_sha256: Optional[str] = None) -> dict:
        """Write an ordinary research file; never bypass the fact/task evidence gates."""
        target = self._writable(self._inside(path))
        from pharos.platform import file_lock
        lean_source = target.relative_to(self.root).parts[0].casefold() == 'lean'
        if lean_source:
            from pharos.integrations import lean_environment
            lean_root = self.root / 'lean'
            project = lean_environment.configured_project(self.config) or lean_root
            build_lock = lean_environment.project_lock(project, source_root=lean_root)
        else:
            build_lock = file_lock(self.root / '.blueprint.lock')
        with build_lock as acquired:
            if not acquired:
                raise ValueError('Lean sources are busy with a build or check; retry after it finishes')
            if target.suffix.casefold() in {'.tex', '.json'}:
                try:
                    from pharos.blueprint.registry import check_ordinary_blueprint_write
                except ModuleNotFoundError as exc:
                    if exc.name != 'pharos.blueprint':
                        raise
                else:
                    check_ordinary_blueprint_write(self.root, target, text)
            with file_lock(target.with_name(target.name + '.lock')):
                if target.exists() and expected_sha256 is None:
                    raise ValueError('An existing file requires expected_sha256 to avoid overwriting parallel work')
                if expected_sha256 is not None and (not target.exists() or
                        digest(target.read_text(encoding='utf-8')) != expected_sha256):
                    raise ValueError('File version conflict')
                atomic_text(target, text)
        return {'path': path, 'sha256': digest(utf8_text(text.encode('utf-8')))}

    def blueprint_document_create(self, lean_name: str, paper_task_id: Optional[str] = None) -> dict:
        """Create an independent editable research document for a Lean candidate.

        The mathematical description starts explicitly unfinished; no fact or
        proof status is inferred from registering a name.
        Pass an existing paper task ID to create the draft in its paper directory.
        """
        from pharos.blueprint import create_research_document
        if paper_task_id is not None:
            task = self._store().get(paper_task_id)
            if task.get('task_id') != paper_task_id or task['input'].get('kind') != 'paper' or (
                    task.get('input_sha256') != digest(task['input'])):
                raise ValueError('A current, explicitly created paper task is required')
        return create_research_document(self.root, lean_name, paper_task_id=paper_task_id)

    def blueprint_document_get(self, document: str) -> dict:
        """Parse a registered document and return exact-version nodes and unresolved items."""
        from pharos.blueprint import parse_document
        parsed = parse_document(self.root, document)
        # Generated TeX can be large and is used by the build adapter internally.
        return {key: value for key, value in parsed.items() if key != 'build_projection'}

    def blueprint_check(self, document: str, node_id: str, source: str, theorem: str,
                        stage: str = 'statement', proof_id: Optional[str] = None,
                        mode: str = 'proof', timeout: float = 180, paper_only: bool = True) -> dict:
        """Actually check a Lean candidate in the selected exact node and phase.

        Mode declaration resolves an ordinary type, definition or theorem without
        claiming a proof. No natural-language correspondence is implied.
        Document checks keep the receipt separate by default. Set paper_only=false
        to register a declaration from an explicitly selected research document.
        """
        from pharos.blueprint.checks import check_blueprint_node
        try:
            return check_blueprint_node(self.root, document=document, node_id=node_id,
                                        source=source, theorem=theorem, stage=stage,
                                        proof_id=proof_id, mode=mode, timeout=timeout,
                                        publish_declaration=not paper_only,
                                        publisher=tools._publish_research_check)
        except TimeoutError as exc:
            from pharos.integrations.lean_check import timeout_response
            return timeout_response(self.root, exc, default_stage='blueprint_check',
                source=source, theorem=theorem, mode=mode, paper_only=paper_only,
                scope={'document': document, 'node_id': node_id, 'stage': stage, 'proof_id': proof_id})

    def blueprint_bind_fact(self, document: str, label: str, fact_id: str,
                            expected_manifest_sha256: str, revision: Optional[str] = None) -> dict:
        """Record an unreviewed fact candidate in the document's unique manifest.

        Select a mathematical revision or pin the current version when omitted.
        The exact version and original-byte locator are saved in the document.
        This alone does not establish mathematical correspondence.
        """
        from pharos.blueprint import parse_document
        from pharos.blueprint.registry import check_document_write_path
        from pharos.core.fact_files import FactFiles
        from pharos.platform import file_lock
        path = self._inside(document)
        if path.suffix.lower() != '.json':
            path = path.with_suffix(path.suffix + '.blueprint.json')
        check_document_write_path(self.root, path)
        before = parse_document(self.root, str(path.relative_to(self.root)))
        if not any(node['label'] == label for node in before['nodes']):
            raise ValueError('Unknown or structurally invalid Blueprint label')
        expected_files = {item['path']: item['sha256'] for item in before['files']}
        manifest_key = path.relative_to(self.root).as_posix()
        if expected_files.get(manifest_key) != expected_manifest_sha256:
            raise ValueError('Manifest version conflict')
        with file_lock(self.root / '.blueprint.lock'):
            for name, sha in expected_files.items():
                if hashlib.sha256(self._inside(name).read_bytes()).hexdigest() != sha:
                    raise ValueError('Blueprint document changed before fact binding')
            fact = FactFiles(self.root).resolve_fact(fact_id, revision)
            fact_bytes = fact.path.read_bytes()
            if utf8_text(fact_bytes) != fact.text:
                raise ValueError('Fact original changed while reading its exact version')
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            data.setdefault('fact_bindings', {})[label] = {
                'fact_id':fact_id, 'fact_content_sha256':fact.revision,
                'status':'candidate', 'coverage':'unreviewed',
                'basis':{'path':fact.path.relative_to(self.root).as_posix(),
                         'sha256':hashlib.sha256(fact_bytes).hexdigest()}}
            atomic_text(path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')
            manifest_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        return {'document':manifest_key, 'label':label, 'fact_id':fact_id,
                'revision':fact.revision, 'status':'candidate',
                'manifest_sha256':manifest_sha256}

    def blueprint_sources_configure(self, document: str, expected_manifest_sha256: str,
                                    editable_sources: Optional[list[str]] = None,
                                    supplementary_inputs: Optional[list[str]] = None) -> dict:
        """CAS-update only the registered editable and supplementary source lists.

        Paths are data-root-relative. A paper can declare a new local editable TeX
        file before creating it. Other registered inputs must already exist.
        This never changes the document ID, fact bindings or review state.
        """
        from pharos.blueprint.document import _manifest
        from pharos.blueprint.registry import (check_document_write_path, check_frozen_snapshot,
            check_paper_source_paths, check_research_source_paths, frozen_snapshot_sha, is_paper_document)
        from pharos.platform import file_lock
        manifest, manifest_path, original = _manifest(self.root, document)
        if manifest_path is None:
            raise ValueError('A registered manifest is required')
        check_document_write_path(self.root, manifest_path)
        paper = is_paper_document(self.root, manifest_path, manifest=manifest)
        updates = {}
        snapshots = {}
        for field, values in (('editable_sources', editable_sources), ('supplementary_inputs', supplementary_inputs)):
            if values is None:
                continue
            if len(values) > 4096:
                raise ValueError('Too many declared Blueprint inputs')
            normalized = []
            for value in values:
                if not isinstance(value, str) or not value.strip() or Path(value).is_absolute():
                    raise ValueError('Declared source must be a nonempty data-root-relative path')
                path = self._inside(value)
                rel = path.relative_to(self.root)
                editable = field == 'editable_sources'
                sha = None if editable else frozen_snapshot_sha(self.root, path)
                if sha is not None:
                    snapshots[path] = sha
                elif any(part.casefold() in {'fact_graph','global_memory','tasks','formal'} for part in rel.parts):
                    raise PermissionError('Protected data cannot be declared as a Blueprint source')
                if rel.parts[0].casefold() == 'lean' and tuple(x.casefold() for x in rel.parts[:3]) != ('lean','blueprint','src'):
                    raise PermissionError('Only lean/blueprint/src inputs may be declared under lean')
                if editable and path.suffix.casefold() != '.tex':
                    raise ValueError('Editable sources must be TeX')
                if paper and editable:
                    if path.exists() and not path.is_file():
                        raise ValueError('A declared editable source must be a file')
                elif not path.is_file():
                    raise ValueError('Declared input must be an existing file')
                normalized.append(rel.as_posix())
            updates[field] = sorted(set(normalized))
        if not updates:
            raise ValueError('Supply at least one source list')
        with file_lock(self.root / '.blueprint.lock'):
            current = manifest_path.read_bytes()
            if hashlib.sha256(current).hexdigest() != expected_manifest_sha256 or current != original:
                raise ValueError('Manifest byte version conflict')
            for path, sha in snapshots.items():
                check_frozen_snapshot(path, sha)
            if paper:
                previous = manifest.get('editable_sources', [manifest[key] for key in ('entry', 'web_entry', 'print_entry')])
                claims = {self._inside(name) for name in updates.get('editable_sources', [])}
                new_claims = claims - {self._inside(name) for name in previous}
                check_paper_source_paths(self.root, manifest_path, claims)
                check_paper_source_paths(self.root, manifest_path, [path for path in new_claims if path.is_file()], discover=True)
            else:
                check_research_source_paths(self.root, [name for values in updates.values() for name in values])
            data = json.loads(current.decode('utf-8-sig'))
            data.update(updates)
            atomic_text(manifest_path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')
            raw = manifest_path.read_bytes()
        return {'document':manifest_path.relative_to(self.root).as_posix(),
                'manifest_sha256':hashlib.sha256(raw).hexdigest(), **updates}

    def blueprint_source_write(self, document: str, path: str, text: str,
                               expected_sha256: Optional[str] = None) -> dict:
        """Replace one registered TeX source after checking its exact original byte SHA-256.

        The registered document selects allowed sources; generated files, Lean sources,
        evidence, and configuration cannot be edited through this channel.
        For a paper, declare an owned new source before creating it with no expected hash.
        """
        from pharos.blueprint import parse_document
        from pharos.platform import file_lock
        source = self._inside(path)
        rel = source.relative_to(self.root)
        protected = {'fact_graph', 'global_memory', 'tasks', 'formal'}
        if source.suffix.casefold() != '.tex' or any(part.casefold() in protected for part in rel.parts):
            raise PermissionError('Only a registered TeX source can be changed')
        if rel.parts[0].casefold() == 'lean' and tuple(p.casefold() for p in rel.parts[:3]) != ('lean', 'blueprint', 'src'):
            raise PermissionError('Only lean/blueprint/src TeX files may be written here')
        from pharos.blueprint.document import _manifest
        from pharos.blueprint.registry import (check_document_write_path, check_paper_source_paths,
                                               check_research_source_paths, is_paper_document)
        manifest, manifest_path, original = _manifest(self.root, document)
        if manifest_path is None:
            raise ValueError('A registered manifest is required')
        check_document_write_path(self.root, manifest_path)
        manifest_key = manifest_path.relative_to(self.root).as_posix()
        manifest_sha = hashlib.sha256(original).hexdigest()
        key = rel.as_posix()
        paper = is_paper_document(self.root, manifest_path, manifest=manifest)
        if paper:
            allowed = manifest.get('editable_sources', [manifest[name] for name in ('entry', 'web_entry', 'print_entry')])
            if key not in {self._inside(name).relative_to(self.root).as_posix() for name in allowed}:
                raise PermissionError('A paper can only edit a source listed in its own manifest')
            with file_lock(self.root / '.blueprint.lock'):
                if hashlib.sha256(manifest_path.read_bytes()).hexdigest() != manifest_sha:
                    raise ValueError('Manifest changed before source publication')
                if expected_sha256 is None:
                    if source.exists():
                        raise ValueError('An existing paper source requires its current expected_sha256')
                elif not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != expected_sha256:
                    raise ValueError('Source byte version conflict')
                check_paper_source_paths(self.root, manifest_path, [source])
                atomic_text(source, text)
                return {'path': key, 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}
        if expected_sha256 is None:
            raise ValueError('An existing research source requires its current expected_sha256')
        # This registry records only sources previously confirmed by a successful
        # parse under the same document ID. It survives a malformed draft.
        registry_path = self.root / 'blueprint' / '.source-registry' / (manifest['document_id'] + '.json')
        try:
            snapshot = parse_document(self.root, document)
        except (RuntimeError, ValueError, OSError, TimeoutError):
            snapshot = None
        if snapshot is None or snapshot.get('document_revision') is None:
            # Broken registered entry points must remain repairable. Do not
            # expand this fallback to arbitrary files or generated outputs.
            snapshot = None
            allowed = {manifest[name] for name in ('entry', 'web_entry', 'print_entry')}
            allowed.update(self._inside(name).relative_to(self.root).as_posix()
                           for name in manifest.get('editable_sources', []))
            if registry_path.is_file():
                saved = json.loads(registry_path.read_text(encoding='utf-8'))
                if saved.get('document_id') == manifest['document_id'] and saved.get('manifest') == manifest_key:
                    allowed.update(saved.get('paths', []))
            if key not in allowed:
                raise ValueError('Source is not an explicitly registered repairable entry')
            expected_files = {manifest_key: manifest_sha}
        else:
            expected_files = {item['path']: item['sha256'] for item in snapshot['files']}
            if expected_files.get(manifest_key) != manifest_sha:
                raise ValueError('Manifest changed before source publication')
            if key not in expected_files:
                raise ValueError('Source is not in this registered document')
        with file_lock(self.root / '.blueprint.lock'):
            check_research_source_paths(self.root, [source])
            for item, sha in expected_files.items():
                current = self._inside(item)
                if hashlib.sha256(current.read_bytes()).hexdigest() != sha:
                    raise ValueError('Blueprint input changed before source publication')
            if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != expected_sha256:
                raise ValueError('Source byte version conflict')
            if snapshot is not None:
                paths = sorted(item['path'] for item in snapshot['files'] if item['path'].lower().endswith('.tex'))
                old = json.loads(registry_path.read_text(encoding='utf-8')) if registry_path.is_file() else {}
                if old.get('document_id') == manifest['document_id'] and old.get('manifest') == manifest_key:
                    paths = sorted(set(paths) | set(old.get('paths', [])))
                atomic_text(registry_path, json.dumps({'document_id':manifest['document_id'], 'manifest':manifest_key, 'paths':paths}, ensure_ascii=False))
            atomic_text(source, text)
        return {'path': key, 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}

    def task_create(self, goal: str, materials: list[dict] = [], executor: str = 'host_agent',
                    model: Optional[str] = None, effort: Optional[str] = None,
                    limits: Optional[dict] = None, kind: str = 'research',
                    request_id: Optional[str] = None, paper_requirements: Optional[dict] = None) -> dict:
        """Freeze task inputs. For a Chinese fact supply {fact_id}, optionally its mathematical revision.
        A supplied path must locate that same version. Ordinary attachments take {path} or {text}.
        The calling AI chooses and dispatches native agents."""
        if executor not in {'host_agent', 'model_api'}:
            raise ValueError('Only host_agent and model_api executors are supported')
        if executor == 'model_api':
            self.components.require('model_api')
        if kind not in {'research', 'report', 'paper'}:
            raise ValueError('Use fact_submit/lean_review to prepare independent review tasks')
        if paper_requirements is not None and kind != 'paper':
            raise ValueError('paper_requirements applies only to an explicitly created paper task')
        if not goal.strip():
            raise ValueError('Task goal must not be empty')
        bounds = {'max_seconds': 180, 'max_turns': 8, **(limits or {})}
        if float(bounds['max_seconds']) <= 0 or int(bounds['max_turns']) <= 0:
            raise ValueError('Task limits must be positive')
        payload = {'goal': goal, 'materials': self.materials.freeze(materials), 'executor': executor,
                   'model': model, 'effort': effort, 'limits': bounds, 'kind': kind,
                   'acceptance': 'Return complete reasoning, actual evidence and limitations; no self-promotion to fact'}
        if kind == 'paper':
            payload['paper_requirements'] = validate_paper_requirements(paper_requirements)
        return self._store().create(payload, creator={k: self._ctx()[k] for k in ('author', 'caller')}, request_id=request_id)

    def task_get(self, task_id: str, with_events: bool = False, paper_acceptance_id: Optional[str] = None) -> dict:
        """Read task state and provenance. For papers, also read acceptance and check delivery files."""
        task = self._store().get(task_id)
        locations = self._store().material_locations(task)
        if locations is not None:
            task['material_locations'] = locations
        if task['input'].get('kind') == 'paper' and self.components.available('paper_delivery'):
            from pharos.orchestration.paper_delivery import paper_task_status
            task['paper'] = paper_task_status(self, task, acceptance_id=paper_acceptance_id)
        elif paper_acceptance_id is not None:
            raise ValueError('paper_acceptance_id requires a paper task and the paper delivery component')
        if with_events:
            task['events'] = self._store().events(task_id)
            if self.components.available('lean_execution'):
                from pharos.integrations.lean_diagnostics import task_diagnostics
                recent = task_diagnostics(self.root, task_id)
                if recent:
                    task['lean_diagnostics'] = recent
        return task

    def task_list(self) -> dict:
        """List execution and paper acceptance states. Use task_get to read back delivered files."""
        tasks = self._store().list()
        if self.components.available('paper_delivery'):
            from pharos.orchestration.paper_delivery import paper_task_status
            for task in tasks:
                if task['input'].get('kind') == 'paper':
                    task['paper'] = paper_task_status(self, task, verify=False)
        return {'tasks': tasks}

    def task_start(self, task_id: str, provenance: Optional[dict] = None) -> dict:
        """Bind an actual native session, or start the explicitly selected direct API executor."""
        task = self._store().get(task_id)
        self._fresh(task)
        if task['input']['executor'] == 'host_agent':
            source = self._host_source(provenance)
            if task['input']['kind'] == 'review' and source['run_id'] == task['creator']['caller']:
                raise ValueError('An independent task cannot be bound to its authoring run')
            return self._store().start(task_id, source)
        self.components.require('model_api')
        config = {**self.config.get('model_api', {})}
        if task['input'].get('model'):
            config['model'] = task['input']['model']
        if task['input'].get('effort'):
            config['reasoning_effort'] = task['input']['effort']
        if not config.get('model') or not config.get('base_url') or not os.environ.get(config.get('api_key_env', 'OPENAI_API_KEY')):
            raise ValueError('Direct model API is not configured; no fallback or billing-source switch')
        execution = {'source': 'direct_api', 'harness': 'model_api', 'run_id': task_id,
                     'model': config['model'], 'effort': config.get('reasoning_effort', 'unknown')}
        task, claimed = self._store().start(task_id, execution, with_claim=True)
        if not claimed:
            return task
        context = dict(self._ctx())
        # Transfer a second shared lease before returning the foreground lease.
        # A writer already admitted may finish while the publisher is draining.
        release = self.access.current.get().retain()
        def run_with_lease():
            try:
                self._api_run(context, task_id, config)
            finally:
                release()
        thread = threading.Thread(target=run_with_lease, daemon=True)
        with self._lock:
            self._threads[task_id] = thread
        try:
            thread.start()
        except BaseException:
            release()
            self._store().complete(task_id, {'error': 'Local worker failed to start'}, execution, 'failed')
            raise
        return task

    @staticmethod
    def _host_source(source):
        if not isinstance(source, dict) or source.get('source') != 'host_tool':
            raise ValueError('Provide actual host-tool provenance, not a role label')
        if not all(isinstance(source.get(k), str) and source[k].strip() for k in ('harness', 'run_id', 'tool')):
            raise ValueError('Host provenance needs harness, run_id and tool')
        return dict(source)

    def task_result(self, task_id: str, result: dict, provenance: dict, status: str = 'completed') -> dict:
        """Store an actual native tool result; completion alone never creates a verified fact."""
        task = self._store().get(task_id)
        if task['input']['executor'] != 'host_agent':
            raise ValueError('Direct API results are recorded by its executor')
        source = self._host_source(provenance)
        receipt = source.get('receipt')
        if not isinstance(receipt, dict) or receipt.get('run_id') != source['run_id'] or digest(receipt.get('output')) != digest(result):
            raise ValueError('Forward the actual host result receipt with matching run_id and complete output')
        # Author/run identifiers are provenance only, not cryptographic authentication.
        if status == 'completed':
            self._fresh(task)
            if task['input']['kind'] == 'review':
                try:
                    self._report({**task, 'status': 'completed', 'result': result})
                except ValueError:
                    self._store().event(task_id, 'invalid_review_result', {'result': result, 'provenance': source})
                    raise
        return self._store().complete(task_id, result, source, status)

    def task_message(self, task_id: str, text: str) -> dict:
        """Record an intervention for delivery through the actual bound host or next API continuation."""
        return self._store().message(task_id, text, self._ctx()['author'])

    def task_cancel(self, task_id: str) -> dict:
        """Request cancellation; the host must interrupt its actual session and acknowledge stopping."""
        return self._store().cancel(task_id)

    def task_resolve(self, task_id: str, evidence: dict) -> dict:
        """Record explicit confirmation that an unknown/stopping run has ended; never approve its mathematical result."""
        store = self._store()
        from pharos.platform import file_lock
        with file_lock(store.path(task_id) / '.lock'):
            task = store.get(task_id)
            if task['status'] not in {'unknown', 'cancel_requested'}:
                raise ValueError('Only an unknown or stopping execution can be resolved')
            with self._lock:
                active = self._threads.get(task_id)
            if active and active.is_alive():
                raise ValueError('The local API executor is still active')
            if (evidence.get('source') not in {'provider_status', 'host_tool', 'operator_confirmation'} or
                    evidence.get('run_id') != (task.get('execution') or {}).get('run_id') or
                    not isinstance(evidence.get('reason'), str) or not evidence['reason'].strip() or
                    not isinstance(evidence.get('reference'), str) or not evidence['reference'].strip()):
                raise ValueError('Provide actual stop-confirmation source, matching run_id, reason and reference')
            task.update(status='cancelled', resolution=evidence)
            store.save(task)
            store.event(task_id, 'stop_confirmed', evidence)
            return task

    def task_continue(self, task_id: str, message: str, executor: Optional[str] = None,
                      model: Optional[str] = None, effort: Optional[str] = None) -> dict:
        """Create an explicit continuation; unknown remote outcomes are never blindly replayed."""
        prior = self._store().get(task_id)
        if prior['status'] in {'running', 'cancel_requested', 'unknown'}:
            raise ValueError('Resolve or stop the previous execution before continuing')
        payload = dict(prior['input'])
        payload.update(goal=message, executor=executor or payload['executor'], model=model or payload.get('model'),
                       effort=effort or payload.get('effort'), continuation_of=task_id)
        if payload['executor'] not in {'host_agent', 'model_api'}:
            raise ValueError('Unsupported executor')
        if payload['executor'] == 'model_api':
            self.components.require('model_api')
        if prior['input']['kind'] == 'review':
            payload['goal'] = prior['input']['goal']
            payload['review_feedback'] = message
        payload['materials'] = self._fresh(prior)
        creator = prior['creator'] if prior['input']['kind'] == 'review' else {k: self._ctx()[k] for k in ('author', 'caller')}
        return self._store().create(payload, creator=creator)

    def _api_run(self, context, task_id, config):
        token = CURRENT.set(context)
        store = self._store()
        try:
            from pharos.executors.model_api import run
            task = store.get(task_id)
            inp = task['input']
            messages = [{'role': 'user', 'content': json.dumps(inp, ensure_ascii=False)}]
            if inp.get('continuation_of'):
                prior = store.get(inp['continuation_of'])
                previous = prior.get('result') or {}
                if (previous.get('protocol') == config.get('protocol') and
                        previous.get('base_url') == config.get('base_url') and
                        (prior.get('execution') or {}).get('model') == config.get('model')):
                    messages = previous.get('conversation', []) + messages
            queued = [e['payload'] for e in store.events(task_id) if e['kind'] == 'message']
            if queued:
                messages.append({'role': 'user', 'content': json.dumps(queued, ensure_ascii=False)})
            config['max_turns'] = min(int(config.get('max_turns', 8)), int(inp['limits']['max_turns']))
            allowed = tools_for('reader' if inp['kind'] == 'review' else 'worker') + ['file_read']
            if inp['kind'] != 'review':
                allowed.append('file_write')
            descriptions = [x for x in self.describe_tools('researcher') if x['name'] in allowed]
            result = run(config, messages, descriptions,
                lambda name, args: self._call(name, args, author='api:' + task_id,
                                             role='reader' if inp['kind'] == 'review' else 'worker', caller=task_id),
                lambda kind, payload: store.event(task_id, kind, payload),
                lambda: store.get(task_id)['status'] in {'cancel_requested', 'cancelled'},
                time.monotonic() + float(inp['limits']['max_seconds']))
            if result['status'] == 'completed':
                try:
                    self._fresh(task)
                    if inp['kind'] == 'review':
                        self._report({**task, 'status': 'completed', 'result': result})
                except (OSError, ValueError, KeyError) as exc:
                    result.update(status='failed', error={'code': 'invalid_or_stale_result', 'message': str(exc)})
            result.update(protocol=config.get('protocol'), base_url=config.get('base_url'))
            store.complete(task_id, result, task['execution'], result['status'])
        except Exception as exc:
            store.complete(task_id, {'error': str(exc)}, store.get(task_id)['execution'], 'failed')
        finally:
            CURRENT.reset(token)

    def _review(self, tool_name, arguments, statement, proof):
        context = self._ctx()
        request_hash = digest({'statement': statement, 'proof': proof})
        supplied = context.get('review_task')
        if supplied:
            if supplied['input']['review_request_sha256'] != request_hash:
                raise ValueError('Review does not match the current exact submission')
            return {**self._report(supplied), 'run_id': supplied['task_id'],
                    'verify_log': str(self._store().path(supplied['task_id']) / 'events.jsonl')}
        self.components.require('mathematical_review')
        from pharos.verify.policy import freeze_policy, validate_policy, REFERENCE_INSTRUCTION
        policy, instructions = freeze_policy(self.root)
        materials = [policy]
        materials.extend({'fact_id': fact_id} for fact_id in arguments.get('predecessors') or [])
        continuation = {'tool': tool_name, 'arguments': arguments}
        group_instructions = ''
        if tool_name == 'lean_review':
            materials.append({'fact_id': arguments['fact_id']})
            for path in context.get('blueprint_review_materials', []):
                source = self._inside(path)
                materials.append({'path':path, **({'binding_kind':'raw_sha256'} if source.stat().st_size > 65536 else {})})
            materials.extend(context.get('blueprint_review_receipts', []))
            group_instructions = (
                ' Independently assess the full frozen Blueprint scope and Lean declaration group. '
                'For a correct verdict add verification_report.member_coverage as a list of objects '
                'with exact module, name, revision and a nonempty contribution for every member. '
                'Also include verification_report.scope_explanation explaining how the members jointly '
                'cover the fact, extra assumptions, and any missing directions. A proof of one member '
                'does not establish the full group or a step-by-step correspondence. Large bound files '
                'are not inline: read exact pages with file_read(path,expected_sha256,offset,limit), or '
                'fact_get for the listed declaration. Read all truncated content needed for the verdict. '
                'fact_evidence(graph_id,name,evidence=lean_receipt,detail=raw,revision=receipt_sha256).')
        frozen = self.materials.freeze(materials)
        validate_policy(frozen[0]['text'], policy['path'])
        predecessors = {item['fact_id']: item['revision'] for item in frozen
                        if tool_name == 'fact_submit' and item.get('fact_id')}
        payload = {'kind': 'review', 'executor': self.config.get('review_executor', self.config.get('default_executor', 'host_agent')),
                   'goal': instructions + (REFERENCE_INSTRUCTION if predecessors else '') + group_instructions,
                   **({'reference_checks': predecessors} if predecessors else {}),
                   'statement': statement, 'proof': proof,
                   'submission': arguments,
                   'materials': frozen, 'review_request_sha256': request_hash,
                   'continuation': continuation, 'limits': {'max_seconds': 180, 'max_turns': 8}}
        if payload['executor'] not in {'host_agent', 'model_api'}:
            raise ValueError('Unsupported review executor')
        if payload['executor'] == 'model_api':
            self.components.require('model_api')
        from pharos.verify.prechecks import run_prechecks
        invalid = run_prechecks(statement, proof)
        if invalid:
            raise ValueError(invalid[1])
        request_id = 'review:' + digest({'input': payload, 'caller': context['caller'], 'author': context['author']})
        task = self._store().create(payload, creator={k: context[k] for k in ('author', 'caller')}, request_id=request_id)
        raise ReviewPending(task)

    def _report(self, task):
        if task['status'] != 'completed' or task['input']['kind'] != 'review':
            raise ValueError('A completed independent review is required')
        result = task['result']
        if task['input']['executor'] == 'model_api':
            result = json.loads(result['text'])
        if not isinstance(result, dict) or set(result) != {'verdict', 'verification_report', 'repair_hints'}:
            raise ValueError('Review must contain the complete structured report')
        report = result['verification_report']
        if result['verdict'] not in {'correct', 'wrong'} or not isinstance(result['repair_hints'], str):
            raise ValueError('Malformed review verdict')
        if not isinstance(report, dict) or not isinstance(report.get('summary'), str) or not report['summary'].strip():
            raise ValueError('Review must explain its reasoning and actual scope')
        for key in ('critical_errors', 'gaps'):
            if not isinstance(report.get(key), list) or any(not isinstance(x, dict) or
                    not all(isinstance(x.get(k), str) and x[k].strip() for k in ('location', 'issue')) for x in report[key]):
                raise ValueError('Malformed issue list')
        if result['verdict'] == 'correct' and (report['critical_errors'] or report['gaps']):
            raise ValueError('A report with unresolved errors or gaps cannot approve a proof')
        if result['verdict'] == 'correct' and task['input'].get('reference_checks'):
            from pharos.verify.policy import check_references
            check_references(task['input']['reference_checks'], report)
        if result['verdict'] == 'correct' and result['repair_hints'].strip():
            raise ValueError('An approved report cannot simultaneously require repairs')
        if result['verdict'] == 'wrong' and (not result['repair_hints'].strip() or
                not (report['critical_errors'] or report['gaps'])):
            raise ValueError('A rejected report must identify its errors/gaps and concrete repair hints')
        return result

    def review_complete(self, task_id: str, report: Optional[dict] = None,
                        provenance: Optional[dict] = None) -> dict:
        """Apply an actual completed independent review to its frozen submission, then read back the result."""
        from pharos.platform import file_lock
        with file_lock(self._store().path(task_id) / '.apply.lock'):
            return self._apply_review(task_id, report, provenance)

    def _apply_review(self, task_id, report, provenance):
        store = self._store()
        task = store.get(task_id)
        if task['input']['kind'] != 'review':
            raise ValueError('This is not a review task')
        if task.get('application'):
            if digest(task['input']) != task['input_sha256']:
                raise ValueError('Applied task input was changed')
            if report is not None and digest(report) != digest(task['result']):
                raise ValueError('An applied review cannot be replaced with a different report')
            application = task['application']
            self.materials.verified(task, applied=True, require_current=True)
            fact_id = application.get('fact_id')
            if fact_id:
                from pharos.core import FactGraph
                raw = FactGraph(self.root).get_raw(fact_id)
                if raw is None or digest(raw) != application['fact_sha256']:
                    raise ValueError('Previously approved fact was revoked or changed; no replay')
                if application['result'].get('status') == 'reviewed':
                    from pharos.knowledge.groups import read_group_record, group_info
                    result = application['result']
                    record = read_group_record(self.root, result['group_id'], result['record_revision'])
                    current = group_info(self.root, record)
                    if current['freshness'] != 'valid' or record['correspondence']['review_file'] != result['review_file']:
                        raise ValueError('Previously reviewed group evidence changed; submit a new review')
            return application['result']
        if report is not None:
            task = self.task_result(task_id, report, provenance or {})
        current_records = {}
        verified_materials = self.materials.verified(task, require_current=True, current_records=current_records)
        self._report(task)
        from pharos.verify.policy import validate_policy
        if not verified_materials or 'text' not in verified_materials[0]:
            raise ValueError('Required frozen review policy is missing')
        validate_policy(verified_materials[0]['text'], task['input']['materials'][0].get('path', ''),
                        frozen_goal=task['input'].get('goal'))
        signed = {'result': task['result'], 'provenance': task.get('provenance'), 'status': task['status']}
        if digest(signed) != task.get('result_sha256'):
            raise ValueError('Completed review differs from its recorded result and provenance')
        continuation = task['input']['continuation']
        context = {**self._ctx(), 'review_task': task, **task['creator']}
        if continuation['tool'] == 'fact_submit':
            context['reviewed_predecessors'] = {m['fact_id']: m['text'] for m in verified_materials if m.get('fact_id')}
        elif continuation['tool'] == 'lean_review':
            fid = continuation['arguments']['fact_id']
            if ('fact', fid) not in current_records:
                raise ValueError('Required frozen fact is missing')
        else:
            raise ValueError('Unsupported mathematical review continuation')
        context['reviewer'] = lambda s, p: self._review(continuation['tool'], continuation['arguments'], s, p)
        result = self._invoke(continuation['tool'], continuation['arguments'], context)
        store.event(task_id, 'applied', {'tool': continuation['tool'], 'result': result})
        if ((result.get('accepted') is True and not result.get('write_error')) or
                result.get('verdict') == 'wrong' or result.get('status') == 'reviewed'):
            fact_id = result.get('fact_id') or continuation['arguments'].get('fact_id')
            application = {'result': result, 'applied_at': utc_now(),
                           'materials_after': verified_materials, 'material_paths': 'data_root', 'fact_id': fact_id}
            if fact_id:
                from pharos.core import FactGraph
                raw = FactGraph(self.root).get_raw(fact_id)
                if raw is None:
                    raise ValueError('Fact write could not be read back')
                application['fact_sha256'] = digest(raw)
            latest = store.get(task_id)
            latest['application'] = application
            store.save(latest)
        return result

    def paper_build(self, task_id: str, source: str, output: Optional[str] = None,
                    expected_sha256: Optional[str] = None, proof_statuses: Optional[dict[str, str]] = None) -> dict:
        """Build from a Blueprint manifest or TeX entry and freeze its sources, HTML and PDF.
        Optional Lean labels are keyed by current proof_id. Use paper_accept after independent review.
        """
        from pharos.orchestration.paper_delivery import build_paper
        return build_paper(self, task_id, source, output, expected_sha256, proof_statuses)

    def paper_accept(self, task_id: str, build_id: str, review_task_id: str,
                     pdf_review_task_id: Optional[str] = None) -> dict:
        """Accept a current TeX build after version-bound reviews and return the delivered HTML and PDF paths.
        The same completed independent review may cover mathematics and all PDF pages.
        Review materials and report format are documented in docs/paper.md; task completion alone is not acceptance.
        """
        from pharos.orchestration.paper_delivery import accept_paper
        return accept_paper(self, task_id, build_id, review_task_id, pdf_review_task_id)

    def paper_deliver(self, task_id: str, acceptance_id: str) -> dict:
        """Restore delivery of an exact accepted snapshot using its frozen build and original acceptance."""
        self.components.require('paper_delivery')
        from pharos.orchestration.paper_delivery import resume_paper_delivery
        return resume_paper_delivery(self, task_id, acceptance_id)

"""Versioned Blueprint source snapshots and native parser bridge."""
from __future__ import annotations

import configparser
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from uuid import uuid4, UUID
from .identity import canonical_bytes, node_id

_PARSER = {'id': 'leanblueprint-plastex', 'version': 'pharos-1',
           'leanblueprint': '0.0.20', 'plasTeX': '3.1', 'plastexdepgraph': '0.0.5'}
_DERIVED = {'document_revision', 'nodes', 'node_id', 'build_projection', 'files', 'problems', 'unresolved'}
_TOKEN = re.compile(r'\\(begin|end)\s*\{([^{}]+)\}|\\label\s*\{([^{}]+)\}|\\(?:input|include)\s*\{([^{}]+)\}')
_RESOURCE = re.compile(r'\\(includegraphics|bibliography|addbibresource|usepackage|RequirePackage|documentclass)(?:\s*\[[^]\n]*\])?\s*\{([^{}]+)\}')
_UNSUPPORTED = re.compile(r'\\(?:graphicspath|import|subimport|inputminted|lstinputlisting|verbatiminput|openin|read|write18)\b')
_UNBRACED_INPUT = re.compile(r'\\(?:input|include)\b[ \t]*(?![\s{])')


class BlueprintTimeout(TimeoutError):
    def __init__(self, stage, message):
        super().__init__(message)
        self.stage = stage


def _inside(root, name):
    p = (root / name).resolve()
    if not p.is_relative_to(root):
        raise ValueError('Blueprint input escapes the data root')
    return p


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _byte_offset(data, text, character_offset):
    # text was decoded with utf-8-sig; preserve an original BOM in offsets.
    return (3 if data.startswith(b'\xef\xbb\xbf') else 0) + len(text[:character_offset].encode('utf-8'))


def _visible(text):
    # Hide TeX comments without changing character offsets or line numbers.
    out = []
    for line in text.splitlines(keepends=True):
        for i, char in enumerate(line):
            if char == '%':
                count = 0
                j = i - 1
                while j >= 0 and line[j] == '\\':
                    count += 1
                    j -= 1
                if count % 2 == 0:
                    line = line[:i] + ''.join('\n' if c == '\n' else ' ' for c in line[i:])
                    break
        out.append(line)
    return ''.join(out)


def _path(root, path):
    p = Path(path)
    return _inside(root, p if not p.is_absolute() else p.relative_to(root))



def _manifest(root, value):
    manifest_path = None
    original_bytes = None
    if isinstance(value, dict):
        data = json.loads(json.dumps(value, ensure_ascii=False))
    else:
        manifest_path = _path(root, value)
        if manifest_path.suffix.lower() != '.json':
            manifest_path = manifest_path.with_suffix(manifest_path.suffix + '.blueprint.json')
        if not manifest_path.is_file():
            raise ValueError('Blueprint source is not registered; call register_document first')
        original_bytes = manifest_path.read_bytes()
        data = json.loads(original_bytes.decode('utf-8-sig'))
        if any(key in data for key in _DERIVED):
            raise ValueError('Document manifest must not contain derived output fields')
    data['document_id'] = str(UUID(data['document_id']))
    if data.get('schema_version') != 1:
        raise ValueError('Unsupported Blueprint document manifest')
    for key in ('entry', 'web_entry', 'print_entry'):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(key + ' must be a nonempty source path')
        data[key] = _path(root, data[key]).relative_to(root).as_posix()
    return data, manifest_path, original_bytes



def _package_companions(root, base, package_paths):
    """Conservatively find literal local inputs in shadowed package companions.

    This is a dependency hint, not TeX execution: uncertain conditionals and
    dynamic arguments are reported for explicit supplementary declarations.
    """
    token = re.compile(r'\\(if[a-zA-Z@]*|else|fi|input|include|RequirePackage|usepackage)\b(?:\s*\[[^]]*\])?(?:\s*\{([^{}]*)\})?')
    found, pending, unresolved = set(), list(package_paths), []
    seen = set()
    total = 0
    while pending:
        rel = pending.pop()
        if rel in seen:
            continue
        seen.add(rel)
        path = _path(root, rel)
        size = path.stat().st_size
        total += size
        if size > 16 * 1024 * 1024 or total > 128 * 1024 * 1024 or len(seen) > 4096:
            raise ValueError('Blueprint package discovery budget exceeded')
        try:
            text = _visible(path.read_text(encoding='utf-8-sig'))
        except UnicodeError:
            unresolved.append({'kind':'package_dependency', 'path':rel, 'reason':'non_utf8_package'})
            continue
        stack = []
        for match in token.finditer(text):
            cmd, arg = match.group(1), match.group(2)
            if cmd.startswith('if'):
                stack.append(False if cmd == 'iffalse' else True if cmd == 'iftrue' else None)
                if stack[-1] is None:
                    unresolved.append({'kind':'package_dependency','path':rel,'reason':'dynamic_conditional','command':cmd})
                continue
            if cmd == 'else':
                if stack and stack[-1] is not None: stack[-1] = not stack[-1]
                continue
            if cmd == 'fi':
                if stack: stack.pop()
                continue
            if any(value is not True for value in stack):
                continue
            if not arg or any(ch in arg for ch in '\\#$'):
                unresolved.append({'kind':'package_dependency','path':rel,'reason':'dynamic_input','command':cmd})
                continue
            for name in (x.strip() for x in arg.split(',')):
                if not name: continue
                suffix = '.sty' if cmd in {'RequirePackage','usepackage'} else '.tex'
                name = name if Path(name).suffix else name + suffix
                if Path(name).is_absolute():
                    unresolved.append({'kind':'package_dependency','path':rel,'reason':'absolute_input','value':name})
                    continue
                for parent in dict.fromkeys((path.parent, base)):
                    candidate = (parent / name).resolve()
                    if not candidate.is_relative_to(root):
                        raise ValueError('Package dependency escapes data root')
                    if candidate.is_file():
                        key = candidate.relative_to(root).as_posix()
                        found.add(key); pending.append(key)
                        break
                else:
                    if cmd in {'input','include'}:
                        unresolved.append({'kind':'package_dependency','path':rel,'reason':'unresolved_input','value':name})
    return found, unresolved


def parse_document(root, manifest_or_entry, *, deadline=None, _resolve_cross=True):
    """Parse a frozen source set using actual leanblueprint, never a regex substitute.

    A path must have been registered first. Problems prevent publication; unresolved
    candidates remain informational. This function never writes the source tree.
    """
    root = Path(root).resolve()
    manifest, manifest_path, manifest_bytes = _manifest(root, manifest_or_entry)
    problems = []
    sources = {}
    extra_files = {}
    queue = [manifest.get('entry'), manifest.get('web_entry'), manifest.get('print_entry')]
    if any(not x for x in queue):
        raise ValueError('entry, web_entry and print_entry are required')
    # TeX resolves input relative to the web/print working directory.
    base = _path(root, manifest['web_entry']).parent
    if _path(root, manifest['print_entry']).parent != base:
        raise ValueError('web and print entries must share a working directory')
    config = base / 'plastex.cfg'
    if config.is_file():
        config_bytes = config.read_bytes()
        extra_files[config.relative_to(root).as_posix()] = config_bytes
        settings = configparser.ConfigParser(interpolation=None)
        settings.read_string(config_bytes.decode('utf-8-sig'))
        for section in settings.sections():
            for key, value in settings.items(section):
                if key in {'paux-dirs', 'extra-templates', 'theme-extra'} and value.strip():
                    problems.append({'code': 'unsupported_config_external_input', 'path': config.relative_to(root).as_posix(), 'key': key})
                if key == 'extra-css' and value.strip():
                    for name in value.replace(',', ' ').split():
                        item = _inside(root, base.relative_to(root) / name)
                        if not item.is_file():
                            problems.append({'code': 'missing_resource', 'path': config.relative_to(root).as_posix(), 'value': name})
                        else:
                            extra_files[item.relative_to(root).as_posix()] = item.read_bytes()
    # Discover the files actually loaded by each entry, using real plasTeX
    # expansion in an isolated, root-bounded staging tree.
    traces = {}
    for entry_name in dict.fromkeys((manifest['web_entry'], manifest['print_entry'])):
        with tempfile.TemporaryDirectory(prefix='pharos-blueprint-discovery-') as temp:
            discovery_root = Path(temp) / 'data'
            staged_entry = discovery_root / entry_name
            staged_entry.parent.mkdir(parents=True, exist_ok=True)
            staged_entry.write_bytes(_path(root, entry_name).read_bytes())
            if config.is_file():
                staged_config = discovery_root / config.relative_to(root)
                staged_config.parent.mkdir(parents=True, exist_ok=True)
                staged_config.write_bytes(config.read_bytes())
            executable = os.environ.get('PHAROS_BLUEPRINT_PYTHON', sys.executable)
            worker = Path(__file__).with_name('native.py')
            timeout = None if deadline is None else max(0.001, deadline - time.monotonic())
            try:
                trace = subprocess.run([executable, str(worker), '--discover', str(root),
                                        str(discovery_root), entry_name, 'print' if entry_name == manifest['print_entry'] and entry_name != manifest['web_entry'] else 'web'],
                                       capture_output=True, encoding='utf-8', errors='replace', timeout=timeout,
                                       env={**os.environ, 'PYTHONIOENCODING':'utf-8'})
            except subprocess.TimeoutExpired as exc:
                raise BlueprintTimeout('input_discovery', 'Blueprint input discovery timed out') from exc
            if trace.returncode:
                raise RuntimeError('Native Blueprint input discovery failed: ' + trace.stderr[-3000:])
            found = json.loads(trace.stdout.splitlines()[-1])
            traces[entry_name] = found
            queue.extend(found['input_files'])
            problems.extend({'code':'missing_input', 'value':name} for name in found['unresolved_inputs'])
            problems.extend({'code':'missing_resource', **item} for item in found['unresolved_resources'])
    observed = {name for trace in traces.values() for name in trace['input_files']}
    companions, dependency_unresolved = _package_companions(root, base,
        [name for name in observed if Path(name).suffix.lower() in {'.sty', '.cls'}])
    declared = set()
    for field in ('editable_sources', 'supplementary_inputs'):
        values = manifest.get(field, [])
        if not isinstance(values, list) or any(not isinstance(x, str) or not x.strip() for x in values):
            raise ValueError(field + ' must be a list of paths')
        for value in values:
            path = _path(root, value)
            if not path.is_file():
                raise ValueError('Declared Blueprint input does not exist: ' + value)
            declared.add(path.relative_to(root).as_posix())
    queue.extend(sorted(companions | declared))
    source_origins = {name: sorted(({ 'observed_native' } if name in observed else set()) |
                                   ({ 'package_literal' } if name in companions else set()) |
                                   ({ 'author_declared' } if name in declared else set()))
                      for name in sorted(observed | companions | declared)}
    web_trace, print_trace = traces[manifest['web_entry']], traces[manifest['print_entry']]
    if manifest['entry'] not in web_trace['input_files'] or manifest['entry'] not in print_trace['input_files']:
        problems.append({'code':'entry_not_shared', 'entry':manifest['entry']})
    if web_trace['body_semantics'] != print_trace['body_semantics']:
        problems.append({'code':'different_mathematical_body'})
    snapshot_bytes = 0
    while queue:
        if deadline is not None and time.monotonic() >= deadline:
            raise BlueprintTimeout('source_snapshot', 'Blueprint source snapshot timed out')
        path = _path(root, queue.pop())
        rel = path.relative_to(root).as_posix()
        if rel in sources or rel in extra_files:
            continue
        size = path.stat().st_size
        snapshot_bytes += size
        if size > 16 * 1024 * 1024 or snapshot_bytes > 128 * 1024 * 1024 or len(sources) + len(extra_files) >= 4096:
            raise ValueError('Blueprint input snapshot budget exceeded')
        data = path.read_bytes()
        if len(data) != size:
            raise ValueError('Blueprint input changed during snapshot: ' + rel)
        if path.suffix.lower() not in {'.tex', '.sty', '.cls'}:
            extra_files[rel] = data
            continue
        source = data.decode('utf-8-sig')
        sources[rel] = (data, source)
        if rel not in observed or path.suffix.lower() != '.tex':
            continue
        visible_source = _visible(source)
        for unsupported in _UNBRACED_INPUT.finditer(visible_source):
            problems.append({'code': 'unsupported_unbraced_input', 'path': rel, 'command': unsupported.group()})
        for unsupported in _UNSUPPORTED.finditer(visible_source):
            problems.append({'code': 'unsupported_external_input', 'path': rel, 'command': unsupported.group()})
    for trace in traces.values():
        for name, sha in trace['input_sha256'].items():
            actual = sources[name][0] if name in sources else extra_files.get(name)
            if actual is None or _digest(actual) != sha:
                raise ValueError('Blueprint input changed during native discovery: ' + name)
    frozen = [{'path': p, 'sha256': _digest(v[0])} for p, v in sorted(sources.items())]
    frozen.extend({'path': p, 'sha256': _digest(data)} for p, data in sorted(extra_files.items()) if p not in sources)
    frozen.sort(key=lambda item: item['path'])
    if manifest_path is not None:
        frozen.append({'path': manifest_path.relative_to(root).as_posix(), 'sha256': _digest(manifest_bytes)})
        frozen.sort(key=lambda item: item['path'])
    editable = {key: value for key, value in manifest.items() if key not in _DERIVED}
    parser = {**_PARSER, 'code_sha256': _digest(Path(__file__).read_bytes() +
        Path(__file__).with_name('native.py').read_bytes() + inspect.getsource(node_id).encode('utf-8'))}
    revision = _digest(canonical_bytes({'files': frozen, 'parser': parser, 'manifest': editable}))
    labels = {}
    proofs = []
    parse_projection = {}
    token_spans = {}
    for path, (data, text) in sources.items():
        if path not in observed or Path(path).suffix.lower() != '.tex':
            parse_projection[path] = text
            continue
        visible = _visible(text)
        stack = []
        environment_stack = []
        edits = []
        for match in _TOKEN.finditer(visible):
            if match.group(3):
                label = match.group(3).strip()
                labels.setdefault(label, []).append({'path':path, '_owners':list(environment_stack)})
            elif match.group(1) == 'begin':
                env = match.group(2).strip()
                environment_stack.append({'name': env, 'start': match.start(), 'labels': []})
                if env == 'pharosproof':
                    target = re.match(r'\s*\{([^{}]+)\}', visible[match.end():])
                    if not target:
                        problems.append({'code': 'missing_proof_target', 'path': path})
                        continue
                    end = match.end() + target.end()
                    item = {'path': path, 'start_offset': match.start(), 'begin_end': end,
                            'target': target.group(1).strip(),
                            'native_label': 'pharos-proof-' + _digest(canonical_bytes([path, match.start()]))}
                    proofs.append(item)
                    stack.append(item)
                    edits.append((match.start(), end, r'\begin{proof}\proves{' + item['target'] + r'}\pharosproofid{' + item['native_label'] + '}'))
            elif match.group(1) == 'end':
                name = match.group(2).strip()
                if environment_stack and environment_stack[-1]['name'] == name:
                    owner = environment_stack.pop()
                    owner['end'] = match.end()
                if name != 'pharosproof':
                    continue
                if not stack:
                    problems.append({'code': 'unmatched_proof_end', 'path': path})
                    continue
                item = stack.pop()
                item['end_offset'] = match.end()
                item['end_start'] = match.start()
                edits.append((match.start(), match.end(), r'\end{proof}'))
        if stack:
            problems.append({'code': 'unclosed_proof', 'path': path})
        token_spans[path] = edits
        for start, end, replacement in reversed(edits):
            text = text[:start] + replacement + text[end:]
        parse_projection[path] = text
    unresolved = list(dependency_unresolved)
    if problems:
        for item in frozen:
            if _digest(_path(root, item['path']).read_bytes()) != item['sha256']:
                raise ValueError('Blueprint source changed during parsing: ' + item['path'])
        return {'document_id': manifest['document_id'], 'document_revision': revision, 'files': frozen,
                'nodes': [], 'manifest': manifest, 'parser': parser, 'problems': problems, 'unresolved': unresolved, 'source_origins':source_origins,
                'build_projection': {'web_entry': manifest['web_entry'], 'print_entry': manifest['print_entry'],
                                     'projected_files': {}, 'primary_proof_ids': {}}}
    with tempfile.TemporaryDirectory(prefix='pharos-blueprint-') as temp:
        work = Path(temp) / 'data'
        work.mkdir()
        for path, text in parse_projection.items():
            dst = work / path
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(text.encode('utf-8'))
        for path, data in extra_files.items():
            dst = work / path
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
        executable = os.environ.get('PHAROS_BLUEPRINT_PYTHON', sys.executable)
        worker = Path(__file__).with_name('native.py')
        timeout = None if deadline is None else max(0.001, deadline - time.monotonic())
        try:
            result = subprocess.run([executable, str(worker), '--parse', str(work), manifest['web_entry']],
                                    capture_output=True, encoding='utf-8', errors='replace', timeout=timeout,
                                    env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        except subprocess.TimeoutExpired as exc:
            raise BlueprintTimeout('native_parse', 'Blueprint native parser timed out') from exc
        if result.returncode:
            raise RuntimeError('Native Blueprint parser failed: ' + result.stderr[-3000:])
        native = json.loads(result.stdout.splitlines()[-1])
    # Confirm the snapshot still represents the source at the end of parsing.
    for item in frozen:
        if deadline is not None and time.monotonic() >= deadline:
            raise BlueprintTimeout('source_final_check', 'Blueprint source final check timed out')
        if _digest(_path(root, item['path']).read_bytes()) != item['sha256']:
            raise ValueError('Blueprint source changed during parsing: ' + item['path'])
    # The native context contains section, equation and theorem labels; a
    # reference need not point to a mathematical Blueprint node.
    native_labels = set(native['labels'])
    for reference in native['references']:
        for label in (item.strip() for item in reference['label'].split(',')):
            if label and label not in native_labels:
                problems.append({'code':'unresolved_reference', 'command':reference['command'], 'label':label})
    nodes = []
    by_label = {}
    for raw in native['nodes']:
        if deadline is not None and time.monotonic() >= deadline:
            raise BlueprintTimeout('node_mapping', 'Blueprint node mapping timed out')
        label = raw['label']
        if not label or label not in labels:
            problems.append({'code': 'missing_or_unlocated_label', 'label': label})
            continue
        locations = []
        for candidate in labels[label]:
            owner = next((e for e in reversed(candidate['_owners']) if e['name'] == raw['type'] and 'end' in e), None)
            if owner is not None:
                locations.append((candidate, owner))
        location, owner = locations[0] if len(locations) == 1 else (labels[label][0], None)
        if owner is None:
            problems.append({'code': 'unlocated_statement_range', 'label': label})
            source_location = {'path':location['path'], 'status':'unresolved'}
        else:
            data, text = sources[location['path']]
            start, end = _byte_offset(data, text, owner['start']), _byte_offset(data, text, owner['end'])
            source_location = {'path':location['path'], 'start':start, 'end':end,
                'start_line':text.count('\n', 0, owner['start']) + 1,
                'end_line':text.count('\n', 0, owner['end']) + 1,
                'content_sha256':_digest(data[start:end]),
                'summary':text[owner['start']:owner['end']].strip()[:240]}
        node = {'node_id': node_id(manifest['document_id'], revision, label), 'label': label,
                'aliases':raw['aliases'], 'type': raw['type'], 'source': source_location, 'statement_uses': raw['uses'],
                'lean_candidates': [{'stage':'statement', **candidate} for candidate in raw['lean_candidates']],
                'author_marks': raw['author_marks'], 'effective_marks':raw['effective_marks'], 'proofs': [],
                'fact_binding': manifest.get('fact_bindings', {}).get(label)}
        nodes.append(node)
        by_label[label] = node
    aliases = {alias:node['label'] for node in nodes for alias in node['aliases']}
    external = manifest.get('cross_document_uses', {})
    if not isinstance(external, dict):
        raise ValueError('cross_document_uses must be a mapping')
    for name, target in external.items():
        if name in by_label or name in aliases:
            problems.append({'code':'ambiguous_cross_document_label', 'label':name})
        if not isinstance(target, dict) or set(target) != {'document','document_id','document_revision','label'}:
            raise ValueError('A cross-document target needs document, document_id, document_revision and label')
        _path(root, target['document'])
        UUID(target['document_id'])
        if not re.fullmatch(r'[0-9a-f]{64}', target['document_revision']):
            raise ValueError('Cross-document revision must be a lowercase SHA-256')
    native_proofs = {item['pharos_proof_id']: item for item in native['proofs'] if item['pharos_proof_id']}
    for item in native['proofs']:
        if not item['pharos_proof_id']:
            problems.append({'code':'ordinary_proof', 'source':item['native_source']})
    active_proofs = [source for source in proofs if source['native_label'] in native_proofs]
    if len(native_proofs) != len(active_proofs):
        problems.append({'code':'proof_source_mismatch', 'native':len(native_proofs), 'source':len(active_proofs)})
    proofs = active_proofs
    for source in proofs:
        if deadline is not None and time.monotonic() >= deadline:
            raise BlueprintTimeout('proof_mapping', 'Blueprint proof mapping timed out')
        raw = native_proofs[source['native_label']]
        source['original_target'] = source['target']
        target = aliases.get(source['target'], source['target'])
        source['target'] = target
        if raw['target'] != target or target not in by_label or 'end_offset' not in source:
            problems.append({'code': 'unresolved_proof_target', 'target': target, 'path': source['path']})
            continue
        data, text = sources[source['path']]
        start = _byte_offset(data, text, source['start_offset'])
        end = _byte_offset(data, text, source['end_offset'])
        content_hash = _digest(data[start:end])
        proof_id = 'proof/' + _digest(canonical_bytes({'path': source['path'], 'offset': start,
                                                       'content_sha256': content_hash}))
        source['proof_id'] = proof_id
        by_label[target]['proofs'].append({'proof_id': proof_id, 'target_node_id': by_label[target]['node_id'],
            'source': {'path': source['path'], 'start': start, 'end': end,
                       'start_line': text.count('\n', 0, source['start_offset']) + 1,
                       'end_line': text.count('\n', 0, source['end_offset']) + 1,
                       'content_sha256': content_hash},
            'uses': raw['uses'], 'author_marks': raw['author_marks'], 'effective_marks':raw['effective_marks'],
            'lean_candidates': [{'stage':'proof', 'proof_id':proof_id, **candidate}
                                for candidate in raw['lean_candidates']]})
    for node in nodes:
        for name in node['statement_uses']:
            if name not in by_label and name not in aliases and name not in external:
                problems.append({'code': 'unresolved_uses', 'label': name, 'node_id': node['node_id']})
        for proof in node['proofs']:
            for name in proof['uses']:
                if name not in by_label and name not in aliases and name not in external:
                    problems.append({'code': 'unresolved_uses', 'label': name, 'proof_id': proof['proof_id']})
    def locate_candidates(candidates, source):
        if source.get('status') == 'unresolved':
            for candidate in candidates:
                candidate['source'] = {'path':source['path'], 'status':'unresolved'}
            return
        data = sources[source['path']][0]
        fragment = data[source['start']:source['end']]
        for candidate in candidates:
            token = candidate['command_source'].encode('utf-8')
            if token and fragment.count(token) == 1:
                start = source['start'] + fragment.index(token)
                candidate['source'] = {'path':source['path'], 'start':start, 'end':start+len(token),
                                       'content_sha256':_digest(token)}
            else:
                candidate['source'] = {'path':source['path'], 'status':'unresolved'}
    for node in nodes:
        locate_candidates(node['lean_candidates'], node['source'])
        for proof in node['proofs']:
            locate_candidates(proof['lean_candidates'], proof['source'])
    for node in nodes:
        for candidate in node['lean_candidates']:
            unresolved.append({'kind': 'lean_candidate', 'node_id': node['node_id'], **candidate})
        for proof in node['proofs']:
            for candidate in proof['lean_candidates']:
                unresolved.append({'kind': 'lean_candidate', 'node_id': node['node_id'], **candidate})
    external_dependencies = []
    target_cache = {}
    for node in nodes:
        stages = [('statement', None, node['statement_uses'])] + [
            ('proof', proof['proof_id'], proof['uses']) for proof in node['proofs']]
        for stage, proof_id, uses in stages:
            for name in uses:
                if name not in external or name in by_label or name in aliases:
                    continue
                spec = external[name]
                edge = {'label':name, 'source_node_id':node['node_id'], 'stage':stage,
                        **({'proof_id':proof_id} if proof_id else {}), 'target_spec':spec}
                if not _resolve_cross:
                    unresolved.append({'kind':'cross_document_uses', **edge})
                    continue
                try:
                    target_path = _path(root, spec['document']).relative_to(root).as_posix()
                    if target_path not in target_cache:
                        try:
                            target_cache[target_path] = parse_document(root, target_path, deadline=deadline, _resolve_cross=False)
                        except TimeoutError:
                            raise
                        except (OSError, ValueError, RuntimeError):
                            target_cache[target_path] = None
                    target_doc = target_cache[target_path]
                    if (target_doc is None or target_doc.get('problems') or
                            target_doc['document_id'] != spec['document_id'] or
                            target_doc['document_revision'] != spec['document_revision']):
                        from pharos.knowledge.blueprint import _historical_node
                        historical_id = node_id(spec['document_id'], spec['document_revision'], spec['label'])
                        old = _historical_node(root, historical_id, deadline=deadline)
                        if old is None or old['document'] != target_path:
                            raise ValueError('Cross-document target version is unavailable')
                        edge['target'] = {'node_id':historical_id, 'document':target_path,
                            'document_id':spec['document_id'], 'document_revision':spec['document_revision'],
                            'label':old['label'], 'status':'historical_snapshot',
                            'snapshot_path':old['source']['snapshot_path']}
                    else:
                        targets = [n for n in target_doc['nodes'] if spec['label'] in (n['label'], *n.get('aliases', []))]
                        if len(targets) != 1:
                            raise ValueError('Cross-document label is unavailable or ambiguous')
                        edge['target'] = {'node_id':targets[0]['node_id'], 'document':target_path,
                            'document_id':target_doc['document_id'], 'document_revision':target_doc['document_revision'],
                            'label':targets[0]['label']}
                    external_dependencies.append(edge)
                except TimeoutError:
                    raise
                except (OSError, ValueError, KeyError, RuntimeError, ImportError) as exc:
                    unresolved.append({'kind':'cross_document_uses', 'reason':str(exc), **edge})
    primary = {}
    for node in nodes:
        available = [p['proof_id'] for p in node['proofs']]
        if available:
            selected = manifest.get('primary_proofs', {}).get(node['label'], available[0])
            if selected not in available:
                problems.append({'code': 'unknown_primary_proof', 'label': node['label']})
            else:
                primary[node['label']] = selected
    projected = {}
    for path, (_, text) in sources.items():
        edits = []
        for item in proofs:
            if item['path'] != path or 'end_offset' not in item:
                continue
            is_primary = primary.get(item['target']) == item.get('proof_id')
            env = 'proof' if is_primary else 'pharosalternateproof'
            begin = r'\begin{' + env + '}'
            if is_primary:
                begin += r'\proves{' + item.get('original_target', item['target']) + '}'
            edits.extend([(item['start_offset'], item['begin_end'], begin),
                          (item['end_start'], item['end_offset'], r'\end{' + env + '}')])
        for start, end, value in sorted(edits, reverse=True):
            text = text[:start] + value + text[end:]
        if path in (manifest['web_entry'], manifest['print_entry']):
            marker = r'\begin{document}'
            definition = r'\newenvironment{pharosalternateproof}{\par\noindent\textit{Proof. }}{\par}' + '\n'
            if marker not in text:
                problems.append({'code': 'missing_document_start', 'path': path})
            else:
                text = text.replace(marker, definition + marker, 1)
        projected[path] = text
    return {'document_id': manifest['document_id'], 'document_revision': revision, 'files': frozen,
            'nodes': nodes, 'manifest': manifest, 'parser': parser, 'problems': problems, 'unresolved': unresolved, 'source_origins':source_origins,
            'build_projection': {'web_entry': manifest['web_entry'], 'print_entry': manifest['print_entry'],
                                 'primary_proof_ids': primary, 'projected_files': projected,
                                 'external_dependencies':external_dependencies,
                                 'unresolved_external':[u for u in unresolved if u.get('kind') == 'cross_document_uses']}}



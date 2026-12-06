"""Bindings and relocation rules shared by Lean validation and read-only evidence views."""
from __future__ import annotations

import hashlib
import copy
from collections import OrderedDict
import sys
import threading
import json
import mmap
import re
import tempfile
from pathlib import Path
from typing import Any


from pharos.core._util import data_path
from pharos.integrations import lean_evidence
from pharos.integrations.lean_evidence import graph_id


# Cache only small enough parsed records; the original bytes are rehashed on
# every access. Byte and entry caps prevent unbounded process memory growth.
_BOUND_CACHE = OrderedDict()
_BOUND_CACHE_LOCK = threading.Lock()
_BOUND_CACHE_LIMIT = 64 * 1024 * 1024

_JSON_SPACE = re.compile(rb'[ \t\r\n]*')
_JSON_STRING = re.compile(rb'"[^"\\]*(?:\\[\s\S][^"\\]*)*"')
_JSON_VALUE = re.compile(rb'[^,}\] \t\r\n]+')
_JSON_STRUCTURE = re.compile(_JSON_STRING.pattern + rb'|[{}\[\]]')
_RECEIPT_VIEW = {key: None for key in (
    'schema_version', 'mode', 'status', 'source', 'result', 'theorem', 'source_sha256', 'checked_at',
    'proof_status', 'publication_protocol', 'root_declaration', 'axioms')}
_RECEIPT_VIEW.update(configuration_files=False, probe_context={'protocol': None},
    owned_build={'modules': [{'binding_version': None}]},
    dependencies={key: None for key in ('complete', 'root', 'nodes', 'scope')})


def _json_offset(data, offset):
    return _JSON_SPACE.match(data, offset).end()


def _json_value_end(data, start):
    if data[start:start + 1] in (b'{', b'['):
        closing = []
        for match in _JSON_STRUCTURE.finditer(data, start):
            token = data[match.start()]
            if token in (123, 91):  # { [
                closing.append(125 if token == 123 else 93)
            elif token in (125, 93):  # } ]
                if closing.pop() != token:
                    break
                if not closing:
                    return match.end()
    else:
        pattern = _JSON_STRING if data[start:start + 1] == b'"' else _JSON_VALUE
        match = pattern.match(data, start)
        if match:
            return match.end()
    raise ValueError('Invalid JSON in Lean receipt')


def _json_projection(data, start, selection):
    """Decode selected JSON fields and skip the other values without allocating them."""
    if selection is None:
        end = _json_value_end(data, start)
        return json.loads(data[start:end]), end
    if selection is False:
        return None, _json_value_end(data, start)
    if data[start:start + 4] == b'null':
        return None, start + 4

    array = isinstance(selection, list)
    opening, closing = (b'[', b']') if array else (b'{', b'}')
    if data[start:start + 1] != opening:
        raise ValueError('Unexpected receipt field shape')
    result = [] if array else {}
    offset = _json_offset(data, start + 1)
    while data[offset:offset + 1] != closing:
        if array:
            item, offset = _json_projection(data, offset, selection[0])
            result.append(item)
        else:
            key_match = _JSON_STRING.match(data, offset)
            if key_match is None:
                raise ValueError('Invalid Lean receipt field name')
            key = json.loads(key_match[0])
            colon = _json_offset(data, key_match.end())
            if data[colon:colon + 1] != b':':
                raise ValueError('Invalid Lean receipt field separator')
            value_start = _json_offset(data, colon + 1)
            if key in selection:
                result[key], offset = _json_projection(data, value_start, selection[key])
            else:
                offset = _json_value_end(data, value_start)
        offset = _json_offset(data, offset)
        if data[offset:offset + 1] == closing:
            break
        if data[offset:offset + 1] != b',':
            raise ValueError('Invalid Lean receipt JSON separator')
        offset = _json_offset(data, offset + 1)
    return result, offset + 1


def _receipt_view(path, expected):
    # Hash and parse the same snapshot even if another process changes the source.
    hasher = hashlib.sha256()
    with path.open('rb') as source, tempfile.TemporaryFile() as snapshot:
        for chunk in iter(lambda: source.read(1 << 20), b''):
            hasher.update(chunk)
            snapshot.write(chunk)
        if hasher.hexdigest() != expected:
            raise ValueError('Evidence file changed: ' + str(path))
        snapshot.flush()
        with mmap.mmap(snapshot.fileno(), 0, access=mmap.ACCESS_READ) as data:
            receipt, end = _json_projection(data, _json_offset(data, 0), _RECEIPT_VIEW)
            if not isinstance(receipt, dict) or _json_offset(data, end) != len(data):
                raise ValueError('Invalid Lean receipt')
    return path, receipt


def _memory_size(value):
    total, seen, pending = 0, set(), [value]
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        total += sys.getsizeof(item)
        if total > _BOUND_CACHE_LIMIT:
            return total
        if isinstance(item, dict):
            pending.extend(item.keys()); pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            pending.extend(item)
    return total


def read_bound_json(root, name, expected=None):
    path = data_path(root, name)
    key = (str(path.resolve()), expected)
    with _BOUND_CACHE_LOCK:
        cached = _BOUND_CACHE.get(key) if expected is not None else None
    if cached is not None:
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            with _BOUND_CACHE_LOCK:
                _BOUND_CACHE.pop(key, None)
            raise ValueError('Evidence file changed: ' + str(name))
        with _BOUND_CACHE_LOCK:
            if key in _BOUND_CACHE:
                _BOUND_CACHE.move_to_end(key)
        return path, copy.deepcopy(cached[0])
    data = path.read_bytes()
    if expected is not None and hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('Evidence file changed: ' + str(name))
    value = json.loads(data.decode('utf-8'))
    if expected is not None and len(data) <= _BOUND_CACHE_LIMIT:
        size = _memory_size(value)
        if size <= _BOUND_CACHE_LIMIT:
            with _BOUND_CACHE_LOCK:
                _BOUND_CACHE[key] = (value, size)
                _BOUND_CACHE.move_to_end(key)
                while len(_BOUND_CACHE) > 2 or sum(item[1] for item in _BOUND_CACHE.values()) > _BOUND_CACHE_LIMIT:
                    _BOUND_CACHE.popitem(last=False)
            return path, copy.deepcopy(value)
    return path, value


def review_bindings(record):
    return {key: record[key] for key in ('fact_content_sha256', 'source_sha256', 'receipt_sha256', 'theorem')}


def check_review_binding(review, record):
    if (review.get('method') != 'model_correspondence_review'
            or review.get('bindings') != review_bindings(record)):
        raise ValueError('Review does not bind this fact, source, declaration and execution receipt')
    if review.get('coverage') != record['correspondence'].get('coverage'):
        raise ValueError('Correspondence coverage differs from the bound review')


def association_record(root, outer):
    """Resolve the original record and artifact locations without opening any artifact."""
    if not isinstance(outer, dict):
        raise ValueError('Invalid formal association')
    archive = outer.get('archive')
    if archive:
        if not isinstance(archive, dict) or outer.get('schema_version') != 3:
            raise ValueError('Unsupported archived association wrapper')
        expected = archive['association_sha256']
        if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
            raise ValueError('Archived association requires its original SHA-256')
        _, record = read_bound_json(root, archive['association_file'], expected)
        if not isinstance(record, dict):
            raise ValueError('Invalid original formal association')
        for key in ('fact_id', 'fact_content_sha256'):
            if key in outer and outer[key] != record.get(key):
                raise ValueError('Archive association binding differs: ' + key)
    else:
        record = outer
    correspondence = outer.get('correspondence') or record.get('correspondence') or {}
    if not isinstance(correspondence, dict):
        raise ValueError('Invalid correspondence description in formal association')
    locations = archive or record
    files = {key: locations.get(key) for key in ('source', 'receipt_file')}
    files['review_file'] = (archive.get('review_file') if archive and not outer.get('correspondence')
                            else correspondence.get('review_file'))
    if archive:
        files['origin_root'] = archive['origin_root']
    return {**record, 'correspondence': correspondence}, files


def check_receipt_binding(root, record, files, receipt):
    """Compare the selected receipt to its record without inspecting sources, imports or reviews."""
    if not isinstance(receipt, dict):
        raise ValueError('Invalid formal execution receipt')
    if 'origin_root' in files:
        origin = Path(files['origin_root'])
        source, result = (origin / record['source']).resolve(), (origin / record['receipt_file']).resolve()
        mismatch = 'Archived receipt original paths disagree with its association'
    else:
        source, result = data_path(root, files['source']), data_path(root, files['receipt_file'])
        mismatch = 'Receipt source/result paths do not match the association'
    if Path(receipt['source']).resolve() != source or Path(receipt['result']).resolve() != result:
        raise ValueError(mismatch)
    for key in ('status', 'source_sha256', 'theorem', 'declaration', 'axioms', 'checked_at', 'lean_version'):
        if receipt.get(key) != record.get(key):
            raise ValueError('Receipt and association disagree: ' + key)


def load_receipt_snapshot(root: Path, locator: dict[str, Any], *, _preloaded=None, view=False):
    """Validate exact stored bytes; relocation is explicit, never guessed."""
    if locator.get('schema_version') not in {1, 2, 3}:
        raise ValueError('Unsupported dependency locator format')
    archive = locator.get('archive')
    original = locator
    if archive:
        if locator.get('schema_version') != 3:
            raise ValueError('Unsupported archived graph wrapper')
        _, original = read_bound_json(root, archive['record_file'], archive['record_sha256'])
        if original['graph_id'] != locator['graph_id']:
            raise ValueError('Archived graph identity differs from its locator')
        for key in ('receipt_sha256', 'source_sha256', 'theorem'):
            if locator.get(key) != original.get(key):
                raise ValueError('Archived graph binding differs: ' + key)
    if (original.get('schema_version') not in {1, 2, 3}
            or original.get('origin') not in {'lean_proof_term_export', 'lean_declaration_export'}
            or graph_id(original['receipt_sha256']) != locator['graph_id']):
        raise ValueError('Unsupported dependency evidence or inconsistent graph identity')
    source = data_path(root, locator['source'])
    if _preloaded is not None:
        receipt_path, receipt = _preloaded
    elif view and 'graph' not in original:
        receipt_path, receipt = _receipt_view(data_path(root, locator['receipt_file']), original['receipt_sha256'])
    else:
        receipt_path, receipt = read_bound_json(root, locator['receipt_file'], original['receipt_sha256'])
    lean_evidence.require_publication(receipt, receipt_path=receipt_path, receipt_sha256=original['receipt_sha256'])
    if archive:
        origin = Path(archive['origin_root'])
        expected_source, expected_result = (origin / original['source']).resolve(), (origin / original['receipt_file']).resolve()
    else:
        expected_source, expected_result = source, receipt_path
    if Path(receipt['source']).resolve() != expected_source or Path(receipt['result']).resolve() != expected_result:
        raise ValueError('Receipt original source/result paths disagree with its snapshot')
    graph = receipt.get('dependencies')
    if (receipt.get('status') not in {'checked', 'verified', 'formalized'} or not graph
            or (receipt.get('status') == 'checked' and
                (receipt.get('mode') != 'declaration' or receipt.get('proof_status') != 'not_checked'))
            or (receipt.get('mode') == 'declaration' and
                (receipt.get('status') != 'checked' or receipt.get('proof_status') != 'not_checked'))
            or graph.get('complete') is not True
            or receipt.get('theorem') != original['theorem']
            or receipt.get('source_sha256') != original['source_sha256']
            or ('graph' in original and original['graph'] != graph)):
        raise ValueError('Dependency catalog differs from its actual Lean execution')
    if receipt.get('mode') == 'declaration':
        roots = [node for node in graph.get('nodes', []) if node.get('name') == receipt.get('theorem')]
        if graph.get('root') != receipt.get('theorem') or len(roots) != 1 or receipt.get('root_declaration') != roots[0]:
            raise ValueError('Declaration root differs from its actual dependency export')
    # The index is rebuildable and cannot be the authority for execution time.
    # Every caller ranks and displays only the date from the byte-checked receipt.
    locator['checked_at'] = receipt['checked_at']
    return original, receipt, graph


def read_exact_snapshot(root: Path, graph_id: str, locator_hint, *, view=False):
    """Read one original receipt and check its source and graph bindings."""
    root = Path(root).resolve()
    if not re.fullmatch(r'[0-9a-f]{24}', graph_id):
        raise ValueError('Invalid graph_id')
    if not isinstance(locator_hint, dict):
        raise ValueError('An exact receipt locator is required')
    try:
        sha = locator_hint['receipt_sha256']
        if not re.fullmatch(r'[0-9a-f]{64}', sha) or lean_evidence.graph_id(sha) != graph_id:
            raise ValueError('Locator hint does not match graph identity')
        if view:
            path, receipt = _receipt_view(data_path(root, locator_hint['receipt_file']), sha)
        else:
            path, receipt = read_bound_json(root, locator_hint['receipt_file'], sha)
        locator = {'schema_version':3, 'graph_id':graph_id,
                   'origin':'lean_declaration_export' if receipt.get('mode') == 'declaration' else 'lean_proof_term_export',
                   'receipt_file':str(path.relative_to(root)), 'receipt_sha256':sha,
                   'source':locator_hint['source'], 'source_sha256':locator_hint['source_sha256'],
                   'theorem':receipt['theorem'], 'checked_at':receipt['checked_at']}
        original, receipt, graph = load_receipt_snapshot(root, locator, _preloaded=(path, receipt))
        return locator, original, receipt, graph
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError('Bound receipt locator is invalid or unavailable') from exc


def snapshot_status(root, locator, receipt=None, original=None):
    try:
        if receipt is None or original is None:
            original, actual, _ = load_receipt_snapshot(root, locator)
        else:
            actual = receipt
        if lean_evidence.digest(data_path(root, locator['source'])) != original['source_sha256']:
            raise ValueError('Lean source changed')
        if original.get('schema_version') == 1 or actual.get('schema_version') != 2:
            return {'level': 'historical', 'status': 'legacy_evidence', 'freshness': 'untracked_legacy',
                    'reason': 'Historical export retained; complete import fingerprints require rechecking'}
        lean_evidence.validate(actual, receipt_path=data_path(root, locator['receipt_file']),
                               receipt_sha256=original['receipt_sha256'])
        return {'level': 'formal', 'status': ('checked' if actual.get('status') == 'checked' else 'verified'), 'freshness': 'valid',
                'scope': 'formal_declarations_and_references', 'model_reviewed': False,
                'natural_language_correspondence': 'not_checked',
                'root_proof_status': actual.get('proof_status'),
                'axioms_scope': ('not_checked' if actual.get('status') == 'checked' else 'root_dependency_closure'),
                'axioms': actual.get('axioms')}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {'level': 'unverified', 'status': 'stale', 'freshness': 'stale', 'reason': str(exc)}


def node_proof(node, status):
    if status not in {'checked', 'verified'}:
        return status
    if node.get('is_statement_definition'):
        return 'unproved'
    if node.get('is_proposition') is False:
        return 'not_applicable'
    if status == 'checked':
        return 'not_checked'
    if node.get('has_proof'):
        return 'verified'
    if node.get('kind') == 'constructor' and node.get('is_proposition'):
        return 'kernel_constructor'
    if node.get('kind') == 'axiom' and node.get('is_proposition'):
        return 'foundation_axiom'
    return 'not_applicable'


def resolved_declaration(node, graph, receipt):
    """A referenced external boundary shell is not an independently resolved declaration."""
    if not isinstance(node.get('name'), str) or not isinstance(node.get('statement'), str) or not node['statement'].strip():
        return False
    if node.get('external'):
        return (node.get('name') == graph.get('root') == receipt.get('theorem')
                and receipt.get('root_declaration') == node
                and bool(node.get('module')) and node.get('module') != '<current-source>')
    return True

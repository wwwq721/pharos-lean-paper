"""Bounded operational diagnostics, kept outside the mathematical journals."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISLNK
import time
from uuid import uuid4

from pharos.core._util import atomic_text, data_path
from pharos.platform import file_lock

LOCATION = 'diagnostics/lean-failures.json'
_MAX_ENTRIES = 128
_MAX_BYTES = 384 * 1024
_MAX_AGE = timedelta(days=30)
_PROTECTED_PATHS = ('result', 'committed_receipt', 'retained_candidate', 'existing_result_file')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _sha(value):
    return hashlib.sha256(_json(value).encode('utf-8')).hexdigest()


def _text(value, limit=1200):
    if not isinstance(value, str):
        return ''
    data = value.encode('utf-8', errors='replace')
    if len(data) <= limit:
        return value
    return data[:limit - 3].decode('utf-8', errors='ignore') + '…'


def _error_output(value):
    if not isinstance(value, str):
        return ''
    lines = value.splitlines()
    errors = [i for i, line in enumerate(lines) if re.search(r'(?:^|:\s)error:', line, re.IGNORECASE)]
    if not errors or len(value.encode('utf-8', errors='replace')) <= 1200:
        return _text(value)
    selected = set(errors[:4])
    selected.update(i + 1 for i in errors[:4] if i + 1 < len(lines))
    return _text('\n'.join(lines[i] for i in sorted(selected)))


def _entries(path, now):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return []
    report = json.loads(raw)
    if report.get('schema_version') != 1 or not isinstance(report.get('entries'), list):
        raise ValueError('Unrecognized Lean diagnostics file')
    cutoff = (now - _MAX_AGE).isoformat(timespec='microseconds')
    return [row for row in report['entries'] if row['last_at'] >= cutoff]


def _plain_file(path):
    """Check a slot without resolving a Windows file another writer locked."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path
    if S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError('Lean diagnostic files must not be links')
    return path


def _location(root):
    location = Path(LOCATION)
    return data_path(root, location.parent) / location.name


def _environment(receipt):
    """Use only stamps already observed by the check itself."""
    fingerprint = receipt.get('target_input_fingerprint')
    if not fingerprint or receipt.get('environment_check_failure'):
        return None
    # Standalone files or partial probes do not certify the target's imports.
    return _sha([fingerprint, receipt.get('argument_resolution'), receipt.get('literal_includes')])


def _output_identity(receipt):
    output = []
    for key in ('error', 'stderr', 'stdout'):
        value = receipt.get(key) or ''
        for name, path in receipt.get('diagnostic_transient_paths', {}).items():
            for spelling in (str(path), Path(path).as_posix()):
                value = value.replace(spelling, f'<{name}>')
            if name in {'check_source', 'export_file'}:
                value = value.replace(Path(path).name, f'<{name}>')
        output.append(value)
    return [*output, receipt.get('returncode')]


def record(root: Path, receipt: dict, status: str, *, source: str, theorem: str,
           mode: str, paper_only: bool, caller: str = '', scope: dict | None = None,
           deadline: float | None = None) -> dict:
    """Return a stable entry locator or report why an operational write failed."""
    if any(receipt.get(key) for key in _PROTECTED_PATHS):
        return {}
    try:
        root = root.resolve()
        path = _location(root)
        lock = _plain_file(path.with_name(path.name + '.lock'))
        task_id = None
        if re.fullmatch(r'[a-f0-9]{24}', caller) and data_path(root, f'tasks/{caller}/task.json').is_file():
            task_id = caller
        failure = receipt.get('error_detail') or {}
        interrupted = (receipt.get('timings') or {}).get('interrupted_stage') or {}
        stage = failure.get('stage') or interrupted.get('stage') or 'lean_execution'
        environment = _environment(receipt)
        diagnostic = _output_identity(receipt)
        scope = scope or {}
        key = _sha([task_id, source, theorem, mode, paper_only, scope, receipt['source_sha256'],
                    environment, status, stage, interrupted.get('module'), diagnostic]) if environment else None
        stop = time.monotonic() + 0.5
        with file_lock(lock, deadline=min(stop, deadline) if deadline is not None else stop) as acquired:
            if not acquired:
                raise TimeoutError('Lean diagnostic store is busy')
            now = datetime.now(timezone.utc)
            timestamp = now.isoformat(timespec='microseconds')
            rows = _entries(_plain_file(path), now)
            row = next((row for row in rows if key is not None and row.get('key') == key), None)
            if row is None:
                row = {'id': uuid4().hex, 'key': key, 'task_id': task_id,
                       'source': _text(source, 768), 'theorem': _text(theorem, 384),
                       'mode': mode, 'paper_only': paper_only,
                       'scope': {name: _text(value, 384) for name, value in scope.items() if value is not None},
                       'source_sha256': receipt.get('source_sha256'), 'environment_sha256': environment,
                       'stage': _text(stage, 128), 'module': _text(interrupted.get('module'), 256),
                       'status': status, 'message': _text(receipt.get('error')),
                       'output': _error_output('\n'.join(filter(None, (receipt.get('stderr'), receipt.get('stdout'))))),
                       'first_at': timestamp, 'count': 0}
            else:
                rows.remove(row)
            row.update(last_at=timestamp, count=row['count'] + 1)
            rows.append(row)
            rows = rows[-_MAX_ENTRIES:]
            while True:
                encoded = _json({'schema_version': 1, 'entries': rows}) + '\n'
                if len(encoded.encode('utf-8')) <= _MAX_BYTES:
                    break
                rows.pop(0)
            atomic_text(path, encoded)
        return {'diagnostic': {'path': LOCATION, 'id': row['id'], 'count': row['count']}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {'diagnostic_error': _text(str(exc), 512)}


def task_diagnostics(root: Path, task_id: str):
    """Read recent entries from the same bounded store used by independent checks."""
    try:
        rows = _entries(_plain_file(_location(root.resolve())), datetime.now(timezone.utc))
        return [row for row in rows if row.get('task_id') == task_id]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {'error': _text(str(exc), 512)}


def compact_receipt(receipt):
    fields = ('schema_version', 'mode', 'status', 'source', 'project', 'result', 'theorem',
              'source_sha256', 'lean_toolchain', 'lean_version', 'returncode', 'checked_at',
              'proof_status', 'runner', 'error_detail', 'axioms', 'environment_check_failure',
              'build_configuration_sha256')
    public = {name: receipt[name] for name in fields if name in receipt}
    public.update(error=_text(receipt.get('error')), stderr=_error_output(receipt.get('stderr')),
                  stdout=_error_output(receipt.get('stdout')))
    timings = receipt.get('timings') or {}
    public['timings'] = {name: timings[name] for name in ('elapsed_seconds', 'interrupted_stage')
                         if name in timings}
    return public

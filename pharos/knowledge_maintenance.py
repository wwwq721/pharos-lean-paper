"""Operator-only inventory and staging of retired knowledge-store files."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from pharos.data_publication import write_record
from pharos.maintenance import DataAccess, linked_root


RECEIPTS = Path('formal/receipts')
RECEIPT_NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*\.json\Z')
STATUS = re.compile(rb'"status"\s*:\s*"([a-z_]+)"')
TEXT_EVIDENCE = {'.json', '.jsonl', '.md', '.tex', '.lean', '.txt', '.log'}
PRIVATE = {'.git', '.codex', '.codex-home', '.claude', '.lake', '__pycache__',
           '.aws', 'sessions', 'auth', 'credentials'}


def _real(path: Path, base: Path | None = None) -> Path:
    path = Path(os.path.abspath(path))
    if base is not None and not path.is_relative_to(base):
        raise ValueError(f'Path leaves the authorized directory: {path}')
    limit = base if base is not None else Path(path.anchor)
    for item in (path, *path.parents):
        if linked_root(item):
            raise ValueError(f'A link is outside the knowledge maintenance scope: {item}')
        if item == limit:
            break
    path.lstat()
    return path


def _files(directory: Path, *, text=False):
    """Return regular files without entering linked or private directories."""
    pending = [directory]
    while pending:
        path = pending.pop()
        if linked_root(path):
            continue
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            pending.extend(p for p in path.iterdir() if p.name.lower() not in PRIVATE)
        elif stat.S_ISREG(info.st_mode) and (
            not text or (path.suffix.lower() in TEXT_EVIDENCE and
                         not path.name.lower().startswith(('auth.', 'credentials.', 'token.')))
        ):
            yield path


def _digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _receipt_file(root: Path, name: str) -> Path:
    if not RECEIPT_NAME.fullmatch(name) or name.endswith('.commit.json'):
        raise ValueError('Choose a single receipt filename in formal/receipts')
    path = _real(root / RECEIPTS / name, root)
    if not path.is_file():
        raise ValueError(f'Expected a regular receipt: {name}')
    return path


def inventory(root: Path, compare=()) -> dict:
    """Read file sizes and statuses without starting Lean, a model or a task."""
    root = _real(root)
    totals = {}
    for directory in ('fact_graph', 'global_memory', 'notes', 'tasks', 'papers',
                      'blueprint', 'lean', 'formal', '知识整理'):
        folder = root / directory
        if not folder.is_dir():
            continue
        sizes = [path.stat().st_size for path in _files(folder)]
        totals[directory] = {'files': len(sizes), 'bytes': sum(sizes)}
    receipts = []
    directory = root / RECEIPTS
    if directory.is_dir():
        _real(directory, root)
        for path in sorted(directory.iterdir()):
            if linked_root(path) or not path.is_file() or not RECEIPT_NAME.fullmatch(path.name):
                continue
            with path.open('rb') as stream:
                match = STATUS.search(stream.read(16384))
            receipts.append({'name': path.name, 'bytes': path.stat().st_size,
                             'status': match.group(1).decode('ascii') if match else 'unknown'})
    shared = {}
    for name in dict.fromkeys(compare):
        receipt = json.loads(_receipt_file(root, name).read_bytes())
        payload = (receipt.get('owned_build') or {}).get('inventories')
        if not payload:
            continue
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                             separators=(',', ':')).encode('utf-8')
        key = hashlib.sha256(encoded).hexdigest()
        shared.setdefault(key, {'bytes_per_copy': len(encoded), 'receipts': []})['receipts'].append(name)
    access = DataAccess(root)
    committed = sorted(access.control.glob('*.committed.json'), key=lambda p: p.stat().st_mtime_ns)
    rollback = None
    if committed:
        state = json.loads(committed[-1].read_bytes())
        old = Path(state['old'])
        rollback = {'transaction': state['id'], 'previous_directory': str(old),
                    'previous_present': old.is_dir()}
    return {'root': str(root), 'sizes': totals, 'receipts': receipts,
            'repeated_inventories': [entry for entry in shared.values() if len(entry['receipts']) > 1],
            'last_rollback': rollback}


def _reference_files(root: Path, extra_roots):
    # These are the source-of-truth paths for research data, correspondence,
    # frozen reviews, build evidence and task materials.
    roots = [root / name for name in ('formal', 'fact_graph', 'global_memory',
                                     'tasks', 'papers', 'blueprint', 'notes', '知识整理')]
    roots.extend(extra_roots)
    seen = set()
    for directory in roots:
        if not directory.exists():
            continue
        for path in _files(_real(directory), text=True):
            if path not in seen:
                seen.add(path)
                yield path


def _search(path: Path, needles: tuple[bytes, ...]) -> bool:
    carry = b''
    overlap = max(map(len, needles)) - 1
    with path.open('rb') as stream:
        while chunk := stream.read(4 << 20):
            data = (carry + chunk).lower()
            if any(needle in data for needle in needles):
                return True
            carry = data[-overlap:]
    return False


def _stamp(path: Path) -> tuple:
    metadata = path.lstat()
    return metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns


def _reference_state(root, candidate, extras, needles=None):
    stamps = {}
    references = []
    for path in _reference_files(root, extras):
        if path == candidate:
            continue
        stamps[str(path)] = _stamp(path)
        if needles is not None and _search(path, needles):
            references.append(str(path))
    return stamps, sorted(references)


def _plan(root, name, extra_roots) -> tuple[dict, dict]:
    root = _real(root)
    extras = tuple(_real(Path(path)) for path in extra_roots)
    path = _receipt_file(root, name)
    original = _stamp(path)
    fingerprint = _digest(path)
    payload = json.loads(path.read_bytes())
    compiled = payload.get('owned_build') or {}
    reasons = []
    if payload.get('status') != 'error' or payload.get('proof_status') == 'verified':
        reasons.append('proof_or_nonfailure')
    if payload.get('publication_protocol') or list(path.parent.glob(path.name + '.*.commit')):
        reasons.append('committed_evidence')
    if (payload.get('new_load_inventory_groups') or
            any(isinstance(row, dict) and row.get('returncode') == 0
                for row in compiled.get('modules', []))):
        reasons.append('recorded_compilation')
    # Graph, review and reuse records bind their evidence by file name or digest.
    # Include the bare receipt identifier for historical task records as well.
    needles = tuple(value.lower().encode('ascii')
                    for value in (name, path.stem, fingerprint))
    stamps, references = _reference_state(root, path, extras, needles)
    if references:
        reasons.append('referenced')
    stages = payload.get('timings') or {}
    information = {
        'source': str(payload.get('source') or '')[:1024],
        'theorem': str(payload.get('theorem') or '')[:256],
        'stage': str(stages.get('interrupted_stage') or '')[:512],
        'error': str(payload.get('error') or '')[:2048],
    }
    plan = {'root': str(root), 'name': name, 'sha256': fingerprint, 'bytes': path.stat().st_size,
            'reference_roots': [str(p) for p in extras], 'references': references,
            'reasons': reasons, 'eligible': not reasons, 'diagnostic': information}
    encoded = json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    plan['plan_sha256'] = hashlib.sha256(encoded).hexdigest()
    if _stamp(path) != original:
        raise ValueError('The receipt changed during preview')
    stamps[str(path)] = original
    return plan, stamps


def preview(root: Path, name: str, extra_roots=()) -> dict:
    return _plan(root, name, extra_roots)[0]


def stage(root: Path, name: str, extra_roots, expected: str, destination: Path) -> dict:
    """Move a reviewed unneeded failure and preserve its small operator record."""
    root = _real(root)
    plan, stamps = _plan(root, name, extra_roots)
    if plan['plan_sha256'] != expected or not plan['eligible']:
        raise ValueError('Current evidence differs from the approved eligible preview')
    path = _receipt_file(root, name)
    destination = _real(destination)
    if path.is_relative_to(destination) or destination.is_relative_to(root):
        raise ValueError('Choose an existing staging directory outside the research root')
    from pharos.publication_windows import local_volume
    if local_volume(path.parent) != local_volume(destination):
        raise ValueError('Use a staging directory on the same NTFS volume')
    target = destination / path.name
    access = DataAccess(root)
    record = access.control / f"receipt-retirement-{plan['sha256']}.json"
    result = {**plan, 'original': str(path), 'staged': str(target)}
    with access.lock('publisher.lock', exclusive=True, blocking=False), \
            access.lock(access.request_lock, exclusive=True, blocking=False):
        if access.paused():
            raise ValueError('Data publication is already in progress')
        _real(destination)
        path = _receipt_file(root, name)
        current, _ = _reference_state(root, path, tuple(Path(p) for p in plan['reference_roots']))
        current[str(path)] = _stamp(path)
        if current != stamps:
            raise ValueError('Research files changed during preview; inspect the new plan')
        if os.path.lexists(target):
            raise ValueError('A stage destination already exists')
        pending = {**result, 'state': 'prepared'}
        if os.path.lexists(record):
            if json.loads(_real(record, access.control).read_bytes()) != pending:
                raise ValueError('A different retirement record already exists')
        else:
            write_record(record, pending)
        path.rename(target)
        if _stamp(target) != stamps[str(path)]:
            raise ValueError('The staged file identity changed; consult the prepared record')
        write_record(record, {**result, 'state': 'staged'})
    return {**result, 'state': 'staged'}


def verify_stage(root: Path, fingerprint: str) -> dict:
    """Read and verify the exact staged file without restoring or deleting it."""
    if not re.fullmatch(r'[0-9a-f]{64}', fingerprint):
        raise ValueError('Expected the retired receipt file checksum')
    root = _real(root)
    control = DataAccess(root).control
    record = _real(control / f'receipt-retirement-{fingerprint}.json', control)
    result = json.loads(record.read_bytes())
    target = _real(Path(result['staged']))
    if (result['root'] != str(root) or result['sha256'] != fingerprint
            or os.path.lexists(result['original']) or _digest(target) != fingerprint):
        raise ValueError('The staged receipt does not match the original')
    return {**result, 'verified': True, 'stage_observed': True}


def _stored_bytes(path: Path) -> int:
    import ctypes
    from ctypes import wintypes

    measure = ctypes.WinDLL('kernel32', use_last_error=True).GetCompressedFileSizeW
    measure.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD))
    measure.restype = wintypes.DWORD
    upper = wintypes.DWORD()
    ctypes.set_last_error(0)
    lower = measure(str(path), ctypes.byref(upper))
    if lower == 0xFFFFFFFF and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    return (upper.value << 32) | lower


def compact(root: Path, name: str, expected: str) -> dict:
    """Change NTFS storage only, with the receipt path and original bytes pinned."""
    import subprocess

    from pharos.publication_windows import local_volume

    root = _real(root)
    path = _receipt_file(root, name)
    local_volume(path.parent)
    access = DataAccess(root)
    with access.lock('publisher.lock', exclusive=True, blocking=False), \
            access.lock(access.request_lock, exclusive=True, blocking=False):
        if access.paused():
            raise ValueError('Data publication is already in progress')
        path = _receipt_file(root, name)
        if path.stat().st_nlink != 1 or _digest(path) != expected:
            raise ValueError('Inspect the file digest and any other hard-linked locations first')
        stamp = _stamp(path)
        before = _stored_bytes(path)
        already_compact = path.stat().st_file_attributes & stat.FILE_ATTRIBUTE_COMPRESSED
        if not already_compact:
            executable = Path(os.environ['SystemRoot']) / 'System32' / 'compact.exe'
            subprocess.run([str(executable), '/C', '/F', '/Q', str(path)],
                           capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if (_stamp(path) != stamp or _digest(path) != expected
                or not path.stat().st_file_attributes & stat.FILE_ATTRIBUTE_COMPRESSED):
            raise ValueError('Could not confirm byte-identical compression of the original')
        after = _stored_bytes(path)
    return {'name': name, 'sha256': expected, 'path': str(path), 'logical_bytes': stamp[2],
            'before_bytes': before, 'after_bytes': after, 'saved_bytes': before - after}

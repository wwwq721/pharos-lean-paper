"""Cooperative, recoverable publication of reviewed research material.

Protocol 2 excludes Pharos and participating writers through access leases,
maintenance records and content checks. It does not police unrelated apps.
Protocol 1 ACL recovery remains available only for existing legacy obligations.
"""
from contextlib import contextmanager
from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import socket
import uuid

from pharos.maintenance import DataAccess, linked_root
from pharos.publication_inventory import generation, validate_lean_attachments


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError('Supply the reviewed lowercase SHA256')
    return value


def _real(path):
    path = Path(path).absolute()
    if path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError('An existing real directory with no link ancestors is required')
    return path


def write_record(path, value):
    import win32file
    path = Path(path)
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    with tmp.open('xb') as stream:
        stream.write(json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2).encode('utf-8'))
        stream.flush()
        os.fsync(stream.fileno())
    win32file.MoveFileEx(str(tmp), str(path), 0x1 | 0x8)


def snapshot(root):
    from pharos.publication_windows import identity
    root = _real(root)
    files, complete = generation(root, complete=True)
    # Reproduce the converter's original format from the same file bytes.
    import hashlib
    converted = {name: entry for name, entry in files.items()
                 if entry.get('type') != 'directory' and '.git' not in [p.lower() for p in Path(name).parts]}
    def fingerprint(entries):
        serialized = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
        return hashlib.sha256(serialized).hexdigest()
    migration_sha = fingerprint(converted)
    converted.pop('blueprint/migration.json', None)
    return {'identity': identity(root), 'complete_sha256': complete,
            'migration_sha256': migration_sha, 'migration_output_sha256': fingerprint(converted), 'entries': len(files)}


def checked_migration(root, source_sha):
    summary = json.loads((Path(root) / 'blueprint/migration.json').read_bytes())
    validation = summary.get('validation', {})
    if (summary.get('knowledge_schema_version') != '3'
            or summary.get('needs_final_manifest_reconciliation') is not False
            or validation.get('current_full_input_generation_rechecked') is not True
            or validation.get('input_generation') != source_sha
            or summary.get('input_generation') != source_sha):
        raise ValueError('Full migrated input reconciliation is missing or stale')
    return summary


def check_tasks(root):
    for path in (Path(root) / 'tasks').glob('*/task.json'):
        task = json.loads(path.read_bytes())
        status = task['status']
        if status == 'pending' and task.get('execution') is None:
            continue
        if status == 'paused' and task.get('result_sha256'):
            continue
        if status not in ('completed', 'failed', 'cancelled'):
            raise ValueError('Resolve or drain outstanding task before publication: ' + str(path))


@contextmanager
def legacy_endpoint(pid, port):
    """First adoption of an unguarded IPv4 service. Never terminate a process."""
    import pywintypes
    import win32api
    import win32event
    if pid <= 0 or not 1 <= port <= 65535:
        raise ValueError('Supply the actual previous service PID and IPv4 port')
    try:
        process = win32api.OpenProcess(0x100000, False, pid)
    except pywintypes.error as exc:
        if exc.winerror != 87:  # ERROR_INVALID_PARAMETER: no such PID.
            raise
    else:
        try:
            if win32event.WaitForSingleObject(process, 0) != 0:
                raise ValueError('Previous unguarded service PID is still running')
        finally:
            process.Close()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserve:
        reserve.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        reserve.bind(('0.0.0.0', port))
        yield


class SourceProtection:
    """Proves a live scope in this process, never a serialized assertion."""
    def __init__(self, source, expected_generation, record):
        self.source = Path(source)
        self.expected = expected_generation
        self.record = record
        self.held = False

    def assert_held(self, *, source, expected_generation):
        if not self.held or Path(source).resolve() != self.source or expected_generation != self.expected:
            raise ValueError('No continuous cooperative source lease for this generation')

    def abort(self, *, reason, staging):
        write_record(self.record, {'reason': reason, 'staging': str(staging)})


class CooperativeBarrier:
    """Hold participating writers; never open a security handle or modify ACLs."""
    def __init__(self, already_locked):
        self.already_locked = Path(already_locked)

    @contextmanager
    def hold(self, *roots):
        from contextlib import ExitStack
        from pharos.publication_windows import identity
        with ExitStack() as stack:
            before = {}
            for root in sorted(set(map(Path, roots)), key=str):
                before[root] = identity(root)
                if root != self.already_locked:
                    stack.enter_context(DataAccess(root).lock('access.lock', exclusive=True, blocking=False))
            try:
                yield
            finally:
                for root, expected in before.items():
                    if identity(root) != expected:
                        raise ValueError('Cooperative publication directory identity changed: ' + str(root))


class Publication:
    def __init__(self, root):
        self.root = Path(root).absolute()
        _real(self.root.parent)
        self.access = DataAccess(self.root)

    def read(self):
        state = json.loads(self.access.marker.read_bytes())
        if (state.get('format') not in (1, 2) or state.get('protection_protocol', 1) not in (1, 2)
                or state['root'] != str(self.root) or not re.fullmatch('[0-9a-f]{32}', state['id'])):
            raise ValueError('Wrong data transaction')
        return state

    def save(self, state, phase):
        state['phase'] = phase
        write_record(self.access.marker, state)

    def begin(self, staging, source_sha, candidate_sha, *, previous=None):
        from pharos.publication_windows import identity, local_volume
        with self.access.lock('publisher.lock', exclusive=True, blocking=False):
            if self.access.paused():
                current = self.read()
                if (current['stage'] == str(Path(staging).absolute()) and current['source_sha'] == source_sha
                        and current['candidate_sha'] == candidate_sha and current.get('previous') == previous):
                    return current
                raise ValueError('Recover the pending transaction first')
            root, stage = _real(self.root), _real(staging)
            control = _real(self.access.control)
            if any(a.is_relative_to(b) for a,b in ((root,stage),(stage,root),(control,stage),(stage,control))):
                raise ValueError('The candidate must be outside the data and control roots')
            prior, incoming = identity(root), identity(stage)
            if prior[0] != incoming[0]:
                raise ValueError('Both generations must be on the same local volume')
            if local_volume(root) != local_volume(stage):
                raise ValueError('Source and staged generation must share a local NTFS volume')
            ident = uuid.uuid4().hex
            old = root.with_name(root.name + '.previous-' + ident)
            record = {'format': 2, 'protection_protocol': 2, 'layout': 'staged',
                      'root': str(root), 'stage': str(stage), 'old': str(old),
                      'id': ident, 'original_id': prior, 'candidate_id': incoming,
                      'source_sha': _sha(source_sha), 'candidate_sha': _sha(candidate_sha)}
            if previous:
                record['previous'] = dict(previous)
            with legacy_endpoint(**previous) if previous else nullcontext():
                self.save(record, 'preparing')
            return record

    @contextmanager
    def window(self, ident):
        from pharos.publication_windows import TreeBarrier
        with self.access.lock('publisher.lock', exclusive=True, blocking=False):
            record = self.read()
            if record['id'] != ident:
                raise ValueError('Transaction ID changed')
            # A historical PID can be reused. Once the cooperative protocol is
            # selected, admission leases are the boundary; old PID/port remain
            # provenance, not a recurring permission check.
            previous = record.get('previous') if record.get('protection_protocol', 1) == 1 else None
            with (legacy_endpoint(**previous) if previous else nullcontext(),
                  self.access.lock('access.lock', exclusive=True, blocking=True)):
                if record.get('protection_protocol', 1) == 2:
                    self._require_clear_legacy_acl(ident)
                    barrier = CooperativeBarrier(self.root)
                else:
                    barrier = TreeBarrier(self.access.control / (ident + '.acl.sqlite'))
                    barrier.restore()
                yield record, barrier

    def legacy_acl_status(self, ident):
        from pharos.publication_windows import TreeBarrier
        if not re.fullmatch('[0-9a-f]{32}', ident):
            raise ValueError('Invalid transaction ID')
        return TreeBarrier(self.access.control / (ident + '.acl.sqlite')).status()

    def _require_clear_legacy_acl(self, ident):
        report = self.legacy_acl_status(ident)
        if report['unresolved']:
            raise ValueError('Legacy ACL recovery is still required; no new ACL is applied: ' + json.dumps(report))
        return report

    def adopt_cooperative(self, ident, source_sha, current_sha):
        """Explicitly continue an already positioned v1 transaction as v2.

        Preserve the old identities, evidence and live maintenance phase. This
        records a changed protection contract, not activation or a new receipt.
        """
        with self.access.lock('publisher.lock', exclusive=True, blocking=False):
            state = self.read()
            if state['id'] != ident or state['phase'] != 'positioned':
                raise ValueError('Only an identified positioned transaction can adopt cooperative protection')
            with self.access.lock('access.lock', exclusive=True, blocking=True):
                self._require_position(state)
                report = self._require_clear_legacy_acl(ident)
                with CooperativeBarrier(self.root).hold(Path(state['old'])):
                    self._check(state['old'], _sha(source_sha))
                    if source_sha != state['source_sha']:
                        raise ValueError('The preserved original generation does not match the transaction')
                    self._check(self.root, _sha(current_sha))
                    check_tasks(self.root)
                    check_tasks(state['old'])
                    if state.get('protection_protocol', 1) == 2:
                        if state.get('protection_transition', {}).get('current_sha') != current_sha:
                            raise ValueError('Cooperative protection was already adopted for a different generation')
                        return state
                    state['protection_transition'] = {'from_format':state['format'], 'from_protocol':1,
                        'to_protocol':2, 'phase':state['phase'], 'source_sha':source_sha,
                        'current_sha':current_sha, 'legacy_acl':report,
                        'scope':'Pharos and participating writers; unrelated applications are outside this contract'}
                    state['format'] = 2
                    state['protection_protocol'] = 2
                    self.save(state, state['phase'])
                    return state

    def begin_edit(self, backup, source_sha, *, previous=None):
        """Maintenance in the existing root using an already reviewed backup.

        Routine Blueprint/source saves do not need this operation at all.
        Bulk schema changes can use it without moving either research tree.
        """
        from pharos.publication_windows import identity
        root, backup = _real(self.root), _real(backup)
        if root.is_relative_to(backup) or backup.is_relative_to(root):
            raise ValueError('The reviewed backup must be outside the active data root')
        with self.access.lock('publisher.lock', exclusive=True, blocking=False):
            if self.access.paused():
                raise ValueError('Recover the pending transaction first')
            with (legacy_endpoint(**previous) if previous else nullcontext(),
                  self.access.lock('access.lock', exclusive=True, blocking=True),
                  CooperativeBarrier(root).hold(backup)):
                self._check(root, _sha(source_sha))
                self._check(backup, source_sha)
                check_tasks(root)
                check_tasks(backup)
                ident = uuid.uuid4().hex
                state = {'format':2, 'protection_protocol':2, 'layout':'in_place', 'id':ident,
                    'root':str(root), 'old':str(backup),
                    'stage':str(root.with_name(root.name + '.withdrawn-' + ident)),
                    'source_sha':source_sha, 'candidate_sha':source_sha,
                    'original_id':identity(backup), 'candidate_id':identity(root)}
                if previous:
                    state['previous'] = dict(previous)
                self.save(state, 'positioned')
                return state

    @staticmethod
    def _at(path, expected):
        from pharos.publication_windows import identity
        try:
            return identity(path) == expected
        except FileNotFoundError:
            return False

    @staticmethod
    def _check(root, expected):
        result = snapshot(root)
        if result['complete_sha256'] != expected:
            raise ValueError('Reviewed data generation changed; both versions are retained: ' + str(root))
        return result

    def position(self, ident):
        from pharos.publication_windows import move_directory
        with self.window(ident) as (state, barrier):
            phase = state['phase']
            if phase not in ('preparing', 'moving', 'positioned'):
                raise ValueError('Position is unavailable for this phase: ' + phase)
            root, stage, old = self.root, Path(state['stage']), Path(state['old'])
            source_id, candidate_id = state['original_id'], state['candidate_id']
            if phase == 'positioned':
                self._require_position(state)
                return state
            if phase == 'preparing':
                with barrier.hold(root, stage):
                    source = self._check(root, state['source_sha'])
                    candidate = self._check(stage, state['candidate_sha'])
                    summary = checked_migration(stage, source['migration_sha256'])
                    if candidate['migration_output_sha256'] != summary.get('output_manifest_sha256'):
                        raise ValueError('Candidate does not match the full validated migration output')
                    check_tasks(root)
                    check_tasks(stage)
                self.save(state, 'moving')
            # Either move may already have completed before a process death.
            if self._at(root, source_id) and self._at(stage, candidate_id):
                move_directory(root, old, source_id)
            if self._at(old, source_id) and self._at(stage, candidate_id):
                move_directory(stage, root, candidate_id)
            self._require_position(state)
            with barrier.hold(old, root):
                self._check(old, state['source_sha'])
                self._check(root, state['candidate_sha'])
            self.save(state, 'positioned')
            return state

    def _require_position(self, state):
        if (not self._at(self.root, state['candidate_id'])
                or not self._at(state['old'], state['original_id'])
                or os.path.lexists(state['stage'])):
            raise ValueError('Unrecognized occupied or missing generation; keeping maintenance active')

    @contextmanager
    def source_guard(self, state, barrier, *also_hold):
        old = Path(state['old'])
        with barrier.hold(old, *also_hold):
            source = self._check(old, state['source_sha'])
            guard = SourceProtection(old, source['migration_sha256'],
                                     self.access.control / (state['id'] + '.abort.json'))
            guard.held = True
            try:
                yield guard
            finally:
                guard.held = False
                # Detect an accidental direct edit by a participating AI before
                # claiming the session completed. New acceptance results live
                # in the candidate root, never in the preserved original.
                self._check(old, state['source_sha'])

    def activate(self, ident, final_sha):
        with self.window(ident) as (state, barrier):
            if state['phase'] == 'committed':
                if _sha(final_sha) != state['active_sha']:
                    raise ValueError('A different generation has already been committed')
            elif state['phase'] == 'positioned':
                self._require_position(state)
                with self.source_guard(state, barrier, self.root) as guard:
                    self._check(self.root, _sha(final_sha))
                    check_tasks(self.root)
                    validate_lean_attachments(self.root)
                    if state.get('layout') != 'in_place':
                        summary = checked_migration(self.root, guard.expected)
                        guard.assert_held(source=state['old'], expected_generation=summary['input_generation'])
                    state['active_sha'] = final_sha
                    # All participating writers are excluded until this durable
                    # decision; later admitted research is preserved as new work.
                    self.save(state, 'committed')
            else:
                raise ValueError('Publication is unavailable for this phase')
            self._require_position(state)
            self._check(self.root, state['active_sha'])
            self._check(state['old'], state['source_sha'])
            return self._finish(state)

    def _finish(self, state):
        from pharos.publication_windows import pin_names
        from win32file import MoveFileEx
        suffix = ('.' + state['retention']) if state['phase'] == 'retained' else ''
        history = self.access.control / (state['id'] + suffix + '.' + state['phase'] + '.json')
        # Same-volume write-through, no overwrite. Removing the live marker
        # admits business calls only after the exclusive lease has been released.
        selected_new = state['phase'] == 'committed' or (state['phase'] == 'retained' and 'active_sha' in state)
        other = state['old'] if selected_new else state['stage']
        with pin_names(self.root, other):
            if selected_new:
                self._require_position(state)
            elif (not self._at(self.root, state['original_id']) or not self._at(other, state['candidate_id'])
                    or os.path.lexists(state['old'])):
                raise ValueError('The original generation has moved; maintaining the window')
            MoveFileEx(str(self.access.marker), str(history), 0x8)
        return state

    def rollback(self, ident, reviewed_sha=None):
        from pharos.publication_windows import move_directory
        if not re.fullmatch('[0-9a-f]{32}', ident):
            raise ValueError('Invalid transaction ID')
        with self.access.lock('publisher.lock', exclusive=True, blocking=False):
            if not self.access.paused():
                history = sorted(self.access.control.glob('*.committed.json'), key=lambda x:x.stat().st_mtime_ns)
                if not history or history[-1].name != ident + '.committed.json':
                    raise ValueError('Only the current published transaction can be rolled back')
                state = json.loads(history[-1].read_bytes())
                self._require_position(state)
                self.save(state, 'rollback_requested')
        with self.window(ident) as (state, barrier):
            root, stage, old = self.root, Path(state['stage']), Path(state['old'])
            original, candidate = state['original_id'], state['candidate_id']
            expected = state.get('withdrawn_sha', state.get('active_sha', state['candidate_sha']))
            if self._at(root, original) and self._at(stage, candidate) and not os.path.lexists(old):
                pass
            else:
                if self._at(root, candidate) and self._at(old, original):
                    with barrier.hold(root, old):
                        if state['phase'] == 'positioned':
                            # Unpublished private acceptance may have produced
                            # new receipts. Withdraw the entire tree, retaining
                            # every file and freezing the identity we move.
                            actual = snapshot(root)['complete_sha256']
                            if reviewed_sha is not None and actual != _sha(reviewed_sha):
                                raise ValueError('Reviewed candidate generation changed; both versions retained')
                            state['withdrawn_sha'] = expected = actual
                        elif reviewed_sha is not None and _sha(reviewed_sha) != expected:
                            raise ValueError('Only a positioned unpublished candidate may select its withdrawal SHA')
                        else:
                            self._check(root, expected)
                        self._check(old, state['source_sha'])
                        check_tasks(root)
                    self.save(state, 'rolling_back')
                    move_directory(root, stage, candidate)
                if self._at(old, original) and self._at(stage, candidate):
                    move_directory(old, root, original)
            if not self._at(root, original) or not self._at(stage, candidate) or os.path.lexists(old):
                raise ValueError('Unrecognized rollback layout; all versions retained')
            with barrier.hold(root, stage):
                self._check(stage, expected)
                self._check(root, state['source_sha'])
                self.save(state, 'old_positioned')
            # Explicit operator release after matching program/configuration.
            return state

    def finish_rollback(self, ident):
        with self.window(ident) as (state, barrier):
            if state['phase'] != 'old_positioned':
                raise ValueError('Verified restored generation required')
            if not self._at(self.root, state['original_id']) or not self._at(state['stage'], state['candidate_id']):
                raise ValueError('Unexpected rollback identity')
            with barrier.hold(self.root, state['stage']):
                self._check(self.root, state['source_sha'])
                self._check(state['stage'], state.get('withdrawn_sha', state.get('active_sha', state['candidate_sha'])))
                self.save(state, 'rolled_back')
            return self._finish(state)

    def retain(self, ident, reviewed_sha):
        """Withdraw a stale, unstarted migration or an unperformed rollback.
        The operator reviews the currently live generation including new work."""
        with self.window(ident) as (state, barrier):
            if state['phase'] in ('preparing', 'moving'):
                if (not self._at(self.root, state['original_id']) or os.path.lexists(state['old'])
                        or not self._at(state['stage'], state['candidate_id'])):
                    raise ValueError('The old generation must still be in its original location')
            elif state['phase'] == 'rollback_requested':
                self._require_position(state)
                committed = self.access.control / (ident + '.committed.json')
                if not committed.is_file() or json.loads(committed.read_bytes())['candidate_id'] != state['candidate_id']:
                    raise ValueError('Only an already committed live generation can retain new research')
            else:
                raise ValueError('Cannot withdraw an in-progress directory move')
            with barrier.hold(self.root):
                self._check(self.root, _sha(reviewed_sha))
                state['retained_sha'] = reviewed_sha
                state['retention'] = uuid.uuid4().hex
                self.save(state, 'retained')
            return self._finish(state)

    def recover(self, ident):
        if not re.fullmatch('[0-9a-f]{32}', ident):
            raise ValueError('Invalid transaction ID')
        if not self.access.paused():
            history = [p for p in self.access.control.glob(ident + '.*.json')
                       if p.name.split('.')[-2] in ('committed', 'rolled_back', 'retained')]
            if not history:
                raise ValueError('No pending transaction or completion receipt for this ID')
            return json.loads(max(history, key=lambda p:p.stat().st_mtime_ns).read_bytes())
        state = self.read()
        if state['id'] != ident:
            raise ValueError('Transaction ID changed')
        phase = state['phase']
        if phase == 'committed':
            return self.activate(ident, state['active_sha'])
        if phase in ('rollback_requested', 'rolling_back', 'old_positioned'):
            return self.rollback(ident)
        if phase in ('rolled_back', 'retained'):
            with self.window(ident) as (state, barrier):
                valid = state['candidate_id'] if phase == 'retained' and 'active_sha' in state else state['original_id']
                if state['phase'] != phase or not self._at(self.root, valid):
                    raise ValueError('Unexpected rollback decision or directory')
                return self._finish(state)
        return self.position(ident)

    @contextmanager
    def work(self, ident):
        """Private loopback HTTP uses the usual application contract while
        the public service, other publishers and original data stay excluded."""
        current = self.read()
        if current.get('protection_protocol', 1) != 2:
            raise ValueError('Legacy transaction requires explicit adopt-cooperative before ordinary private acceptance')
        with self.window(ident) as (state, barrier):
            if state['phase'] != 'positioned':
                raise ValueError('A positioned candidate is required for private acceptance')
            self._require_position(state)
            with self.source_guard(state, barrier):
                class OwnerAccess(DataAccess):
                    request_lock = 'private-access.lock'
                    available = True

                    def paused(inner):
                        return not inner.available or linked_root(inner.root)
                owner = OwnerAccess(self.root)
                try:
                    yield owner
                finally:
                    owner.available = False
                    # Wait for detached, already-admitted workers too.
                    with owner.lock(owner.request_lock, exclusive=True, blocking=True):
                        pass

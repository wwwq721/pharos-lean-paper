"""Run bounded local Lean checks in an existing Lake project.

Receipts distinguish an elaboration check from an audited theorem. This does
not prove that a Lean theorem matches any natural-language claim. The lexical
``sorry``/``axiom`` scan is conservative, not a security boundary.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from graphlib import TopologicalSorter
from pathlib import Path
from typing import Any

from pharos.platform import process_popen_kwargs, terminate_process_tree
from pharos.core._util import atomic_text
from pharos.integrations import lean_environment, lean_evidence

_AXIOM_DECL = re.compile(r"(?m)^\s*(?:(?:private|protected|unsafe|noncomputable)\s+)*axiom\b")
_UNSAFE_PROOF = re.compile(r"\b(?:sorry|admit)\b")
_ALLOWED_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
def _communicate_tree(args: list[str], *, timeout: float, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    """Run a command and terminate its complete process tree on timeout."""
    proc = subprocess.Popen(args, **kwargs, **process_popen_kwargs())
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        if os.name == "nt":
            # The platform helper waits up to five seconds per child. A large
            # Lake tree can therefore exceed the command timeout by minutes.
            # taskkill owns the recursive Windows tree walk; bound that wait too.
            try:
                killer = subprocess.Popen(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          **process_popen_kwargs())
            except OSError:
                killer = None
            if killer is not None:
                try:
                    killer.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    try:
                        killer.kill()
                    except OSError:
                        pass
                    try:
                        killer.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        pass
            try:
                proc.kill()
                proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
        else:
            terminate_process_tree(proc.pid, grace=0)
        # A descendant can inherit stdout/stderr and keep the pipe open after
        # the root process exits. Never let timeout cleanup wait on that pipe
        # forever; bound the drain, then close the local handles as a last resort.
        try:
            stdout, stderr = proc.communicate(timeout=2)
        except subprocess.TimeoutExpired as cleanup_exc:
            try:
                proc.kill()
            except OSError:
                pass
            for stream in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            try:
                proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
            stdout = cleanup_exc.output or exc.output or ""
            stderr = cleanup_exc.stderr or exc.stderr or ""
        raise subprocess.TimeoutExpired(args, timeout, output=stdout or exc.output,
                                        stderr=stderr or exc.stderr) from None
    return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


def _audit_axioms(stdout: str, theorem: str) -> tuple[bool, list[str] | None, str | None]:
    """Parse Lean's #print axioms output; any unrecognized form fails closed."""
    escaped = re.escape(theorem)
    no_axioms = re.fullmatch(rf"'{escaped}' does not depend on any axioms", stdout.strip())
    if no_axioms:
        return True, [], None
    match = re.fullmatch(rf"'{escaped}' depends on axioms: \[(.*?)\]", stdout.strip())
    if not match:
        return False, None, "Could not safely parse Lean #print axioms output"
    axioms = [part.strip() for part in match.group(1).split(",") if part.strip()]
    if not axioms and match.group(1).strip():
        return False, None, "Malformed Lean #print axioms list"
    unexpected = sorted(set(axioms) - _ALLOWED_AXIOMS)
    if unexpected:
        return False, axioms, "Theorem depends on disallowed axioms: " + ", ".join(unexpected)
    return True, axioms, None


def _source_module(source: Path, libraries: list[dict[str, Any]]) -> str | None:
    for library in libraries:
        root = Path(library['source_root'])
        if source.is_relative_to(root):
            module = '.'.join(source.relative_to(root).with_suffix('').parts)
            if lean_environment.owner(module, [library]):
                return module
    return None


def _remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise subprocess.TimeoutExpired('Pharos Lean check (including preparation and lock)', 0)
    return seconds


class _Timeline:
    def __init__(self, started, deadline):
        self.started = started
        self.deadline = deadline
        self.real_started = time.perf_counter()
        self.real_deadline = self.real_started + max(0,deadline-started)
        self.events = []
        self.interrupted = None
        self.history_reads = 0
        self.history_bytes = 0

    @contextlib.contextmanager
    def phase(self, name, **details):
        start = time.monotonic()
        event = {'stage': name, 'start_seconds': round(start - self.started, 3),
                 'outcome': 'running', **details}
        self.events.append(event)
        try:
            _remaining(self.deadline)
            yield event
            _remaining(self.deadline)
            event['outcome'] = 'error' if event.get('returncode') else 'completed'
            if event['outcome'] == 'error' and self.interrupted is None:
                self.interrupted = event
        except BaseException as exc:
            event['outcome'] = 'timeout' if isinstance(exc, subprocess.TimeoutExpired) else 'error'
            if self.interrupted is None:
                self.interrupted = event
            raise
        finally:
            event['elapsed_seconds'] = round(time.monotonic() - start, 3)

    def report(self):
        return {'stages': self.events, 'elapsed_seconds': round(time.monotonic() - self.started, 3),
                'receipt_reads': self.history_reads, 'receipt_bytes': self.history_bytes,
                'interrupted_stage': self.interrupted}


def _locator_path(directory):
    return _cache_file(directory, 'locators.json')


def _cache_file(directory, *parts):
    root = directory.resolve() / '.pharos-owned'
    candidate = root.joinpath(*parts)
    if not candidate.resolve().is_relative_to(root):
        raise ValueError('Build cache directory resolves outside its receipt directory')
    return candidate


def _read_locator(directory):
    try:
        data = json.loads(_locator_path(directory).read_bytes())
        if data.get('version') == 1 and isinstance(data.get('receipts'), dict):
            return data['receipts']
    except (OSError, ValueError, AttributeError):
        pass
    return {}


def _module_locators(receipt):
    return [[entry['module'], entry['input_fingerprint']]
            for entry in _certified_modules(receipt)
            if isinstance(entry, dict) and entry.get('returncode') == 0
            and isinstance(entry.get('module'), str) and isinstance(entry.get('input_fingerprint'), str)]


def _write_locators(directory, locators):
    atomic_text(_locator_path(directory), json.dumps({'version': 1, 'receipts': locators},
                                                     ensure_ascii=False, separators=(',', ':')))


def _write_failure(path, receipt, timeline, *, persist=True):
    receipt.setdefault('timings',{}).update(timeline.report())
    if path.exists():
        receipt['result'] = None
        receipt['existing_result_file'] = str(path)
        return receipt
    if not persist:
        receipt['result'] = None
        return receipt
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix=path.name+'.',suffix='.pending',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8',newline='\n') as out:
            json.dump(receipt,out,ensure_ascii=False,separators=(',',':'))
        try:
            os.link(name,path)
        except FileExistsError:
            receipt['existing_result_file'],receipt['result']=str(path),None
    finally:
        Path(name).unlink(missing_ok=True)
    return receipt


class _PublicationUnknown(Exception):
    """The irrevocable confirmation may be present. Never replace the original."""


def _publish_private(stage, path, deadline, timeline, protocol, roots, check_sets, git_root=None, alias_parents=(),guard=None):
    sha = lean_evidence.digest(stage)
    identity = stage.stat()
    witness = lean_evidence.publication_witness_path(path, protocol)
    linked = False
    made_witness = False
    watches = []
    reader = None
    failures = []
    permanent_attempt = False
    watcher = None
    # perf_counter is the high-resolution, system-wide Windows QPC. Convert the
    # shared monotonic deadline conservatively before handing it to another thread.
    cutoff, qpc_start = timeline.real_deadline, timeline.real_started

    def append_record(record):
        if guard is not None and record.get('scope')=='mathematical_evidence_only':
            guard.check()
        with witness.open('a', encoding='utf-8') as out:
            out.write(json.dumps(record)+'\n')

    def archive_observation():
        observation = watcher.confirmation
        header = witness.read_bytes()
        if len(header.splitlines()) != 3 or not header.endswith(b'\n'):
            raise ValueError('Incomplete Lean candidate observation records')
        suffix = (json.dumps(observation)+os.linesep).encode('ascii')
        for attempt in range(2):
            try:
                previous = witness.read_bytes()
                if previous == header:
                    append_record(observation)
                elif previous != header+suffix:
                    # An interrupted stream may have written a strict prefix.
                    # Complete those same bytes without touching an accepted record.
                    if not (header+suffix).startswith(previous) or len(previous)<len(header):
                        raise ValueError('Unexpected bytes in Lean candidate witness')
                    with witness.open('ab') as out:
                        out.write((header+suffix)[len(previous):])
            except OSError:
                pass
            try:
                lean_evidence.require_publication({'status':'verified','publication_protocol':protocol},path,sha)
                break
            except ValueError:
                if attempt or time.perf_counter() >= cutoff:
                    raise
        public = time.perf_counter()-qpc_start
        timeline.publication.update(candidate_observed_seconds=observation['candidate_observed_seconds'],
                                    usable_after_seconds=public,archived_after_seconds=public)

    def observe():
        nonlocal permanent_attempt
        try:
            while True:
                _remaining(deadline)
                try:
                    with path.open('rb') as visible:
                        if not os.path.samestat(identity, os.fstat(visible.fileno())) or visible.read(1) != b'{':
                            raise ValueError('The visible Lean receipt differs from the staged file')
                    break
                except PermissionError:
                    time.sleep(min(.001, _remaining(deadline)))
            elapsed = time.perf_counter() - qpc_start
            for changes in watches:
                changes.check()
            _remaining(deadline)
            # Until the separate public reader has observed all three complete rows
            # and the real original, these rows cannot authorize historical use.
            record = {'nonce':protocol['nonce'], 'receipt_sha256':sha,
                      'readable_seconds':elapsed, 'budget_seconds':cutoff-qpc_start,
                      'boot':lean_evidence.boot_identifier(), 'monotonic_deadline':deadline}
            append_record(record)
            if [json.loads(line) for line in witness.read_bytes().splitlines()] != [record]:
                raise ValueError('Lean private readiness record did not become readable')
            for changes in watches:
                changes.check()
            _remaining(deadline)
            decision = {'nonce':protocol['nonce'], 'decision_seconds':time.perf_counter()-qpc_start}
            append_record(decision)
            if [json.loads(line) for line in witness.read_bytes().splitlines()] != [record,decision]:
                raise ValueError('Lean private decision was not durably readable')
            for changes in watches:
                changes.check()
            append_record({'nonce':protocol['nonce'],'ready':True})
            watcher.observer.join()
            if watcher.failure:
                raise watcher.failure
            if watcher.confirmation is None:
                raise subprocess.TimeoutExpired('receipt publication', record['budget_seconds'])
            permanent_attempt = True
            timeline.publication['visible_after_seconds'] = elapsed
            archive_observation()
        except BaseException as exc:
            failures.append(exc)

    try:
        with lean_evidence.private_publication(stage):
            _remaining(deadline)
            os.link(stage,path)
            linked = True
            _remaining(deadline)
            with witness.open('xb'):
                made_witness = True
            watches.append(lean_evidence.DirectoryChanges(roots,witness=witness))
            if alias_parents:
                watches.append(lean_evidence.DirectoryChanges(alias_parents,witness=witness,recursive=False))
            if git_root is not None:
                watches.append(lean_evidence.DirectoryChanges([git_root]))
            check_sets()
            for changes in watches:
                changes.check()
            _remaining(deadline)
            watcher = lean_evidence.PublicationReader(path,witness,protocol['nonce'],sha,identity,cutoff,qpc_start,
                [*watches,*([guard] if guard else [])])
            reader = threading.Thread(target=observe, name='Lean receipt visibility')
            reader.start()
        reader.join()
        if failures:
            raise failures[0]
    except BaseException as exc:
        if reader is not None:
            reader.join()
        if watcher is not None:
            watcher.cancelled.set()
            watcher.observer.join()
            if watcher.confirmation and not permanent_attempt:
                # Third-row close can report failure after the independent reader
                # actually observed valid bytes. Only a persisted full fourth row
                # may publish that mathematical evidence.
                permanent_attempt = True
                try:
                    archive_observation()
                except (OSError,ValueError):
                    pass
        if permanent_attempt:
            raise _PublicationUnknown('Could not complete the Lean publication call; candidate retained') from exc
        if made_witness:
            witness.unlink(missing_ok=True)
        if linked:
            path.unlink(missing_ok=True)
        if isinstance(exc, subprocess.TimeoutExpired):
            timeline.interrupted={'stage':'receipt_publication','outcome':'timeout',
                                  'elapsed_seconds':round(time.monotonic()-timeline.started,3)}
        raise
    finally:
        if watcher is not None:
            watcher.close()
        for changes in watches:
            changes.close()


class _BuildHistory:
    """Locators supply only candidate names. Each accepted record comes from its original."""

    def __init__(self, destination, libraries, timeline, *, read_only=False):
        self.timeline = timeline
        self.read_only = read_only
        self.records = {}
        self.candidates = {}
        self.observation_sources = {}
        directories = {destination.parent}
        if read_only and destination.parent.name == 'paper-receipts':
            research = destination.parent.with_name('receipts')
            if research.is_dir():
                directories.add(research)
        for library in libraries:
            candidate = Path(library['source_root']).parent / 'formal/receipts'
            if candidate.is_dir():
                directories.add(candidate)
        self.directories = sorted(directories)
        for directory in self.directories:
            with timeline.phase('history_locate', directory=str(directory)):
                saved = _read_locator(directory)
                active = {}
                # Paths are always derived from the actual directory, never from a locator.
                for path in sorted(directory.glob('*.json'), reverse=True):
                    _remaining(timeline.deadline)
                    if path == destination or path.is_symlink() or path.resolve().parent != directory.resolve():
                        continue
                    pairs = saved.get(path.name)
                    if not isinstance(pairs, list) or any(
                        not isinstance(pair, list) or len(pair) != 2 or
                        not all(isinstance(value, str) for value in pair) for pair in pairs
                    ):
                        pairs = [[module, fp] for module, fp in self.read(path)]
                    active[path.name] = pairs
                    for module, fingerprint in pairs:
                        self.candidates.setdefault((module, fingerprint), []).append(path)
                if active != saved and not self.read_only:
                    _write_locators(directory, active)

    def read(self, path):
        if path not in self.records:
            with self.timeline.phase('history_parse', receipt=path.name):
                self.timeline.history_reads += 1
                try:
                    data = path.read_bytes()
                    self.timeline.history_bytes += len(data)
                    old = json.loads(data)
                    if old.get('result') != str(path):
                        raise ValueError('Candidate receipt is bound to a different location')
                    lean_evidence.require_publication(old,path,hashlib.sha256(data).hexdigest())
                    self.remember(path, old)
                    if self.records[path] and not self.read_only:
                        _index_observed(path,old,self.timeline,missing_only=True)
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    self.records[path] = {}
        return self.records[path]

    def remember(self, path, original):
        modules = _certified_modules(original)
        fields = ('module', 'input_fingerprint', 'source', 'source_sha256', 'artifact',
                  'artifacts', 'command', 'compiler_command','external_group', 'returncode','environment_key',
                  'literal_includes')
        self.records[path] = {(m['module'], m['input_fingerprint']): {k: m.get(k) for k in fields}
                              for m in modules if isinstance(m, dict) and m.get('returncode') == 0}
        groups = {m['external_group'] for m in modules}
        for group in (original.get('owned_build') or {}).get('external_inputs', []):
            if group['group_id'] in groups:
                origin = str(path) if group.get('probe_method') == 'lean_process' else group.get('probe_receipt')
                self.observation_sources[(str(path), group['group_id'])] = origin

    def restore_observation(self, reused_path, group):
        """Verify the genuine old observation when its fast pointer was unusable."""
        group_id = group['group_id']
        origin = self.observation_sources.get((reused_path, group_id))
        if not origin:
            return False
        try:
            path = Path(origin)
            if path.parent not in self.directories or path.is_symlink() or path.resolve() != path:
                return False
            with self.timeline.phase('restore_probe_original', receipt=path.name):
                data = path.read_bytes()
                self.timeline.history_reads += 1
                self.timeline.history_bytes += len(data)
                original = json.loads(data)
                if original.get('result') != str(path):
                    return False
                lean_evidence.require_publication(original, path, hashlib.sha256(data).hexdigest())
                if not any(item['external_group'] == group_id for item in _certified_modules(original)):
                    return False
                build = original['owned_build']
                saved = next((g for g in build['external_inputs'] if g['group_id'] == group_id), None)
                if (not saved or saved.get('probe_method') != 'lean_process'
                        or saved['request'] != group['request'] or saved['inventory_id'] != group['inventory_id']
                        or lean_environment.fingerprint(build['inventories'][saved['inventory_id']]) != group['inventory_id']):
                    return False
                if not self.read_only:
                    _index_observed(path, original, self.timeline, only={group_id})
                return True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False

    def find(self, module, fingerprint, command, group, inventory):
        key = (module['module'], fingerprint)
        candidates = sorted(self.candidates.get(key, []), key=lambda path: path not in self.records)
        for path in candidates:
            record = self.read(path).get(key)
            if (not record or record.get('source') != module['source'] or
                    record.get('source_sha256') != module['source_sha256'] or
                    (record.get('literal_includes') or []) != module.get('literal_includes', []) or
                    record.get('external_group') != group['group_id'] or
                    record.get('command') != command or record.get('artifact') != module['artifact']):
                continue
            artifact = Path(module['artifact'])
            if artifact.is_file():
                current = [inventory.stamp(part) for part in lean_evidence.artifact_parts(artifact)]
                if current == record['artifacts']:
                    return record, str(path)
        return None


def _runtime_files(bin_dir):
    return [bin_dir / 'lean.exe', bin_dir / 'lake.exe', *sorted(bin_dir.glob('*.dll'))]


def _probe_key(context,request):
    return lean_environment.fingerprint({'context':context,'request':request})


def _certified_modules(receipt):
    build=receipt.get('owned_build') or {}
    if (receipt.get('status') not in {'error','verified','checked','formalized'}
            or build.get('schema_version')!=2 or receipt.get('snapshot_retention_error')):
        return []
    context=receipt.get('probe_context')
    if (not isinstance(context,dict) or context.get('protocol')!=5 or not context.get('tools')
            or context.get('resolution_guard')!=lean_evidence.RESOLUTION_GUARD):
        return []
    environment_key=lean_environment.fingerprint(context)
    groups={g['group_id']:g for g in build.get('external_inputs',[])}
    certified=[]
    for m in build.get('modules',[]):
        if (not isinstance(m,dict) or m.get('returncode')!=0 or m.get('binding_version')!=5
                or m.get('resolution_guard')!=lean_evidence.RESOLUTION_GUARD
                or m.get('binding_status')!='complete' or m.get('environment_key')!=environment_key):
            continue
        g=groups.get(m.get('external_group'))
        if not g or not m.get('artifacts'):
            continue
        req=g['request']
        key=_probe_key(context,req)
        if (g['request_key']==key and g['group_id']==lean_environment.group_identity(key,g['inventory_id'],g['owned_loaded'])
                and m['own_inputs']==req['owned'] and m['input_fingerprint']==lean_environment.module_binding(
                    m['source_sha256'],g['group_id'],m['own_inputs'],environment_key,req['options'],
                    literal_includes=m.get('literal_includes'))):
            certified.append(m)
    return certified


def _probe_body(receipt):
    return lean_environment.fingerprint([receipt['probe_context'],receipt['owned_build']])


def _new_build_evidence(receipt):
    unique_loads = receipt.get('new_load_inventory_groups', [])
    return any(module.get('rebuilt') is not False or not module.get('reused_from')
               or module['external_group'] in unique_loads
               for module in _certified_modules(receipt))


def _index_observed(path,receipt,timeline,*,missing_only=False,only=None):
    accepted={m['external_group'] for m in _certified_modules(receipt)}
    if only is not None:
        accepted.intersection_update(only)
    checksum=None
    for g in receipt['owned_build']['external_inputs']:
        if g['group_id'] not in accepted or g.get('probe_method')!='lean_process':
            continue
        _remaining(timeline.deadline)
        locator=_cache_file(path.parent,'loads',g['request_key']+'.json')
        if missing_only and locator.is_file():
            continue
        checksum=checksum or _probe_body(receipt)
        atomic_text(locator,json.dumps({'version':2,'receipt':path.name,'bindings_sha256':checksum}))


class _ProbeHistory:
    """Only a certified original can supply an exact request's observed file inventory."""
    def __init__(self,history,timeline):
        self.history=history
        self.timeline=timeline
        self.originals={}
        self.authenticated=set()
        self.validated=set()

    def get(self,request,context,inventory,paths,bin_dir,libraries):
        key=_probe_key(context,request)
        for directory in self.history.directories:
            try:
                pointer=json.loads(_cache_file(directory,'loads',key+'.json').read_bytes())
                name=pointer['receipt']
                if pointer.get('version')!=2 or Path(name).name!=name or not name.endswith('.json'):
                    continue
                path=directory/name
                if path.is_symlink() or path.resolve().parent!=directory.resolve():
                    continue
                if path not in self.originals:
                    with self.timeline.phase('probe_original',receipt=name):
                        raw=path.read_bytes()
                        self.timeline.history_reads+=1
                        self.timeline.history_bytes+=len(raw)
                        old=json.loads(raw)
                        if old.get('result')!=str(path) or old.get('probe_context')!=context:
                            continue
                        lean_evidence.require_publication(old,path,hashlib.sha256(raw).hexdigest())
                        certified={m['external_group'] for m in _certified_modules(old)}
                        build=old['owned_build']
                        observed={g['request_key']:g for g in build['external_inputs']
                                  if g['group_id'] in certified and g.get('probe_method')=='lean_process'}
                        self.originals[path]=observed,build['inventories'],_probe_body(old)
                        self.history.remember(path,old)
                observed,payloads,checksum=self.originals[path]
                if pointer.get('bindings_sha256')!=checksum:
                    continue
                g=observed[key]
                payload=payloads[g['inventory_id']]
                if (g['request']!=request or lean_environment.group_identity(key,g['inventory_id'],g['owned_loaded'])!=g['group_id']):
                    continue
                if not all(item[1] in request['owned'] for item in g['owned_loaded']):
                    continue
                if (path,g['inventory_id']) not in self.authenticated:
                    if lean_environment.fingerprint(payload)!=g['inventory_id']:
                        continue
                    self.authenticated.add((path,g['inventory_id']))
                epoch=(g['inventory_id'],id(inventory),inventory.guard.generation if inventory.guard else path)
                if epoch not in self.validated:
                    if inventory.guard:
                        inventory.guard.check()
                    lean_evidence.check_group_inventory(payload,paths,bin_dir,libraries,inventory)
                    self.validated.add(epoch)
                return {**g,'probe_method':'validated_original','probe_receipt':str(path)},payload
            except (ValueError,TypeError,KeyError,OSError,AttributeError):
                continue
        return None


def _freeze_source(path: Path, receipt_path: Path, data: bytes, *, pending=None) -> dict[str, str]:
    sha = hashlib.sha256(data).hexdigest()
    frozen = receipt_path.parent / 'sources' / (sha + '.lean')
    if pending is None:
        _store_frozen_source(frozen, data)
    elif pending.setdefault(frozen, data) != data:
        raise ValueError('Frozen Lean source hash collision')
    return {'path': str(frozen), 'sha256': sha}


def _store_frozen_source(frozen: Path, data: bytes) -> None:
    frozen.parent.mkdir(parents=True, exist_ok=True)
    if frozen.exists():
        if frozen.read_bytes() != data:
            raise ValueError('Frozen Lean source hash collision')
    else:
        fd, temporary = tempfile.mkstemp(prefix=frozen.stem + '.', suffix='.tmp', dir=frozen.parent)
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(data)
            try:
                os.link(temporary, frozen)
            except FileExistsError:
                if frozen.read_bytes() != data:
                    raise ValueError('Frozen Lean source hash collision') from None
        finally:
            Path(temporary).unlink(missing_ok=True)


def _preflight_dependencies(project: Path, run=None) -> None:
    """Fail before Lake can materialize missing remote packages."""
    path = project / 'lake-manifest.json'
    if not path.is_file():
        raise ValueError('A locked existing Lake manifest is required; no dependency download')
    overrides = project / '.lake/package-overrides.json'
    if overrides.is_file() and json.loads(overrides.read_text(encoding='utf-8')):
        raise ValueError('Package overrides require separate dependency preparation; no automatic materialization')
    data = json.loads(path.read_text(encoding='utf-8'))
    packages = project / data.get('packagesDir', '.lake/packages')
    for entry in data.get('packages', []):
        root = ((project / entry['dir']) if entry['type'] == 'path' else packages / entry['name']).resolve()
        if not root.is_dir() or not (root / entry.get('configFile', 'lakefile.lean')).is_file():
            raise ValueError(f'Missing locked Lake dependency; no download: {root}')
        if entry['type'] == 'git':
            if not (root / '.git').exists():
                raise ValueError(f'Missing locked Git dependency metadata; no download: {root}')
            command = ['git', '--no-optional-locks', '-c', f'safe.directory={root.as_posix()}',
                       '-C', str(root), 'rev-parse', 'HEAD']
            revision = (run(command) if run else subprocess.run(command, check=True, capture_output=True,
                         text=True, encoding='utf-8', timeout=3).stdout).strip()
            if revision != entry.get('rev'):
                raise ValueError(f'Locked Git dependency revision changed; no automatic checkout: {root}')


_GROUP_PROBE = """import Lean
open Lean Elab Command
run_cmd do
  let opts ← getOptions
  liftIO do
    let some input ← IO.getEnv "PHAROS_GROUP_INPUT" | throw (IO.userError "Missing probe input")
    let h ← IO.ofExcept <| Json.parse (← IO.FS.readFile input) >>= fromJson? (α := ModuleHeader)
    let level := if h.isModule then (if Elab.inServer.get opts then OLeanLevel.server else .exported) else .private
    enableInitializersExecution
    let env ← importModules h.imports opts (level := level) (loadExts := true)
    let out ← IO.FS.Handle.mk (input ++ ".jsonl") .write
    for i in [:env.header.modules.size] do
      let m := env.header.modules[i]!
      let phases := match m.irPhases with
        | .runtime => "runtime"
        | .comptime => "comptime"
        | .all => "all"
      out.putStrLn <| (Json.mkObj [("module",toJson m.module.toString),("has_data",toJson m.hasData),
        ("is_exported",toJson m.isExported),("is_meta",toJson m.isMeta),("ir_phases",toJson phases),
        ("import_all",toJson m.importAll),("module_is_module",toJson (env.header.moduleData[i]?.any (·.isModule)))]).compress
    for r in env.header.regions do
      out.putStrLn (toJson r.filePath.toString).compress
"""


def _observe_header(request, lean, directory, env, project, deadline, timeline, inventory, paths, bin_dir, libraries):
    with tempfile.TemporaryDirectory(prefix='.pharos-group-',dir=directory) as temp:
        work=Path(temp)
        driver=work/'Probe.lean'
        inventory.guard.private.update([work,driver])
        program = _GROUP_PROBE.encode('utf-8')
        driver.write_bytes(program)
        inp=work/'header.json'
        encoded_header = json.dumps(request['header'],ensure_ascii=False).encode('utf-8')
        inp.write_bytes(encoded_header)
        with timeline.phase('import_probe',starts=1,imports=request['header']['imports']) as event:
            command=[str(lean),*request['options'],str(driver)]
            started_ns = time.time_ns()
            with lean_evidence.pinned_bytes(driver,program), lean_evidence.pinned_bytes(inp,encoded_header):
                proc=_communicate_tree(command,timeout=_remaining(deadline),cwd=project,
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding='utf-8',errors='replace',
                    env={**env,'PHAROS_GROUP_INPUT':str(inp)})
            if proc.returncode:
                raise ValueError('Isolated Lean header failed: '+proc.stdout[:4000]+proc.stderr[:1000])
            with (work/'header.json.jsonl').open(encoding='utf-8') as out:
                rows=[json.loads(line) for line in out]
            entries=[r for r in rows if isinstance(r,dict)]
            files=[inventory.resolve(Path(r)) for r in rows if isinstance(r,str)]
            if not entries or not files:
                raise ValueError('Lean did not return an actual header inventory')
            event['loaded_counts']=[len(files)]
    roots=[Path(p).resolve() for p in paths]
    owned_roots=[Path(lib['artifact_root']).resolve() for lib in libraries]
    owned=[]
    external=[]
    for index,p in enumerate(files):
        if any(p.is_relative_to(root) for root in owned_roots):
            owned.append([index,inventory.stamp(p)])
        else:
            external.append(p)
    modules=[]
    for entry in entries:
        name=entry['module']
        if lean_environment.owner(name,libraries):
            continue
        artifact=lean_evidence.resolve_module(name,paths,bin_dir,roots,inventory)
        src=lean_evidence.source_for(name,artifact,paths,bin_dir,libraries,roots,inventory)
        modules.append({**entry,'path':str(artifact),'available':[str(p) for p in lean_evidence.artifact_parts(artifact)],
                        'source':inventory.stamp(src) if src else None})
    stamps = inventory.stamps(external)
    for path in files:
        if max(inventory.files[path][1][:2]) >= started_ns:
            raise ValueError(f'Lean input changed during import observation: {path}')
    return {'files':stamps,'modules':modules},owned


def _owned_header_closure(candidates):
    """Order the same owned imports that an ordinary Lake build certified."""
    dependencies = {
        name: tuple(dict.fromkeys(imp['module'] for imp in item['header']['imports']
                                  if imp['module'] in candidates))
        for name, item in candidates.items()
    }
    modules = {}
    for name in TopologicalSorter(dependencies).static_order():
        ordered = dict.fromkeys(item for dep in dependencies[name]
                                for item in (*modules[dep]['imports'], dep))
        modules[name] = {'source': str(candidates[name]['source']), 'imports': list(ordered)}
    return modules


def _prepare_owned(source: Path, project: Path, bin_dir: Path, paths: list[str],
                   env: dict[str, str], deadline: float, receipt: dict[str, Any],
                   receipt_path: Path, inventory: lean_evidence.CheckFiles, timeline: _Timeline, *,
                   paper_work: Path | None = None, pending_snapshots=None) -> tuple[str | None, list[dict[str, Any]]]:
    """Use Lake's graph, then compile only owned sources; never call lake build."""
    libraries = receipt['source_roots']
    if not libraries:
        return None, []
    lean, lake = bin_dir / 'lean.exe', bin_dir / 'lake.exe'
    read_only_project = paper_work is not None
    common = dict(cwd=paper_work or project, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                  encoding='utf-8', errors='replace', env=env)
    log = receipt.setdefault('preparation', [])

    def run(args):
        start = time.monotonic()
        label = 'lake_query' if args[0] == lake else ('header_parse' if '--deps-json' in args else
                'import_process' if args[0] == lean else 'dependency_preflight')
        with timeline.phase(label, command=[str(a) for a in args]) as event:
            result = _communicate_tree([str(a) for a in args], timeout=_remaining(deadline), **common)
            event['returncode'] = result.returncode
        log.append({'command': [str(a) for a in args], 'returncode': result.returncode,
                    'elapsed_seconds': round(time.monotonic() - start, 3),
                    'stdout_sha256': hashlib.sha256(result.stdout.encode('utf-8')).hexdigest(),
                    'stderr': result.stderr})
        if result.returncode:
            raise ValueError(f'Lean preparation failed: {result.stdout[:5000]} {result.stderr[:1000]}')
        return result.stdout

    def headers(files):
        data = json.loads(run([lean, '--deps-json', *files]))
        results = []
        for item in data['imports']:
            if item.get('errors') or not isinstance(item.get('result'), dict):
                raise ValueError(f'Lean import parsing failed: {item}')
            results.append(item['result'])
        return results

    own_source = _source_module(source, libraries)
    heads = [own_source] if own_source else list(dict.fromkeys(
        imp['module'] for imp in headers([source])[0]['imports'] if lean_environment.owner(imp['module'], libraries)))
    if not heads:
        return None, []
    _preflight_dependencies(project, run)

    def query(specs):
        output = run([lake, '--no-cache', '--no-build', '--keep-toolchain', '--json', 'query', *specs])
        values = [json.loads(line) for line in output.splitlines() if line.strip()]
        if len(values) != len(specs):
            raise ValueError('Lake query returned an unexpected number of results')
        return values

    # Ordinary builds also consult Lake for the full closure. Paper checks
    # only reuse exact bindings from ordinary builds, since Lake may write
    # configuration and trace files even when invoked with --no-build.
    candidates = {}
    pending = heads
    while pending:
        batch = list(dict.fromkeys(name for name in pending if name not in candidates))
        files = []
        for name in batch:
            library = lean_environment.owner(name, libraries)
            root = Path(library['source_root'])
            path = (root / Path(*name.split('.')).with_suffix('.lean')).resolve()
            if not path.is_relative_to(root):
                raise ValueError(f'Escaped owned Lean source candidate: {name}')
            inventory.digest(path)
            inventory.protect([path])
            files.append(path)
        parsed = headers(files)
        for name, path, header in zip(batch, files, parsed):
            candidates[name] = {'source': path, 'header': header}
        pending = [imp['module'] for header in parsed for imp in header['imports']
                   if lean_environment.owner(imp['module'], libraries) and imp['module'] not in candidates]
    if read_only_project:
        with timeline.phase('certified_owned_import_order'):
            selected_modules = _owned_header_closure(candidates)
    else:
        names = list(candidates)
        values = query([spec for name in names for spec in ('+' + name + ':lean', '+' + name + ':transImports')])
        selected_modules = {name: {'source': values[2*i], 'imports': values[2*i+1]} for i, name in enumerate(names)}
    order = list(dict.fromkeys(name for head in heads for name in [*selected_modules[head]['imports'], head]
                              if lean_environment.owner(name, libraries)))
    if set(order) != set(candidates):
        raise ValueError('Lean header discovery and actual Lake owned closure disagree')
    modules = {}
    for name in order:
        _remaining(deadline)
        path = Path(selected_modules[name]['source']).resolve()
        library = lean_environment.owner(name, libraries)
        expected = (Path(library['source_root']) / Path(*name.split('.')).with_suffix('.lean')).resolve()
        if path != expected or path != candidates[name]['source'] or not path.is_relative_to(Path(library['source_root'])):
            raise ValueError(f'Lake owned source resolution mismatch: {name}')
        source_bytes = path.read_bytes()
        code = source_bytes.decode('utf-8')
        if pending_snapshots is None:
            snapshot_dir = receipt_path.parent / 'sources'
            snapshot_name = snapshot_dir / (hashlib.sha256(source_bytes).hexdigest() + '.lean')
            with inventory.guard.writing([snapshot_dir, snapshot_name]):
                snapshot = _freeze_source(path, receipt_path, source_bytes)
        else:
            snapshot = _freeze_source(path, receipt_path, source_bytes, pending=pending_snapshots)
        receipt.setdefault('owned_source_snapshots', []).append({'source': str(path), **snapshot})
        if snapshot['sha256'] != inventory.digest(path):
            raise ValueError(f'Owned source changed after Lean import parsing: {name}')
        if _UNSAFE_PROOF.search(code) or _AXIOM_DECL.search(code):
            raise ValueError(f'Owned source contains a placeholder or custom axiom: {path}')
        modules[name] = {'module': name, 'source': str(path), 'imports': selected_modules[name]['imports'],
                         'source_sha256': inventory.digest(path),
                         'snapshot': snapshot, 'library': library}
        attachments = inventory.capture_literal_includes(path, code)
        if attachments:
            modules[name]['literal_includes'] = attachments
    build = receipt['owned_build'] = {'schema_version':2,'configuration_sha256':receipt['build_configuration_sha256'],
                                      'modules':[],'external_inputs':[],'inventories':{}}
    if not read_only_project:
        for m in modules.values():
            output_root=Path(m['library']['artifact_root'])
            directory=(output_root / Path(*m['module'].split('.'))).parent
            for parent in [*reversed(directory.parents),directory]:
                if not parent.is_dir():
                    with inventory.guard.writing([parent]):
                        parent.mkdir()
    write_caches = [receipt_path.parent]
    if not read_only_project:
        write_caches.extend(Path(lib['source_root']).parent/'formal/receipts' for lib in libraries)
    for directory in write_caches:
        inventory.guard.private.update([directory/'.pharos-owned',directory/'.pharos-owned/loads'])
    history=_BuildHistory(receipt_path,libraries,timeline,read_only=read_only_project)
    cached=_ProbeHistory(history,timeline)
    context={'protocol':5,'resolution_guard':lean_evidence.RESOLUTION_GUARD,
             'load_extensions':True,'tools':receipt['runtime_files'],
             'package_resolution':receipt['package_resolution'],
             'configuration_files':receipt['configuration_files'],
             'runtime_directory':str(bin_dir),'search_paths':paths,'system_search_path':str(bin_dir.parent/'lib/lean'),
             'configuration':receipt['build_configuration_sha256'],'mathlib':receipt.get('mathlib')}
    receipt['probe_context']=context
    environment_key=lean_environment.fingerprint(context)
    observed={}
    for name in order:
        _remaining(deadline)
        module=modules[name]
        own_files=[]
        for n in module['imports']:
            if n in modules:
                own_files.extend(inventory.stamp(p) for p in lean_evidence.artifact_parts(Path(modules[n]['artifact'])))
        options=module['library']['lean_args']
        if any(not arg.startswith('-D') for arg in options):
            raise ValueError('Cannot certify untracked compiler plugins or arbitrary Lean command-line options')
        request={'header':candidates[name]['header'],'options':options,'owned':own_files}
        request_key=_probe_key(context,request)
        if request_key not in observed:
            with timeline.phase('probe_cache_lookup',request=request_key) as event:
                inventory.guard.check()
                hit=cached.get(request,context,inventory,paths,bin_dir,libraries)
                event['hit']=hit is not None
            if hit:
                group,payload=hit
            else:
                payload,owned_loaded=_observe_header(request,lean,paper_work or receipt_path.parent,env,
                                                      paper_work or project,deadline,
                                                      timeline,inventory,paths,bin_dir,libraries)
                if not all(s in own_files for _,s in owned_loaded):
                    raise ValueError('Lean loaded an unbound owned module')
                inventory_id=lean_environment.fingerprint(payload)
                group={'request_key':request_key,'request':request,'imports':[i['module'] for i in request['header']['imports']],
                       'inventory_id':inventory_id,'owned_loaded':owned_loaded,'probe_method':'lean_process',
                       'group_id':lean_environment.group_identity(request_key,inventory_id,owned_loaded)}
            observed[request_key]=group
            build['external_inputs'].append(group)
            build['inventories'].setdefault(group['inventory_id'],payload)
            inventory.group_resolutions[group['inventory_id']]=(payload,paths,bin_dir,libraries)
        group=observed[request_key]
        fingerprint=lean_environment.module_binding(module['source_sha256'],group['group_id'],own_files,
            environment_key, options, literal_includes=module.get('literal_includes'))
        if name == own_source and pending_snapshots is not None:
            receipt['target_input_fingerprint'] = fingerprint
        artifact = (Path(module['library']['artifact_root']) / Path(*name.split('.')).with_suffix('.olean')).resolve()
        module['artifact'] = str(artifact)
        command = [str(lean), '-R', module['library']['source_root'], *options,
                   '-o', str(artifact), module['source']]
        with timeline.phase('build_binding', module=name):
            previous = history.find(module, fingerprint, command, group, inventory)
        if not previous and read_only_project:
            if name == own_source:
                # Check current target source directly, using the already
                # verified owned imports and leaving its canonical output alone.
                own_source = None
                break
            raise ValueError('Read-only Lean check needs a current verified build of the imported module '
                             + name + '. Prepare its project independently, or use an isolated Lean project.')
        entry = {k: v for k, v in module.items() if k != 'library'}
        entry.update(input_fingerprint=fingerprint, external_group=group['group_id'], own_inputs=own_files,
                     environment_key=environment_key)
        if previous:
            entry.update(artifacts=previous[0]['artifacts'], command=previous[0]['command'],
                         compiler_command=previous[0]['compiler_command'], returncode=0,
                         rebuilt=False, reused_from=previous[1])
            if (pending_snapshots is not None and group['probe_method'] == 'lean_process'
                    and not history.restore_observation(previous[1], group)):
                retained_loads = receipt.setdefault('new_load_inventory_groups', [])
                if group['group_id'] not in retained_loads:
                    retained_loads.append(group['group_id'])
        else:
            artifact.parent.mkdir(parents=True, exist_ok=True)
            # Protect every compiled input across Lean's read. Never hold a denied-write handle
            # on the old output that the current compilation is explicitly replacing.
            outputs={artifact, Path(str(artifact)+'.server'),Path(str(artifact)+'.private'),
                     artifact.with_suffix('.ir.sig'),artifact.with_suffix('.ir')}
            if any(p in inventory.leases for p in outputs):
                raise ValueError('The owned module output is already a bound input: '+name)
            inventory.protect(p for p in tuple(inventory.files) if p not in outputs)
            entry.update(command=command, returncode=None, rebuilt=True)
            build['modules'].append(entry)
            with tempfile.TemporaryDirectory(prefix='.pharos-owned-build-',dir=receipt_path.parent) as tmp:
                staging = Path(tmp)
                private = staging/artifact.name
                stage_parts = [private,Path(str(private)+'.server'),Path(str(private)+'.private'),
                               private.with_suffix('.ir.sig'),private.with_suffix('.ir')]
                inventory.guard.private.update([staging,*stage_parts])
                actual_command = [*command[:-2],str(private),command[-1]]
                entry['compiler_command'] = actual_command
                with timeline.phase('compile', module=name) as event:
                    start = time.monotonic()
                    try:
                        result = _communicate_tree(actual_command, timeout=_remaining(deadline), **common)
                        entry.update(returncode=result.returncode, stdout=result.stdout, stderr=result.stderr)
                        event['returncode'] = result.returncode
                    finally:
                        entry['elapsed_seconds'] = round(time.monotonic() - start, 3)
                inventory.guard.check()
                if result.returncode:
                    receipt['stdout'], receipt['stderr'] = result.stdout, result.stderr
                    raise ValueError(f'Owned Lean compilation failed: {name}: {result.stdout[:5000]} {result.stderr[:1000]}')
                parts = lean_evidence.artifact_parts(private)
                expected = {artifact.with_name(p.name):lean_evidence.digest(p) for p in parts}
                stale = {p for p in outputs-expected.keys() if p.is_file()}
                with inventory.guard.writing([*expected,*stale]):
                    for p in parts:
                        os.replace(p,artifact.with_name(p.name))
                    for p in stale:
                        p.unlink()
                    entry['artifacts'] = [inventory.stamp(p,refresh=True) for p in expected]
                    inventory.protect(expected)
                    if any(s['sha256']!=expected[Path(s['path'])] for s in entry['artifacts']):
                        raise ValueError('Canonical output differs from the private compiler product: '+name)
        if previous:
            build['modules'].append(entry)
        with timeline.phase('module_binding_final_validation',module=name):
            inventory.guard.check()
            inventory.protect(tuple(inventory.files))
            if not previous:
                lean_evidence.check_group_inventory(build['inventories'][group['inventory_id']],paths,bin_dir,
                    libraries,inventory,resolver=lean_evidence.CheckFiles(inventory.budget),check_hashes=False)
            if os.name != 'nt':
                inventory.recheck()
            if (lean_evidence.digest(Path(module['source']))!=module['source_sha256']
                    or lean_environment.build_configuration(project)!=receipt['build_configuration_sha256']
                    or lean_environment.cached_import_paths(project,receipt)!=paths
                    or [str(p) for p in _runtime_files(bin_dir)]!=[s['path'] for s in context['tools']]
                    or [str(p) for p in lean_evidence.artifact_parts(artifact)]!=[s['path'] for s in entry['artifacts']]):
                raise ValueError('Module inputs or output set changed: '+name)
            if not previous:
                query_diagnostics=[]
                current=lean_environment.project_build_metadata(project,remaining=lambda:_remaining(deadline),
                                                                diagnostics=query_diagnostics)
                if query_diagnostics or any(current.get(k)!=receipt.get(k) for k in ('lean_toolchain','lake_manifest_sha256','mathlib')):
                    fields=('lean_toolchain','lake_manifest_sha256','mathlib')
                    receipt['environment_check_failure']={'code':'project_environment_changed_or_unavailable',
                        'expected':{k:receipt.get(k) for k in fields},
                        'observed':{k:current.get(k) for k in fields},
                        'query_diagnostics':query_diagnostics}
                    raise ValueError('Module package environment changed: '+name)
                if (inventory.stamps(lean_environment.configuration_files(project)) != receipt['configuration_files']
                        or lean_environment.package_resolution(Path(receipt['logical_arguments'][0])) !=
                        receipt['package_resolution']):
                    raise ValueError('Module package configuration or logical path changed: '+name)
        inventory.guard.check()
        entry.update(binding_version=5,binding_status='complete',resolution_guard=lean_evidence.RESOLUTION_GUARD)
    # The whole check rehashes this inventory after the final Lean execution.
    # Repeated frontiers share first-use fingerprints within this locked check.
    owners = [{key: entry[key] for key in ('module', 'source', 'source_sha256')}
              | {'path': entry['artifact']} for entry in build['modules']]
    return own_source, owners


def _dependency_output(stdout: str, theorem: str, mode: str = 'proof', export_file: Path | None = None) -> tuple[dict[str, Any], str]:
    """Only accept one complete export produced in the checked Lean process."""
    marker = "PHAROS_DEPENDENCIES_V1:"
    lines = stdout.splitlines()
    exports = [line[len(marker):] for line in lines if line.startswith(marker)]
    file_marker = 'PHAROS_DEPENDENCY_FILE_V1'
    if file_marker in lines and export_file is not None:
        if exports or lines.count(file_marker) != 1:
            raise ValueError("Expected exactly one Lean dependency export")
        data = json.loads(export_file.read_bytes())
        lines.remove(file_marker)
    elif len(exports) != 1:
        raise ValueError("Expected exactly one Lean dependency export")
    else:
        data = json.loads(exports[0])
    if (data.get("schema_version") not in {2, 3} or data.get("root") != theorem
            or data.get("complete") is not True
            or not isinstance(data.get("nodes"), list) or not isinstance(data.get("edges"), list)):
        raise ValueError("Invalid or incomplete Lean dependency export")
    names = [node["name"] for node in data["nodes"]]
    name_set = set(names)
    if len(names) != len(name_set) or theorem not in name_set:
        raise ValueError("Duplicate or missing declarations in Lean dependency export")
    root = next(node for node in data['nodes'] if node['name'] == theorem)
    if mode != 'declaration' and root.get('has_proof') is not True and not (mode == 'statement' and root.get('is_statement_definition') is True):
        raise ValueError('The requested root is not a proposition with a proof value')
    if not root.get('statement') or not isinstance(data.get('imports'), list):
        raise ValueError('Missing structured Lean target or imported module inventory')
    if data['schema_version'] == 3 and (not data.get('loaded_artifacts')
            or data.get('scope') != 'owned_source_closure_with_external_boundary'):
        raise ValueError('Missing actual loaded-file inventory or owned export scope')
    if any(edge.get("source") not in name_set or edge.get("target") not in name_set
           or edge.get("kind") not in {"proof_reference", "type_reference", "definition_reference"}
           for edge in data["edges"]):
        raise ValueError("Invalid Lean dependency edge")
    return data, "\n".join(line for line in lines if not line.startswith(marker))


def _paper_audit_import(code: str) -> tuple[str, bool]:
    """Add the audit import after Lean's module/prelude markers, on the same line."""
    insert = 0
    offset = 0
    is_module = False
    for keyword in ('module', 'prelude'):
        while offset < len(code):
            if code[offset].isspace():
                offset += 1
            elif code.startswith('--', offset):
                newline = code.find('\n', offset)
                offset = len(code) if newline < 0 else newline + 1
            elif code.startswith('/-', offset) and code[offset + 2:offset + 3] not in ('!', '-'):
                level = 1
                for mark in re.finditer(r'/-|-/', code[offset + 2:]):
                    level += 1 if mark[0] == '/-' else -1
                    if not level:
                        offset += 2 + mark.end()
                        break
                if level:
                    offset = len(code)
            else:
                break
        if re.match(keyword + r'(?![\w\'])', code[offset:]):
            offset += len(keyword)
            insert = offset
            is_module = is_module or keyword == 'module'
    if not insert:
        return 'import Lean\n' + code, False
    imports = ' import Lean '
    if is_module:
        imports += 'public meta import Lean.Elab.Command '
    return code[:insert] + imports + code[insert:], is_module


def _check_file_locked(
    file: str | Path,
    project: str | Path,
    *,
    theorem: str | None = None,
    timeout: float = 60,
    result_file: str | Path | None = None,
    toolchain_bin: str | Path | None = None,
    capture_declaration: bool = False,
    capture_dependencies: bool = False,
    runner: str | None = None,
    mode: str = 'proof',
    read_only_project: bool = False,
    compact_failures: bool = False,
    _paper_work: Path | None = None,
    _locked_project: Path | None = None,
    _locked_source: Path | None = None,
    _deadline: float | None = None,
    _timeline: _Timeline | None = None,
) -> dict[str, Any]:
    """Check a Lean file in an existing project without updating dependencies.

    Without ``theorem``, success means only that Lean elaborated the file
    (receipt status ``checked``). With it, ``#print axioms`` must match Lean's
    expected output and use only approved logical foundation axioms (receipt
    status ``verified``). Mode ``statement`` also permits a definition of Prop,
    with status ``formalized`` and proof_status ``unproved``. All named checks
    read the actual structured Lean target and fingerprint imported artifacts.
    The source gate is lexical and not a security proof.
    """
    started = time.monotonic()
    deadline = _deadline if _deadline is not None else started + timeout
    timeline = _timeline or _Timeline(started, deadline)
    source = _locked_source or Path(file).expanduser().resolve()
    project_dir = _locked_project or Path(project).expanduser().resolve()
    receipt_path = Path(result_file).expanduser().resolve() if result_file else Path(str(source) + ".pharos-result.json")
    selected_runner = 'cached' if read_only_project else (runner or os.environ.get("PHAROS_LEAN_RUNNER", "lake"))
    pending_snapshots = {} if compact_failures else None
    diagnostic_paths = {'paper_work': str(_paper_work)} if _paper_work else {}
    # Engineering initialization precedes every trusted input/search-path
    # decision. Metadata is filled only after that phase has completed.
    metadata = {'lean_toolchain':None, 'lake_manifest_sha256':None, 'mathlib':None}
    receipt: dict[str, Any] = {
        "schema_version": 2, "mode": mode, "status": "error", "source": str(source), "project": str(project_dir),
        "result": str(receipt_path), "theorem": theorem, "source_sha256": None,
        **metadata,
        "lean_version": None, "returncode": None, "stdout": "", "stderr": "",
        "axioms": None, "error": None, "checked_at": datetime.now(timezone.utc).isoformat(),
        "declaration": None, "runner": selected_runner, "import_paths": [],
        "toolchain_bin": None, "lean_binary_sha256": None,
        "limitations": ["A successful Lean theorem check does not establish natural-language equivalence.",
                        "The sorry/admit/axiom source scan is lexical and is not a security boundary.",
                        "The source attachment inventory covers direct literal include_str paths and literal path joins."],
    }

    inventory = lean_evidence.CheckFiles(lambda: _remaining(deadline))
    if read_only_project:
        receipt['read_only_project'] = True
        receipt['paper_execution'] = 'isolated-v1'
    metadata_options = {'read_only': True} if read_only_project else {}

    def check_environment():
        query_diagnostics=[]
        current = lean_environment.project_build_metadata(project_dir, remaining=lambda:_remaining(deadline),
                                                          diagnostics=query_diagnostics, **metadata_options)
        if (query_diagnostics or current != metadata or lean_environment.build_configuration(project_dir) != receipt['build_configuration_sha256']
                or lean_environment.cached_import_paths(project_dir,current) != receipt['import_paths']):
            receipt['environment_check_failure']={'code':'project_environment_changed_or_unavailable',
                'expected':metadata, 'observed':current, 'query_diagnostics':query_diagnostics}
            raise ValueError('Lean environment changed before publication')
        if [str(p) for p in _runtime_files(bin_dir)] != [s['path'] for s in receipt['runtime_files']]:
            raise ValueError('Lean runtime file inventory changed before publication')
        if inventory.stamps(lean_environment.configuration_files(project_dir)) != receipt['configuration_files']:
            raise ValueError('Lean package configuration set changed before publication')
        if (lean_environment.package_resolution(logical_args[0]) != receipt['package_resolution']
                or lean_environment.path_resolution(logical_args) != receipt['argument_resolution']):
            raise ValueError('Lean logical package or search path changed before publication')
        if Path(file).expanduser().resolve()!=source or lean_evidence.digest(source)!=receipt['source_sha256']:
            raise ValueError('Lean source changed before receipt publication')

    def check_sets():
        inventory.guard.check()
        inventory.recheck_sets()
        check_environment()

    def finish_failure() -> dict[str, Any]:
        persist = not compact_failures or _new_build_evidence(receipt)
        if getattr(inventory.guard, 'failure', None):
            receipt.pop('target_input_fingerprint', None)
        if not persist and diagnostic_paths:
            receipt['diagnostic_transient_paths'] = diagnostic_paths
        if persist:
            try:
                for path, data in (pending_snapshots or {}).items():
                    # The bytes were captured before the failure. Complete their
                    # archival copy even when a later input change failed the guard.
                    _store_frozen_source(path, data)
            except (OSError, ValueError) as exc:
                # Keep this run available for recovery without offering a partial
                # archive as a certified module source.
                receipt['snapshot_retention_error'] = str(exc)
        result = _write_failure(receipt_path, receipt, timeline, persist=persist)
        if result.get('result') and result.get('new_load_inventory_groups'):
            # The original is durable first. The next run can rebuild a missing
            # pointer if no time remains to record this optional private lookup.
            try:
                _index_observed(receipt_path, result, timeline, only=set(result['new_load_inventory_groups']))
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
        return result

    def finish() -> dict[str, Any]:
        for key in ("stdout", "stderr"):
            if isinstance(receipt.get(key), bytes):
                receipt[key] = receipt[key].decode("utf-8", errors="replace")
        stage = None
        try:
            if receipt['status'] == 'error':
                return finish_failure()
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            for path, data in (pending_snapshots or {}).items():
                guard = (inventory.guard.writing([path.parent, path]) if inventory.guard
                         else contextlib.nullcontext())
                with guard:
                    _store_frozen_source(path, data)
            if receipt_path.exists():
                raise FileExistsError('The destination already holds an immutable receipt')
            receipt['publication_protocol'] = {'version':4, 'nonce':uuid.uuid4().hex}
            # Candidates are hints only; readers must reopen the actual, independently bound original.
            if receipt.get('owned_build') and not read_only_project:
                with timeline.phase('history_publish'):
                    directory = receipt_path.parent
                    locators = _read_locator(directory)
                    locators[receipt_path.name] = _module_locators(receipt)
                    _write_locators(directory, locators)
                    _index_observed(receipt_path,receipt,timeline)
            fd, filename = tempfile.mkstemp(prefix=receipt_path.name+'.',suffix='.pending',dir=receipt_path.parent)
            stage = Path(filename)
            with os.fdopen(fd,'w',encoding='utf-8',newline='\n') as handle:
                with timeline.phase('receipt_serialize'):
                    handle.write('{')
                    for key,value in receipt.items():
                        if key != 'timings':
                            _remaining(deadline)
                            handle.write(json.dumps(key)+':'+json.dumps(value,ensure_ascii=False,separators=(',',':'))+',')
                    handle.flush()
                with timeline.phase('final_content_recheck', files=len(inventory.files)) as event:
                    inventory.protect(tuple(inventory.files),verify=False)
                    # The separate path/availability pass runs exactly once, after creation
                    # of the unreadable destination, with directory notifications armed.
                    inventory.recheck(sets=False)
                receipt.setdefault('timings',{}).update(timeline.report())
                receipt['timings']['final_rehash_seconds'] = event['elapsed_seconds']
                receipt['timings']['elapsed_scope'] = 'through final validation, before atomic visibility'
                handle.write('"timings":'+json.dumps(receipt['timings'],ensure_ascii=False,separators=(',',':'))+'}\n')
            roots = [source.parent,bin_dir.parent,*lean_environment.package_roots(project_dir),
                     *receipt['import_paths'],*(lib['source_root'] for lib in receipt['source_roots'])]
            mathlib = receipt.get('mathlib') or {}
            git_root = Path(mathlib['path']) if 'worktree_diff_sha256' in mathlib else None
            alias_parents = [link['parent'] for layout in (receipt['package_resolution'],receipt['argument_resolution'])
                             for link in layout['links']]
            _publish_private(stage,receipt_path,deadline,timeline,receipt['publication_protocol'],roots,
                             check_sets,git_root,alias_parents,inventory.guard)
            return receipt
        except _PublicationUnknown as exc:
            return {**receipt, 'status':'error', 'proof_status':'unchecked', 'result':None,
                    'retained_candidate':str(receipt_path), 'error':str(exc),
                    'error_detail':{'code':'publication_unconfirmed','stage':'permanent_receipt_visibility'}}
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
            timed_out=isinstance(exc,subprocess.TimeoutExpired)
            name=(timeline.interrupted or {}).get('stage','receipt_publication')
            receipt.update(status='error',proof_status='unchecked',error='Lean check timed out during '+name if timed_out else str(exc),
                           error_detail={'code':'timeout' if timed_out else 'publication_failed','stage':name})
            return finish_failure()
        finally:
            if stage is not None: stage.unlink(missing_ok=True)
            inventory.close()

    if timeout <= 0:
        receipt["error"] = "timeout must be positive"
        return finish()
    if Path(project).expanduser().resolve() != project_dir or Path(file).expanduser().resolve() != source:
        receipt["error"] = "Lean source or project path changed while acquiring the shared check scope"
        return finish()
    if mode not in {'proof', 'statement', 'declaration'}:
        receipt['error'] = 'mode must be proof, statement or declaration'
        return finish()
    if selected_runner not in {"lake", "cached"}:
        receipt["error"] = "runner must be lake or cached"
        return finish()
    if (capture_declaration or capture_dependencies or mode in {'statement', 'declaration'}) and not theorem:
        receipt["error"] = "Capturing a declaration requires a named theorem"
        return finish()
    if not source.is_file():
        receipt["error"] = f"Lean source does not exist: {source}"
        return finish()
    if not (project_dir / "lakefile.toml").is_file() and not (project_dir / "lakefile.lean").is_file():
        receipt["error"] = f"Not an existing Lake project: {project_dir}"
        return finish()

    logical_args = [Path(project).expanduser().absolute(),Path(file).expanduser().absolute(),
                    Path(toolchain_bin).expanduser().absolute() if toolchain_bin else
                    lean_environment.toolchain_bin(project_dir,resolve=False)]
    bin_dir = logical_args[2].resolve()
    lean, lake = bin_dir / "lean.exe", bin_dir / "lake.exe"
    if not lean.is_file() or not lake.is_file():
        receipt["error"] = f"Lean/Lake executables not found under {bin_dir}; set PHAROS_LEAN_TOOLCHAIN_BIN"
        return finish()
    receipt["toolchain_bin"] = str(bin_dir)
    try:
        planned = lean_environment.library_specs(project_dir)
        if planned and read_only_project and not (project_dir / 'lake-manifest.json').is_file():
            raise ValueError('Read-only Lean check needs an initialized Lake manifest. Prepare the project independently.')
        if planned and not read_only_project:
            with timeline.phase('project_initialization'):
                init_env = {**os.environ, 'PATH':str(bin_dir) + os.pathsep + os.environ.get('PATH',''),
                            'LAKE_ARTIFACT_CACHE':'false', 'GIT_OPTIONAL_LOCKS':'0'}
                def prepare(args):
                    command = list(map(str,args))
                    began = time.monotonic()
                    with timeline.phase('project_initialization_command',command=command) as event:
                        result = _communicate_tree(command,timeout=_remaining(deadline),cwd=project_dir,
                            env=init_env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                            encoding='utf-8',errors='replace')
                        event['returncode'] = result.returncode
                    receipt.setdefault('preparation',[]).append({'command':command,'returncode':result.returncode,
                        'elapsed_seconds':round(time.monotonic()-began,3),
                        'stdout_sha256':hashlib.sha256(result.stdout.encode('utf-8')).hexdigest(),'stderr':result.stderr})
                    if result.returncode:
                        raise ValueError('Lake configuration initialization failed: ' + result.stderr[:3000])
                    return result.stdout
                # Reuse the existing locked/local dependency check before
                # invoking Lake. Never fetch, update, or build dependencies.
                _preflight_dependencies(project_dir,prepare)
                receipt['project_initialization'] = lean_environment.initialize_owned_outputs(project_dir,planned)
                if receipt['project_initialization']['load_configuration']:
                    prepare([lake,'--no-cache','--no-build','--keep-toolchain','env',lean,'--version'])
        with timeline.phase('environment_metadata'):
            query_diagnostics=[]
            metadata = lean_environment.project_build_metadata(project_dir,remaining=lambda:_remaining(deadline),
                                                              diagnostics=query_diagnostics, **metadata_options)
            receipt.update(metadata)
            if query_diagnostics:
                receipt['environment_check_failure']={'code':'project_environment_unavailable',
                    'observed':metadata, 'query_diagnostics':query_diagnostics}
                raise ValueError('Lean package metadata query did not complete')
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        receipt['error'] = 'Could not initialize Lean project: ' + str(exc)
        if hasattr(exc,'required_paths'):
            receipt['error_detail'] = {'code':'initialization_path_requires_authorization','paths':exc.required_paths}
        return finish()
    try:
        with timeline.phase('source_read', source=str(source)):
            source_bytes = source.read_bytes()
            code = source_bytes.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        receipt["error"] = f"Cannot read Lean source: {exc}"
        return finish()
    receipt["source_sha256"] = hashlib.sha256(source_bytes).hexdigest()
    try:
        # The compiler uses this directory for its removable probe and build scratch.
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt['source_snapshot'] = _freeze_source(source, receipt_path, source_bytes, pending=pending_snapshots)
    except (OSError, ValueError) as exc:
        receipt['error'] = f'Cannot freeze Lean source: {exc}'
        return finish()
    if _UNSAFE_PROOF.search(code):
        receipt["error"] = "Source contains 'sorry' or 'admit'; refusing strict check"
        return finish()
    if _AXIOM_DECL.search(code):
        receipt["error"] = "Source declares an axiom; refusing strict check"
        return finish()
    if theorem and (not isinstance(theorem, str) or any(ord(ch) < 32 for ch in theorem)):
        receipt["error"] = "Invalid theorem name"
        return finish()

    temp_path: Path | None = None
    export_file: Path | None = None
    try:
        with timeline.phase('compiler_content', file=str(lean)):
            preliminary = lean_environment.package_resolution(logical_args[0])
            arguments = lean_environment.path_resolution(logical_args)
            paths = lean_environment.cached_import_paths(project_dir,metadata)
            strict = [*paths,bin_dir.parent/'lib/lean',bin_dir]
            roots = [*strict,project_dir,source.parent,bin_dir.parent,*lean_environment.package_roots(logical_args[0])]
            if read_only_project:
                strict.extend([project_dir, *lean_environment.package_roots(logical_args[0])])
            aliases = [link['parent'] for resolution in (preliminary,arguments) for link in resolution['links']]
            selected = [Path(item['resolved']) for item in preliminary['paths'] if item['kind']!='directory']
            inventory.guard = lean_evidence.ResolutionChanges(roots,strict,aliases,inventory.budget,selected)
            inventory.guard.check()
            if (lean_environment.package_resolution(logical_args[0])!=preliminary
                    or lean_environment.path_resolution(logical_args)!=arguments
                    or lean_environment.cached_import_paths(project_dir,metadata)!=paths):
                raise ValueError('Lean roots changed while arming the continuous resolution guard')
            receipt["lean_binary_sha256"] = inventory.digest(lean)
            receipt['runtime_files'] = inventory.stamps(_runtime_files(bin_dir))
            inventory.protect([Path(s['path']) for s in receipt['runtime_files']])
            if inventory.digest(source) != receipt['source_sha256']:
                raise ValueError('Lean source changed after its initial read')
            if read_only_project:
                inventory.protect([source])
            arguments = lean_environment.path_resolution(logical_args)
            inventory.pin_links(arguments)
            layout = lean_environment.package_resolution(logical_args[0])
            inventory.pin_links(layout)
            if (lean_environment.package_resolution(logical_args[0]) != layout
                    or lean_environment.path_resolution(logical_args) != arguments
                    or [p.resolve() for p in logical_args] != [project_dir,source,bin_dir]):
                raise ValueError('Lean package path changed while acquiring its junction guards')
            receipt['logical_arguments'] = [str(p) for p in logical_args]
            receipt['argument_resolution'] = arguments
            receipt['package_resolution'] = layout
            receipt['configuration_files'] = inventory.stamps(lean_environment.configuration_files(project_dir))
            inventory.protect([Path(s['path']) for s in receipt['configuration_files']])
            attachments = inventory.capture_literal_includes(source, code)
            if attachments:
                receipt['literal_includes'] = attachments
        receipt['source_roots'] = lean_environment.library_specs(project_dir)
        receipt['build_configuration_sha256'] = lean_environment.build_configuration(project_dir)
        common = {"cwd": _paper_work or project_dir, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True,
                  "encoding": "utf-8", "errors": "replace"}
        version = _communicate_tree([str(lean), "--version"], timeout=min(_remaining(deadline), 15), **common)
        receipt["lean_version"] = version.stdout.strip() or version.stderr.strip()
        if version.returncode:
            receipt["returncode"] = version.returncode
            receipt["stderr"] = version.stderr
            receipt["error"] = "Could not read Lean version"
            return finish()
        matches, mismatch = lean_environment.toolchain_matches(project_dir, bin_dir, receipt["lean_version"])
        if not matches:
            receipt["error"] = mismatch
            return finish()

        env = os.environ.copy()
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        if _paper_work is not None:
            env.update(TMP=str(_paper_work), TEMP=str(_paper_work), TMPDIR=str(_paper_work),
                       GIT_OPTIONAL_LOCKS='0')
        elan_home = (bin_dir.parent.parent.parent
                     if bin_dir.parent.parent.name.casefold() == "toolchains"
                     else bin_dir.parent.parent)
        env.setdefault("ELAN_HOME", str(elan_home))
        packages = project_dir / ".lake" / "packages"
        if packages.is_dir():
            safe_dirs = [str(p.resolve()).replace("\\", "/") for p in packages.iterdir() if p.is_dir()]
            try:
                git_count = int(env.get("GIT_CONFIG_COUNT", "0"))
            except ValueError:
                git_count = 0
            for index, safe_dir in enumerate(safe_dirs, start=git_count):
                env[f"GIT_CONFIG_KEY_{index}"] = "safe.directory"
                env[f"GIT_CONFIG_VALUE_{index}"] = safe_dir
            env["GIT_CONFIG_COUNT"] = str(git_count + len(safe_dirs))
        version_numbers = re.search(r'\bversion\s+(\d+)\.(\d+)', receipt['lean_version'])
        modern = bool(version_numbers and tuple(map(int, version_numbers.groups())) >= (4, 35))
        receipt['import_paths'] = lean_environment.cached_import_paths(project_dir,receipt)
        owned_module, owners = None, []
        if modern:
            if inventory.digest(source) != receipt['source_sha256']:
                raise ValueError('Lean source changed before dependency preparation')
            receipt['import_paths'] = lean_environment.cached_import_paths(project_dir, receipt)
            env['LEAN_PATH'] = os.pathsep.join(receipt['import_paths'])
            env['LAKE_ARTIFACT_CACHE'] = 'false'
            phase = time.monotonic()
            with timeline.phase('owned_prepare'):
                owned_module, owners = _prepare_owned(source, project_dir, bin_dir, receipt['import_paths'],
                    env, deadline, receipt, receipt_path, inventory, timeline, paper_work=_paper_work,
                    pending_snapshots=pending_snapshots)
            receipt.setdefault('timings', {})['owned_prepare_seconds'] = round(time.monotonic() - phase, 3)
            if owners:
                selected_runner = receipt['runner'] = 'cached'
        checked_code = ('import ' + owned_module + '\n') if owned_module else code
        export_name, export_mode = (theorem, mode) if theorem else ("True", "declaration")
        extractor = Path(__file__).with_name("lean_dependencies.lean").read_text(encoding="utf-8")
        if modern:
            extractor = extractor.replace('let loadedArtifacts : Array String := #[] -- PHAROS_LOADED_ARTIFACTS',
                'let loadedArtifacts := env.header.regions.map (fun r => r.filePath.toString)')
            extractor = extractor.replace('let schemaVersion : Nat := 2 -- PHAROS_EXPORT_SCHEMA',
                                          'let schemaVersion : Nat := 3')
        if read_only_project and not owned_module:
            checked_code, module_input = _paper_audit_import(checked_code)
        else:
            checked_code, module_input = "import Lean\n" + checked_code, False
        if module_input:
            extractor = 'meta section\n' + extractor
        checked_code += "\n\n" + extractor
        encoded_owners = json.dumps(json.dumps(owners, ensure_ascii=False), ensure_ascii=False)
        encoded_name = json.dumps(export_name, ensure_ascii=False)
        checked_code += f'\n#pharos_dependencies_v1 "{export_mode}" {encoded_name} {encoded_owners}\n'
        if module_input:
            checked_code += 'end\n'
        receipt["dependency_extractor_sha256"] = hashlib.sha256(extractor.encode("utf-8")).hexdigest()
        with tempfile.NamedTemporaryFile("w", suffix=".lean", prefix=".pharos-check-", dir=_paper_work or source.parent,
                                         encoding="utf-8", newline="", delete=False) as temp:
            temp.write(checked_code)
            temp_path = Path(temp.name)
            diagnostic_paths['check_source'] = str(temp_path)
            inventory.guard.private.add(temp_path)
        with tempfile.NamedTemporaryFile(suffix='.json', prefix='.pharos-export-',
                                         dir=_paper_work or receipt_path.parent, delete=False) as exported:
            export_file = Path(exported.name)
            diagnostic_paths['export_file'] = str(export_file)
        env['PHAROS_EXPORT_FILE'] = str(export_file)
        if selected_runner == "cached":
            receipt["import_paths"] = lean_environment.cached_import_paths(project_dir, receipt)
            env["LEAN_PATH"] = os.pathsep.join(receipt["import_paths"])
            command = [str(lean)]
            if read_only_project and not owned_module:
                local_module = _source_module(source, receipt['source_roots'])
                source_root = project_dir if source.is_relative_to(project_dir) else source.parent
                options = []
                if local_module:
                    library = lean_environment.owner(local_module, receipt['source_roots'])
                    source_root, options = library['source_root'], library['lean_args']
                    if any(not arg.startswith('-D') for arg in options):
                        raise ValueError('Cannot certify untracked compiler plugins or arbitrary Lean command-line options')
                command.extend(['--stdin', '-R', str(source_root), *options, str(source)])
            else:
                command.append(str(temp_path))
        else:
            if theorem:
                receipt['import_paths'] = lean_environment.cached_import_paths(project_dir, receipt)
            command = [str(lake), "env", str(lean), str(temp_path)]
        started_ns = time.time_ns()
        inventory.guard.check()
        phase = time.monotonic()
        with (
            timeline.phase('target_execution', declaration=theorem) as event,
            lean_evidence.pinned_bytes(temp_path, checked_code.encode('utf-8')),
            contextlib.ExitStack() as input_files
        ):
            if read_only_project and not owned_module:
                common['stdin'] = input_files.enter_context(temp_path.open('rb'))
            proc = _communicate_tree(command, timeout=_remaining(deadline), env=env, **common)
            inventory.guard.check()
            event['returncode'] = proc.returncode
        receipt.setdefault('timings', {})['lean_seconds'] = round(time.monotonic() - phase, 3)
        receipt["returncode"] = proc.returncode
        receipt["stdout"] = proc.stdout
        receipt["stderr"] = proc.stderr
        if proc.returncode:
            receipt["error"] = "Lean returned a nonzero exit code"
        else:
            audit_output = proc.stdout
            with timeline.phase('declaration_output', declaration=theorem):
                dependencies, audit_output = _dependency_output(audit_output, export_name, export_mode, export_file)
            root = next(node for node in dependencies['nodes'] if node['name'] == export_name)
            if theorem:
                receipt['root_declaration'] = root
                receipt['declaration'] = theorem + ' : ' + root['statement']
            receipt['proof_status'] = 'unchecked'
            phase = time.monotonic()
            if dependencies['schema_version'] == 3:
                with timeline.phase('evidence_manifest', declaration=theorem):
                    receipt['dependency_manifest'] = lean_evidence.capture(
                        dependencies['imports'], receipt['import_paths'], bin_dir, started_ns,
                        loaded_artifacts=dependencies['loaded_artifacts'], source_roots=receipt['source_roots'],
                        budget=lambda: _remaining(deadline), inventory=inventory)
            else:
                receipt['dependency_manifest'] = lean_evidence.capture(
                    dependencies['imports'], receipt['import_paths'], bin_dir, started_ns,
                    budget=lambda: _remaining(deadline), inventory=inventory)
            receipt.setdefault('timings', {})['manifest_seconds'] = round(time.monotonic() - phase, 3)
            if read_only_project:
                bound = {item['module'] for item in owners}
                if any(lean_environment.owner(imp['module'], receipt['source_roots']) and imp['module'] not in bound
                       for imp in receipt['dependency_manifest']['imports']):
                    raise ValueError('Read-only Lean check loaded an owned import without a current verified build')
            _remaining(deadline)
            if capture_dependencies:
                receipt["dependencies"] = dependencies
            receipt["stdout"] = audit_output
            if mode == 'declaration' or not theorem:
                receipt.update(status='checked', proof_status='not_checked')
                return finish()
            ok, axioms, error = _audit_axioms(audit_output, theorem)
            receipt["axioms"] = axioms
            if ok:
                receipt["status"] = "verified" if root.get('has_proof') else 'formalized'
                receipt['proof_status'] = 'verified' if root.get('has_proof') else 'unproved'
            else:
                receipt['proof_status'] = 'rejected'
                receipt["error"] = error
    except subprocess.TimeoutExpired as exc:
        receipt["error"] = f"Lean check timed out after {timeout:g} seconds (total lock, preparation, build and evidence budget)"
        receipt["stdout"] = exc.output or ""
        receipt["stderr"] = exc.stderr or ""
    except (OSError, ValueError, KeyError, TypeError) as exc:
        receipt["error"] = f"Could not run Lean: {exc}"
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        if export_file is not None:
            export_file.unlink(missing_ok=True)
    return finish()


def _check_with_lock(file: str | Path, project: str | Path, *, theorem: str | None = None,
               timeout: float = 60, result_file: str | Path | None = None,
               toolchain_bin: str | Path | None = None, capture_declaration: bool = False,
               capture_dependencies: bool = False, runner: str | None = None,
               mode: str = 'proof', deadline: float | None = None, read_only_project: bool = False, publication: dict,
               runtime_root=None, real_started=None, real_deadline=None, compact_failures=False) -> dict[str, Any]:
    """One budget and one shared-source lock cover preparation, builds and the check."""
    started = time.monotonic()
    deadline = min(started + timeout, deadline) if deadline is not None else started + timeout
    timeline = _Timeline(started, deadline)
    if real_started is not None:
        timeline.real_started, timeline.real_deadline = real_started, real_deadline
    timeline.publication=publication
    options = dict(theorem=theorem, timeout=timeout, result_file=result_file,
                   toolchain_bin=toolchain_bin, capture_declaration=capture_declaration,
                   capture_dependencies=capture_dependencies, runner=runner, mode=mode,
                   read_only_project=read_only_project, compact_failures=compact_failures)
    directory = Path(project).expanduser().resolve()
    source = Path(file).expanduser().resolve()
    destination = (Path(result_file).expanduser().resolve() if result_file else
                   Path(str(source) + '.pharos-result.json'))
    safe_destination = not read_only_project
    try:
        with timeline.phase('project_resolution'):
            libraries = lean_environment.library_specs(directory)
            if read_only_project:
                bin_path = (Path(toolchain_bin).expanduser().resolve() if toolchain_bin else
                            lean_environment.toolchain_bin(directory))
                lean_environment.paper_receipt_directories(directory, libraries, bin_path, destination)
                safe_destination = True
        if timeout <= 0 or not directory.is_dir():
            return _check_file_locked(file, project, **options)
        if destination.exists():
            raise FileExistsError('The destination already holds an immutable receipt')
        with contextlib.ExitStack() as stack:
            with timeline.phase('lock_wait') as event:
                while True:
                    _remaining(deadline)
                    keys = lean_environment.project_lock_keys(directory, source_root=source.parent)
                    with contextlib.ExitStack() as attempt:
                        if attempt.enter_context(lean_environment.project_lock(
                            directory, source_root=source.parent, keys=keys
                        )):
                            stack.enter_context(attempt.pop_all())
                            event['scopes'] = list(keys)
                            break
                    time.sleep(min(0.05, _remaining(deadline)))
            if read_only_project:
                safe_destination = False
                protected = lean_environment.paper_receipt_directories(
                    directory, lean_environment.library_specs(directory), bin_path, destination)
                safe_destination = True
                scratch = lean_environment.paper_runtime(runtime_root, source=source, protected=protected)
                options['_paper_work'] = Path(stack.enter_context(
                    tempfile.TemporaryDirectory(prefix='paper-', dir=scratch)))
            return _check_file_locked(file, project, _deadline=deadline, _timeline=timeline,
                                      _locked_project=directory, _locked_source=source, **options)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        receipt = {'schema_version': 2, 'mode': mode, 'status': 'error', 'source': str(source),
                   'project': str(directory), 'result': str(destination) if safe_destination else None, 'theorem': theorem,
                   'error': (f'Lean check timed out after {timeout:g} seconds (total lock, preparation, build and evidence budget)'
                             if isinstance(exc, subprocess.TimeoutExpired) else str(exc)),
                   'returncode': None, 'stdout': '', 'stderr': '', 'timings': timeline.report()}
        return (_write_failure(destination, receipt, timeline, persist=not compact_failures)
                if safe_destination else receipt)


def check_file(file: str | Path, project: str | Path, *, theorem: str | None = None,
               timeout: float = 60, result_file: str | Path | None = None,
               toolchain_bin: str | Path | None = None, capture_declaration: bool = False,
               capture_dependencies: bool = False, runner: str | None = None,
               mode: str = 'proof', deadline: float | None = None,
               publication: dict | None = None, read_only_project: bool = False,
               runtime_root: str | Path | None = None, compact_failures: bool = False) -> dict[str, Any]:
    """The optional output records actual visibility and return times separately from the immutable bytes."""
    real_start=time.perf_counter()
    start=time.monotonic()
    limit=min(start+timeout,deadline) if deadline is not None else start+timeout
    # An external monotonic deadline may be coarser than Windows QPC. Deduct
    # one tick only when that external deadline actually shortens the budget.
    budget=limit-start
    if deadline is not None and deadline<start+timeout:
        budget=max(0,budget-time.get_clock_info('monotonic').resolution)
    timing=publication if publication is not None else {}
    result=_check_with_lock(file,project,theorem=theorem,timeout=timeout,result_file=result_file,
        toolchain_bin=toolchain_bin,capture_declaration=capture_declaration,capture_dependencies=capture_dependencies,
        runner=runner,mode=mode,deadline=limit,publication=timing,read_only_project=read_only_project,
        runtime_root=runtime_root,
        real_started=real_start,real_deadline=real_start+budget,compact_failures=compact_failures)
    end=time.monotonic()
    timing['return_seconds']=time.perf_counter()-real_start
    timing['deadline_seconds']=budget
    if (end>limit or timing['return_seconds']>budget) and result.get('status') in {'verified','formalized','checked'}:
        late_archive = timing.get('archived_after_seconds',0) > timing['deadline_seconds']
        return {'status':'error','proof_status':'unchecked','result':None,'committed_receipt':result['result'],
                'error':'Lean mathematical evidence was archived; the complete API call exceeded its deadline',
                'error_detail':{'code':'timeout','stage':'late_durable_publication' if late_archive else 'release_after_commit'},
                'publication':dict(timing)}
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check Lean source in an existing Lake project")
    parser.add_argument("file", help="Lean source file")
    parser.add_argument("--project", required=True, help="existing Lake project directory")
    parser.add_argument("--theorem", help="audit this theorem using #print axioms")
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--result", help="receipt JSON path (default: FILE.lean.pharos-result.json)")
    parser.add_argument("--toolchain-bin", help="directory with selected lean.exe and lake.exe")
    parser.add_argument("--capture-declaration", action="store_true")
    parser.add_argument("--mode", choices=("proof", "statement", "declaration"), default="proof")
    parser.add_argument("--runner", choices=("lake", "cached"), default=None)
    args = parser.parse_args(argv)
    result = check_file(args.file, args.project, theorem=args.theorem, timeout=args.timeout,
                        result_file=args.result, toolchain_bin=args.toolchain_bin,
                        capture_declaration=args.capture_declaration, runner=args.runner, mode=args.mode)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in {"checked", "verified", "formalized"} else 1


if __name__ == "__main__":
    raise SystemExit(main())

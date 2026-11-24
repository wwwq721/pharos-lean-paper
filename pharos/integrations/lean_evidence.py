"""Fingerprint actual imported Lean artifacts, with one shared freshness policy."""
from __future__ import annotations

import hashlib
import ctypes
import json
import re
import time
import threading
from contextlib import contextmanager
from functools import lru_cache
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from pharos.integrations import lean_environment


def graph_id(receipt_sha256: str) -> str:
    return hashlib.sha256(receipt_sha256.encode('ascii')).hexdigest()[:24]


def declaration_identity_context(receipt):
    """Hash large shared inputs once per receipt, not once per declaration."""
    imports = receipt.get('dependency_manifest', {}).get('imports', [])
    environment = {'imports': imports, 'lean_toolchain': receipt.get('lean_toolchain'),
        'lean_binary_sha256': receipt.get('lean_binary_sha256'),
        'lake_manifest_sha256': receipt.get('lake_manifest_sha256'),
        'build_configuration_sha256': receipt.get('build_configuration_sha256')}
    fingerprint = hashlib.sha256(json.dumps(environment, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    owned = receipt.get('owned_build', {})
    revisions = {}
    for built in owned.get('modules', []) if isinstance(owned, dict) else []:
        inputs = {'input_fingerprint': built['input_fingerprint'], 'artifacts': built['artifacts']}
        revisions[built['module']] = hashlib.sha256(json.dumps(inputs, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    return {'environment': fingerprint, 'owned': revisions, 'modules': {},
            'imports': {item['module']: item for item in imports}}


def declaration_identity(locator, receipt, node, context=None):
    module = node.get('module', '<current-source>')
    if module == '<current-source>':
        module = 'source:' + locator['source']
    context = declaration_identity_context(receipt) if context is None else context
    if node.get('module') in context['owned']:
        return module, context['owned'][node['module']]
    if module not in context['modules']:
        own = context['imports'].get(node.get('module'))
        inputs = {'module': module, 'files': own.get('files') if own else None,
                  'source_sha256': None if own else locator['source_sha256'],
                  'environment': context['environment']}
        if not own and receipt.get('literal_includes'):
            inputs['literal_includes'] = receipt['literal_includes']
        context['modules'][module] = hashlib.sha256(json.dumps(inputs, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    inputs = {'module_inputs': context['modules'][module],
              'statement': node.get('statement'), 'definition_body': node.get('definition_body')}
    revision = hashlib.sha256(json.dumps(inputs, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    return module, revision


@lru_cache(maxsize=1)
def _create_file_api():
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32',use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p,
                       wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    return create


def _windows_handle(path, share, access, flags=0x80):
    result = _create_file_api()(str(path),access,share,None,3,flags,None)
    if result == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(),f'Cannot protect Lean file: {path}')
    return result


def _release_handle(handle):
    ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))


@contextmanager
def pinned_bytes(path, data):
    """Bind generated compiler inputs to exactly the bytes passed to the writer."""
    handle = _windows_handle(path,1,0x80000000)
    try:
        if path.read_bytes() != data:
            raise ValueError('Generated Lean input changed before execution: '+str(path))
        yield
    finally:
        _release_handle(handle)


@contextmanager
def private_publication(path):
    # Windows readers cannot open the staged inode while its visible name and deadline
    # are being committed. Allow the publishing process to create/remove its hard link.
    if os.name != 'nt':
        raise OSError('This Windows Lean runner requires deny-read sharing for bounded publication')
    handle = _windows_handle(path, 6, 0x10000)
    try:
        yield
    finally:
        _release_handle(handle)


class DirectoryChanges:
    """Keep kernel change signals armed during the final path/set check and reader handoff."""

    def __init__(self, roots, *, witness=None, recursive=True):
        from ctypes import wintypes
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        watch = self.kernel.FindFirstChangeNotificationW
        watch.argtypes = (wintypes.LPCWSTR, wintypes.BOOL, wintypes.DWORD)
        watch.restype = wintypes.HANDLE
        self.handles = {}
        try:
            for root in sorted({Path(p).resolve() for p in roots if Path(p).is_dir()}, key=lambda p:len(p.parts)):
                if recursive and any(root.is_relative_to(parent) for parent in self.handles):
                    continue
                # Existing inputs are pinned independently. Where the already-reserved
                # witness is written, monitor names only to exclude its own size/write.
                flags = 1 | 2 | 4
                if witness is None or not witness.is_relative_to(root):
                    flags |= 8 | 16
                handle = watch(str(root), recursive, flags)
                if handle == ctypes.c_void_p(-1).value:
                    raise OSError(ctypes.get_last_error(), f'Cannot watch Lean input directory {root}')
                self.handles[root] = handle
        except BaseException:
            self.close()
            raise

    def check(self):
        for root,handle in self.handles.items():
            if self.kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) != 258:  # WAIT_TIMEOUT
                raise ValueError(f'Lean input directory changed during commit: {root}')

    def close(self):
        for handle in self.handles.values():
            self.kernel.FindCloseChangeNotification(ctypes.c_void_p(handle))
        self.handles.clear()


RESOLUTION_GUARD = 'windows-named-directory-events-v1'


class ResolutionChanges:
    """Retain kernel notifications from before discovery through compilation and publication."""

    def __init__(self, roots, strict_roots, parents, budget, selected_files=()):
        import pywintypes
        import win32file
        import win32event
        self.file, self.event = win32file, win32event
        self.win_error = pywintypes.error
        self.budget = budget
        self.roots = [Path(p).resolve() for p in strict_roots]
        self.selected_files = set(selected_files)
        self.junction_leases = []
        self.monitors = []
        self.failure = None
        self.allowed = set()
        self.private = set()
        self.lock = threading.RLock()
        # Windows cancels outstanding directory reads when the issuing thread
        # exits. The publication observer is short lived. Keep all re-arms on
        # one worker that survives every consumer until the check is closed.
        self.reader = ThreadPoolExecutor(max_workers=1,thread_name_prefix='Lean directory notifications')
        self.generation = 0
        try:
            recursive = []
            for path in sorted({Path(p).resolve() for p in roots if Path(p).is_dir()},key=lambda p:len(p.parts)):
                if not any(path.is_relative_to(ancestor) for ancestor in recursive):
                    recursive.append(path)
            registrations = set()
            def monitor_root(root,subtree):
                if (root,subtree) in registrations:
                    return
                budget()
                for mask,kind in ((2,'directory'),(1|4|8|16,'file')):
                    handle = win32file.CreateFile(str(root),1,7,None,3,0x02000000|0x40000000,None)
                    buffer = win32file.AllocateReadBuffer(65536)
                    overlap = pywintypes.OVERLAPPED()
                    overlap.hEvent = win32event.CreateEvent(None,True,False,None)
                    # Each filter needs its own directory handle/kernel event stream.
                    monitor = (root,subtree,handle,buffer,overlap,mask,kind)
                    self.monitors.append(monitor)
                    self._arm(monitor)
                registrations.add((root,subtree))
            for root in recursive:
                monitor_root(root,True)
            for parent in set(parents):
                monitor_root(Path(parent),False)
            # ReadDirectoryChangesW does not traverse a descendant junction.
            # Arm the physical target before enumerating it, then pin the link
            # object itself. Discovery ends before the first Lean import.
            visited = set()
            pending = list(recursive)
            while pending:
                directory = pending.pop()
                if directory in visited:
                    continue
                visited.add(directory)
                budget()
                with os.scandir(directory) as entries:
                    for entry in entries:
                        logical = Path(entry.path)
                        info = entry.stat(follow_symlinks=False)
                        if not getattr(info,'st_reparse_tag',0):
                            if entry.is_dir(follow_symlinks=False):
                                pending.append(logical)
                            continue
                        layout = lean_environment.path_resolution([logical])
                        for link in layout['links']:
                            alias = Path(link['path'])
                            self.junction_leases.append(_windows_handle(alias,1,0x81,0x02000000|0x00200000))
                            monitor_root(Path(link['parent']),False)
                        target = logical.resolve()
                        if target.is_file():
                            self.junction_leases.append(_windows_handle(target,1,0x80000000))
                            monitor_root(target.parent,False)
                            continue
                        if not any(target.is_relative_to(r) for r in recursive):
                            monitor_root(target,True)
                            recursive.append(target)
                        if any(logical.is_relative_to(r) for r in self.roots) and target not in self.roots:
                            self.roots.append(target)
                        if lean_environment.path_resolution([logical]) != layout:
                            raise ValueError('Lean nested junction changed during guard setup: '+str(logical))
                        pending.append(target)
            self.check()
        except self.win_error as exc:
            self.close()
            raise OSError(f'Cannot monitor Lean input resolution: {exc}') from exc
        except BaseException:
            self.close()
            raise

    def _arm(self, monitor):
        _,subtree,handle,buffer,overlap,mask,_ = monitor
        self.event.ResetEvent(overlap.hEvent)
        self.file.ReadDirectoryChangesW(handle,buffer,subtree,mask,overlap)

    def check(self):
        try:
            self.reader.submit(self._drain).result()
        except self.win_error as exc:
            self.failure = f'Cannot read Lean input resolution changes: {exc}'
            raise ValueError(self.failure) from exc

    def _drain(self):
        with self.lock:
            if self.failure:
                raise ValueError(self.failure)
            for monitor in self.monitors:
                root,_,handle,buffer,overlap,_,kind = monitor
                while self.event.WaitForSingleObject(overlap.hEvent,0)==0:
                    size = self.file.GetOverlappedResult(handle,overlap,False)
                    if size<=0:
                        self.failure = 'Lean input directory change buffer overflow: '+str(root)
                        raise ValueError(self.failure)
                    changes = list(self.file.FILE_NOTIFY_INFORMATION(buffer,size))
                    if not changes or any(action not in {1,2,3,4,5} or not name for action,name in changes):
                        self.failure = 'Unrecognized Lean directory notification: '+str(root)
                        raise ValueError(self.failure)
                    self._arm(monitor)
                    for action,name in changes:
                        path = root/name
                        if path in self.private or path in self.allowed:
                            continue
                        if action==3 and kind=='file' and path.is_dir():
                            # Adding a file also updates its parent's timestamps.
                            # Names are independently recorded by the persistent
                            # directory/file streams; existing junctions are pinned.
                            continue
                        # A new directory can change a namespace or source decision.
                        # Existing relevant files and names under import roots are
                        # recorded even when no trace remains by the next checkpoint.
                        relevant = (kind=='directory' or path in self.selected_files
                            or any(path.is_relative_to(p) for p in self.roots)
                            or path.suffix.lower() in {'.lean','.olean','.server','.private','.ir','.sig','.dll','.toml'}
                            or path.name in {'lean-toolchain','lake-manifest.json','package-overrides.json'})
                        if relevant:
                            self.failure = f'Lean resolution changed during execution ({action}): {path}'
                            raise ValueError(self.failure)

    @contextmanager
    def writing(self, paths):
        self.check()
        # Authorized output/namespace additions can affect previously negative
        # lookups. Never reuse a saved validation across such a change.
        self.generation += 1
        self.allowed.update(paths)
        try:
            yield
        finally:
            try:
                self.check()
            finally:
                self.allowed.difference_update(paths)

    def close(self):
        cancel = ctypes.WinDLL('kernel32',use_last_error=True).CancelIoEx
        try:
            for _,_,handle,_,overlap,_,_ in self.monitors:
                try:
                    # The initial read may originate on the main thread.
                    cancel(ctypes.c_void_p(int(handle)),None)
                    try:
                        self.file.GetOverlappedResult(handle,overlap,True)
                    except self.win_error as exc:
                        if exc.winerror != 995:
                            raise
                finally:
                    handle.Close()
                    overlap.hEvent.Close()
        finally:
            self.monitors.clear()
            self.reader.shutdown()
            for handle in self.junction_leases:
                _release_handle(handle)
            self.junction_leases.clear()


def publication_witness_path(path, protocol):
    nonce = protocol.get('nonce') if isinstance(protocol,dict) else None
    if not isinstance(nonce,str) or not re.fullmatch(r'[0-9a-f]{32}',nonce) or protocol.get('version') not in (1,2,3,4):
        raise ValueError('Invalid Lean publication protocol')
    return path.with_name(path.name + '.' + nonce + '.commit')


@lru_cache(maxsize=1)
def boot_identifier():
    # SystemBootEnvironmentInformation begins with the current boot's GUID.
    info = ctypes.create_string_buffer(32)
    length = ctypes.c_ulong()
    code = ctypes.WinDLL('ntdll').NtQuerySystemInformation(90, info, len(info), ctypes.byref(length))
    if code != 0 or length.value < 16 or not any(info.raw[:16]):
        raise OSError('Cannot establish the Windows boot identity for a bounded Lean publication')
    return info.raw[:16].hex()


class PublicationReader:
    """Observe the real candidate within its execution budget. This grants no public read."""

    def __init__(self, path, witness, nonce, sha, identity, deadline, started, watches):
        self.path, self.witness = path, witness
        self.nonce, self.sha, self.identity = nonce, sha, identity
        self.deadline, self.started, self.watches = deadline, started, watches
        self.confirmation = None
        self.failure = None
        self.cancelled = threading.Event()
        self.observer = threading.Thread(target=self._observe, daemon=True, name='Lean publication observation')
        self.observer.start()

    def _observe(self):
        try:
            while not self.cancelled.is_set() and time.perf_counter() < self.deadline:
                try:
                    raw = self.witness.read_bytes()
                    rows = raw.splitlines()
                    if len(rows)==3 and raw.endswith(b'\n'):
                        opened, decision, ready = map(json.loads,rows)
                        if (all(r.get('nonce')==self.nonce for r in (opened,decision,ready))
                                and opened['receipt_sha256']==self.sha and ready.get('ready') is True):
                            with self.path.open('rb') as seen:
                                if (not os.path.samestat(os.fstat(seen.fileno()),self.identity)
                                        or hashlib.file_digest(seen,'sha256').hexdigest()!=self.sha):
                                    raise ValueError('Lean public reader observed a different original')
                            for watch in self.watches:
                                watch.check()
                            observed = time.perf_counter()
                            if observed < self.deadline:
                                self.confirmation = {'nonce':self.nonce,'receipt_sha256':self.sha,
                                    'candidate_observed_seconds':observed-self.started,
                                    'scope':'mathematical_evidence_only'}
                            return
                except (PermissionError,FileNotFoundError,json.JSONDecodeError):
                    pass
                time.sleep(.001)
        except Exception as exc:
            self.failure = exc

    def close(self):
        self.cancelled.set()
        self.observer.join()


def require_publication(receipt, receipt_path=None, receipt_sha256=None):
    """Require a usable original and its durable witness for new successful checks."""
    if receipt.get('status') == 'error':
        return
    modules = (receipt.get('owned_build') or {}).get('modules',[])
    if modules and ((receipt.get('probe_context') or {}).get('protocol')==4
                    or any(module.get('binding_version')==4 for module in modules)):
        raise ValueError('Experimental v4 owned compilation lacked continuous input resolution checks; '
                         'the historical report requires a fresh check for mathematical use')
    if 'publication_protocol' not in receipt:
        if 'configuration_files' in receipt or (receipt.get('probe_context') or {}).get('protocol') in (3,4,5):
            raise ValueError('Lean success lacks its bounded publication protocol')
        return
    path = Path(receipt_path or receipt['result'])
    witness = publication_witness_path(path, receipt['publication_protocol'])
    try:
        raw = witness.read_bytes()
        rows = raw.splitlines()
        data = json.loads(rows[0])
        if (data['nonce'] == receipt['publication_protocol']['nonce']
                and data['receipt_sha256'] == (receipt_sha256 or digest(path))
                and 0 <= data['readable_seconds'] <= data['budget_seconds']):
            decision = data['readable_seconds']
            version = receipt['publication_protocol']['version']
            if version in (3,4) and len(rows)==4 and raw.endswith(b'\n'):
                prepared, ready = map(json.loads,rows[1:3])
                if (prepared.get('nonce')!=data['nonce'] or ready.get('nonce')!=data['nonce']
                        or ready.get('ready') is not True):
                    raise ValueError('Invalid Lean publication preparation')
                decision = prepared['decision_seconds']
                confirmation = json.loads(rows[3])
                if not confirmation or confirmation.get('receipt_sha256')!=data['receipt_sha256']:
                    raise ValueError('Lean public reader did not confirm this original')
                if 'live_until' in confirmation:
                    # Only the observer may turn a timely IPC exchange into a
                    # permanent decision; ordinary consumers wait for that decision.
                    raise ValueError('Lean public observation has not been recorded')
                if version==4:
                    if (confirmation.get('scope')=='mathematical_evidence_only'
                            and confirmation.get('nonce')==data['nonce']
                            and data['readable_seconds']<=decision<=confirmation['candidate_observed_seconds']<=data['budget_seconds']):
                        return
                    raise ValueError('Invalid independent observation of the Lean candidate')
            elif version == 2 and len(rows) == 3 and raw.endswith(b'\n'):
                prepared = json.loads(rows[1])
                if prepared['nonce'] != data['nonce']:
                    raise ValueError('Lean decision belongs to another original')
                decision = prepared['decision_seconds']
                confirmation = json.loads(rows[-1])
            elif version != 1 or len(rows) != 2:
                raise ValueError('Lean publication remains unconfirmed')
            else:
                confirmation = json.loads(rows[-1])
            if (confirmation['nonce'] == data['nonce'] and data['readable_seconds'] <= decision
                    <= confirmation['usable_seconds'] <= data['budget_seconds']):
                return
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        pass
    raise ValueError('Lean receipt has no matching on-time readability witness')

class CheckFiles:
    """One locked check: hash each input on first use, then hash it again at the end."""

    def __init__(self, budget: Callable[[], object]):
        self.budget = budget
        self.paths: dict[Path, Path] = {}
        self.parents: dict[Path, Path] = {}
        self.files: dict[Path, tuple[str, tuple[int, int, int, int]]] = {}
        self.metadata: dict[Path, Any] = {}
        self.prefixes: dict[tuple[tuple[Path, ...], str], Path] = {}
        self.manifest_resolution = None
        self.legacy_resolution = None
        self.leases = {}
        self.group_resolutions = {}
        self.source_includes = {}
        self.link_leases = {}
        self.guard = None

    def close(self):
        if self.guard:
            self.guard.close()
        for handle in [*self.leases.values(),*self.link_leases.values()]:
            _release_handle(handle)
        self.leases.clear()
        self.link_leases.clear()

    def pin_links(self, layout):
        # Open the reparse object itself. A normal file open follows it to the
        # target and cannot stop a rename/replacement of the lexical selector.
        aliases = {Path(link['path']) for link in layout['links']}
        components = set(aliases)
        for item in layout['paths']:
            for name in ('logical','resolved'):
                path = Path(item[name])
                components.update(path.parents)
                if item['kind']=='directory':
                    components.add(path)
        for link in layout['links']:
            parent = Path(link['parent'])
            components.update([parent,*parent.parents])
        for path in sorted(components,key=lambda p:len(p.parts)):
            if path in self.link_leases or path==path.parent or (path not in aliases and not path.is_dir()):
                continue
            self.budget()
            self.link_leases[path] = _windows_handle(path,1 if path in aliases else 3,
                                                     0x81,0x02000000|0x00200000)

    def release(self, path):
        handle = self.leases.pop(path,None)
        if handle is not None:
            _release_handle(handle)

    def protect(self, paths, *, verify=True):
        """Pin current input identities across the compiler and final commit (Windows)."""
        for path in paths:
            self.budget()
            path = self.resolve(path)
            if path in self.leases:
                continue
            if os.name == 'nt':
                self.leases[path] = _windows_handle(path,1,0x80000000)
            if verify and digest(path) != self.files[path][0]:
                raise ValueError(f'Lean input changed before its protected use: {path}')

    def resolve(self, path: Path) -> Path:
        path = path.absolute()
        if path not in self.paths:
            self.budget()
            parent = self.parents.get(path.parent)
            if parent is None:
                parent = self.parents[path.parent] = path.parent.resolve()
            info = path.lstat()
            reparse = bool(getattr(info, 'st_file_attributes', 0) & 0x400)
            resolved = path.resolve() if reparse or stat.S_ISLNK(info.st_mode) else parent / path.name
            self.paths[path] = resolved
            self.paths.setdefault(resolved, resolved)
            self.metadata.setdefault(resolved, resolved.stat() if reparse or stat.S_ISLNK(info.st_mode) else info)
        return self.paths[path]

    def digest(self, path: Path, *, refresh: bool = False) -> str:
        path = self.resolve(path)
        if refresh:
            self.files.pop(path, None)
            self.metadata.pop(path, None)
        if path not in self.files:
            self.budget()
            before = self.metadata.pop(path, None)
            if before is None:
                before = path.stat()
            with path.open('rb') as handle:
                value = hashlib.file_digest(handle, 'sha256').hexdigest()
            after = path.stat()
            key = lambda s: (s.st_mtime_ns, s.st_ctime_ns, s.st_size, s.st_ino)
            if key(before) != key(after):
                raise ValueError(f'Lean input changed while fingerprinting: {path}')
            self.files[path] = value, key(after)
        return self.files[path][0]

    def stamp(self, path: Path, *, refresh: bool = False) -> dict[str, str]:
        resolved = self.resolve(path)
        return {'path': str(resolved), 'sha256': self.digest(resolved, refresh=refresh)}

    def stamps(self, paths: list[Path]) -> list[dict[str, str]]:
        resolved = [self.resolve(path) for path in paths]
        unique = dict.fromkeys(resolved)
        executor = ThreadPoolExecutor(max_workers=4)
        try:
            by_path = dict(zip(unique, executor.map(self.stamp, unique)))
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
        return [by_path[path] for path in resolved]

    def capture_literal_includes(self, source, code):
        if source not in self.source_includes:
            names = lean_environment.literal_include_paths(source, code)
            layout = lean_environment.path_resolution(names)
            self.pin_links(layout)
            if lean_environment.path_resolution(names) != layout:
                raise ValueError('Lean source attachment resolution changed while protecting it')
            attachments = []
            for item in layout['paths']:
                path = Path(item['logical'])
                sha = None
                if item['kind'] == 'file':
                    sha = self.digest(path)
                    self.protect([path])
                attachments.append({'path': item['logical'], 'resolved': item['resolved'], 'sha256': sha})
            self.source_includes[source] = attachments
        return self.source_includes[source]

    def recheck_sets(self):
        # A fresh resolver also detects a changed directory junction or file symlink.
        final = CheckFiles(self.budget)
        for payload,paths,bin_dir,libraries in self.group_resolutions.values():
            check_group_inventory(payload,paths,bin_dir,libraries,self,resolver=final,check_hashes=False)
        if self.legacy_resolution:
            entries,paths,toolchain = self.legacy_resolution
            search = [Path(p).resolve() for p in paths]
            for entry in entries:
                self.budget()
                relative = Path(*entry['module'].split('.')).with_suffix('.olean')
                actual = next((r/relative for r in [*search,toolchain.parent/'lib/lean']
                               if (r/relative).is_file()), None)
                if actual is None or str(actual.resolve()) != entry['path']:
                    raise ValueError('Lean legacy import resolution changed: '+entry['module'])
                parts = _parts(actual)
                src = _source(entry['module'],actual,paths,toolchain,search)
                if src: parts.append(src)
                if [str(p.resolve()) for p in parts] != [f['path'] for f in entry['files']]:
                    raise ValueError('Lean legacy import files changed: '+entry['module'])
        if self.manifest_resolution:
            entries, paths, toolchain, libraries = self.manifest_resolution
            roots = [Path(p).resolve() for p in paths]
            for entry in entries:
                self.budget()
                name = entry['module']
                artifact = resolve_module(name, paths, toolchain, roots, final)
                if str(artifact) != entry['path']:
                    raise ValueError(f'Lean module resolution changed during checking: {name}')
                expected = _actual_parts(entry, artifact)
                source = source_for(name, artifact, paths, toolchain, libraries, roots, final)
                if source:
                    expected.append(str(source))
                if expected != [item['path'] for item in entry['files']]:
                    raise ValueError(f'Lean module inputs changed during checking: {name}')
        for original, expected in self.paths.items():
            if final.resolve(original) != expected:
                raise ValueError(f'Lean input resolution changed during checking: {original}')
        for attachments in self.source_includes.values():
            _check_literal_includes(attachments)
        return final

    def recheck(self, *, sets=True) -> None:
        final = self.recheck_sets() if sets else CheckFiles(self.budget)
        def compare(item):
            path, (value, metadata) = item
            if final.digest(path) != value or final.files[final.resolve(path)][1] != metadata:
                raise ValueError(f'Lean input changed during checking: {path}')
        # Resolution is complete before these independent file reads. This is
        # bounded I/O parallelism, not a second Lean build scheduler.
        executor = ThreadPoolExecutor(max_workers=4)
        try:
            for _ in executor.map(compare, self.files.items()):
                pass
        finally:
            executor.shutdown(wait=True, cancel_futures=True)


def _resolve(path: Path, inventory: CheckFiles | None) -> Path:
    return inventory.resolve(path) if inventory else path.resolve()


def digest(path: Path) -> str:
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def _read_digest(path, cache):
    key = ('lean-content', str(path))
    if key not in cache:
        cache[key] = digest(path)
    return cache[key]


def _check_literal_includes(attachments, *, contents=None):
    for item in attachments:
        path = Path(item['path'])
        actual = path.resolve()
        expected = item['sha256']
        if actual != Path(item['resolved']) or actual.is_file() != (expected is not None):
            raise ValueError(f'Lean source attachment resolution changed: {path}')
        if expected is not None and contents is not None and _read_digest(actual, contents) != expected:
            raise ValueError(f'Lean source attachment contents changed: {path}')


def _actual_parts(entry, artifact):
    parts = [str(artifact)] if entry.get('has_data', True) else []
    if entry.get('has_data', True) and entry.get('module_is_module'):
        parts.extend([str(artifact) + '.server', str(artifact) + '.private'])
    if entry.get('ir_loaded') or entry.get('import_all'):
        signature = artifact.with_suffix('.ir.sig')
        if signature.is_file():
            parts.extend([str(signature), str(artifact.with_suffix('.ir'))])
    return parts


def _parts(path: Path) -> list[Path]:
    result = [path]
    server, private = Path(str(path) + '.server'), Path(str(path) + '.private')
    if server.is_file():
        result.append(server)
        if private.is_file():
            result.append(private)
    return result


def _source(module: str, artifact: Path, paths: list[str], toolchain: Path,
            resolved_paths: list[Path] | None = None, inventory: CheckFiles | None = None) -> Path | None:
    relative = Path(*module.split('.')).with_suffix('.lean')
    for base in resolved_paths if resolved_paths is not None else [Path(p).resolve() for p in paths]:
        if artifact.is_relative_to(base) and base.parts[-4:] == ('.lake', 'build', 'lib', 'lean'):
            candidate = base.parents[3] / relative
            if candidate.is_file():
                return _resolve(candidate, inventory)
    candidate = toolchain.parent / 'src' / 'lean' / relative
    return _resolve(candidate, inventory) if candidate.is_file() else None


def resolve_module(module: str, paths: list[str], toolchain: Path,
                   resolved_paths: list[Path] | None = None, inventory: CheckFiles | None = None) -> Path:
    """Match Lean's namespace-root search, including a missing shadowed module."""
    relative = Path(*module.split('.')).with_suffix('.olean')
    prefix = module.split('.')[0]
    roots = resolved_paths if resolved_paths is not None else [Path(p).resolve() for p in paths]
    if inventory:
        key = (tuple(roots + [toolchain.parent / 'lib' / 'lean']), prefix)
        if key not in inventory.prefixes:
            base = next((p for p in key[0] if (p / prefix).is_dir() or (p / (prefix + '.olean')).is_file()), None)
            if base is None:
                raise ValueError(f'Missing cached Lean module (no external build): {module}')
            inventory.prefixes[key] = base
        candidate = inventory.prefixes[key] / relative
        try:
            return inventory.resolve(candidate)
        except FileNotFoundError:
            raise ValueError(f'Missing cached Lean module (no external build): {module}: {candidate}') from None
    for base in roots + [toolchain.parent / 'lib' / 'lean']:
        if (base / prefix).is_dir() or (base / (prefix + '.olean')).is_file():
            candidate = base / relative
            if not candidate.is_file():
                raise ValueError(f'Missing cached Lean module (no external build): {module}: {candidate}')
            return candidate.resolve()
    raise ValueError(f'Missing cached Lean module (no external build): {module}')


def artifact_parts(artifact: Path) -> list[Path]:
    """Conservative build-input inventory; final checks export actually loaded files."""
    files = _parts(artifact)
    signature = artifact.with_suffix('.ir.sig')
    if signature.is_file():
        files.append(signature)
        body = artifact.with_suffix('.ir')
        if not body.is_file():
            raise ValueError(f'Missing cached Lean IR (no external build): {body}')
        files.append(body)
    return files


def check_group_inventory(payload,paths,bin_dir,libraries,inventory,*,resolver=None,check_hashes=True):
    roots=[Path(p).resolve() for p in paths]
    resolver=resolver or inventory
    actual={}
    for stamp in payload['files']:
        base=str(_base_artifact(Path(stamp['path'])))
        actual.setdefault(base,[]).append(stamp['path'])
    for entry in payload['modules']:
        inventory.budget()
        name=entry['module']
        p=resolve_module(name,paths,bin_dir,roots,resolver)
        if str(p)!=entry['path'] or [str(v) for v in artifact_parts(p)]!=entry['available']:
            raise ValueError('External Lean path or available parts changed: '+name)
        seen=actual.pop(str(p),[])
        if not seen or not set(seen).issubset(entry['available']):
            raise ValueError('Actual imported file is absent from its module: '+name)
        src=source_for(name,p,paths,bin_dir,libraries,roots,resolver)
        if (inventory.stamp(src) if src else None)!=entry['source']:
            raise ValueError('External Lean source changed: '+name)
    if actual or (check_hashes and inventory.stamps([Path(x['path']) for x in payload['files']])!=payload['files']):
        raise ValueError('External Lean input contents changed')


def source_for(module: str, artifact: Path, paths: list[str], toolchain: Path,
               source_roots: list[dict[str, Any]],
               resolved_paths: list[Path] | None = None, inventory: CheckFiles | None = None) -> Path | None:
    for library in source_roots:
        roots = library.get('module_roots', [library['name']])
        if not any(module == n or module.startswith(n + '.') for n in roots):
            continue
        expected = _resolve(Path(library['artifact_root']) / Path(*module.split('.')).with_suffix('.olean'), inventory)
        if _resolve(artifact, inventory) != expected:
            raise ValueError(f'Owned Lean module resolved outside its build directory: {module}')
        root = Path(library['source_root']).resolve()
        candidate = root / Path(*module.split('.')).with_suffix('.lean')
        if not candidate.is_file():
            raise ValueError(f'Missing or escaped owned Lean source: {module}')
        candidate = _resolve(candidate, inventory)
        if not candidate.is_relative_to(root):
            raise ValueError(f'Missing or escaped owned Lean source: {module}')
        return candidate
    return _source(module, artifact, paths, toolchain, resolved_paths, inventory)


def _base_artifact(path: Path) -> Path:
    text = str(path)
    for suffix in ('.olean.server', '.olean.private', '.ir.sig', '.ir', '.olean'):
        if text.endswith(suffix):
            return Path(text[:-len(suffix)] + '.olean')
    raise ValueError(f'Unexpected loaded Lean artifact: {path}')


def capture(imports: list[dict[str, str]], paths: list[str], toolchain: Path,
            started_ns: int, *, loaded_artifacts: list[str] | None = None,
            source_roots: list[dict[str, Any]] | None = None,
            budget: Callable[[], object] | None = None, inventory: CheckFiles | None = None) -> dict[str, Any]:
    if loaded_artifacts is not None:
        return _capture_loaded(imports, paths, toolchain, started_ns, loaded_artifacts,
                               source_roots or [], budget, inventory)
    entries = []
    resolved_paths = [Path(p).resolve() for p in paths]
    for imported in imports:
        if budget:
            budget()
        artifact = Path(imported['path']).resolve()
        if not artifact.is_file():
            raise ValueError(f"Imported Lean module disappeared: {artifact}")
        files = _parts(artifact)
        source = _source(imported['module'], artifact, paths, toolchain, resolved_paths)
        if source is not None:
            files.append(source)
        stamps = []
        for path in files:
            if budget:
                budget()
            stat = path.stat()
            if max(stat.st_mtime_ns, stat.st_ctime_ns) >= started_ns:
                raise ValueError(f"Lean dependency changed during checking: {path}")
            before = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
            value = inventory.digest(path) if inventory else digest(path)
            after = path.stat()
            if before != (after.st_mtime_ns, after.st_ctime_ns, after.st_size):
                raise ValueError(f"Lean dependency changed while fingerprinting: {path}")
            stamps.append({'path': str(path), 'sha256': value})
        entries.append({'module': imported['module'], 'path': str(artifact), 'files': stamps})
    if not entries:
        raise ValueError('Missing actual Lean import inventory')
    if inventory:
        inventory.legacy_resolution = entries,paths,toolchain
    return {'schema_version': 1, 'complete': True, 'imports': entries}


def _capture_loaded(imports, paths, toolchain, started_ns, loaded_artifacts, source_roots, budget=None, inventory=None):
    if not loaded_artifacts or not imports:
        raise ValueError('Missing actual Lean loaded-file inventory')
    grouped: dict[str, list[Path]] = {}
    resolved_loaded = []
    resolved_paths = [Path(p).resolve() for p in paths]
    for value in loaded_artifacts:
        if budget:
            budget()
        path = _resolve(Path(value), inventory)
        resolved_loaded.append(str(path))
        base = str(_base_artifact(path))
        if path not in grouped.setdefault(base, []):
            grouped[base].append(path)
    entries = []
    for imported in imports:
        if budget:
            budget()
        artifact = _resolve(Path(imported['path']), inventory)
        if resolve_module(imported['module'], paths, toolchain, resolved_paths, inventory) != artifact:
            raise ValueError(f'Lean module resolution changed during checking: {imported["module"]}')
        files = grouped.pop(str(artifact), [])
        if not files:
            raise ValueError(f'Lean import has no actually loaded files: {imported["module"]}')
        source = source_for(imported['module'], artifact, paths, toolchain, source_roots, resolved_paths, inventory)
        if source is not None:
            files.append(source)
        stamps = []
        for path in files:
            if budget:
                budget()
            if inventory:
                stamp = inventory.stamp(path)
                metadata = inventory.files[inventory.resolve(path)][1]
                if max(metadata[:2]) >= started_ns:
                    raise ValueError(f'Lean dependency changed during checking: {path}')
                stamps.append(stamp)
                continue
            before = path.stat()
            if max(before.st_mtime_ns, before.st_ctime_ns) >= started_ns:
                raise ValueError(f'Lean dependency changed during checking: {path}')
            value = digest(path)
            after = path.stat()
            if (before.st_mtime_ns, before.st_ctime_ns, before.st_size) != (
                    after.st_mtime_ns, after.st_ctime_ns, after.st_size):
                raise ValueError(f'Lean dependency changed while fingerprinting: {path}')
            stamps.append({'path': str(path), 'sha256': value})
        entries.append({**imported, 'path': str(artifact), 'files': stamps})
    if grouped:
        raise ValueError('Loaded Lean artifacts are absent from the actual import inventory')
    if inventory:
        inventory.manifest_resolution = entries, paths, toolchain, source_roots
    return {'schema_version': 2, 'complete': True, 'imports': entries,
            'loaded_artifacts': resolved_loaded}


def validate(receipt: dict[str, Any], *, receipt_path=None, receipt_sha256=None) -> None:
    require_publication(receipt, receipt_path, receipt_sha256)
    from pharos.request import CURRENT
    context = CURRENT.get()
    cache = context.get('readonly_evidence_cache') if isinstance(context, dict) else None
    cache = cache if isinstance(cache, dict) else None
    contents = cache if cache is not None else {}
    _check_literal_includes(receipt.get('literal_includes', []), contents=contents)
    manifest = receipt.get('dependency_manifest')
    if not isinstance(manifest, dict) or manifest.get('schema_version') not in {1, 2} or manifest.get('complete') is not True:
        raise ValueError('Historical evidence has no complete imported-artifact fingerprint; recheck required')
    project = Path(receipt['project'])
    paper_execution = receipt.get('paper_execution')
    environment_key = ('lean-environment', str(project), paper_execution)
    current = cache.get(environment_key) if cache is not None else None
    if current is None:
        options = {'read_only': True} if paper_execution == 'isolated-v1' else {}
        current = lean_environment.project_build_metadata(project, **options)
        if cache is not None:
            cache[environment_key] = current
    if any(current.get(key) != receipt.get(key) for key in ('lean_toolchain', 'lake_manifest_sha256', 'mathlib')):
        raise ValueError('Lean environment changed')
    # A new default toolchain must not silently reinterpret an old receipt.
    toolchain = Path(receipt['toolchain_bin']) if receipt.get('toolchain_bin') else lean_environment.toolchain_bin(project)
    compiler_key = ('lean-compiler', str(project), str(toolchain), receipt.get('lean_version'))
    binary_digest = cache.get(compiler_key) if cache is not None else None
    if binary_digest is None:
        if receipt.get('lean_version'):
            matches, reason = lean_environment.toolchain_matches(project, toolchain, receipt['lean_version'])
            if not matches:
                raise ValueError(reason)
        binary_digest = _read_digest(toolchain / 'lean.exe', contents)
        if cache is not None:
            cache[compiler_key] = binary_digest
    if binary_digest != receipt.get('lean_binary_sha256'):
        raise ValueError('Lean executable changed')
    if 'runtime_files' in receipt:
        runtime=[toolchain/'lean.exe',toolchain/'lake.exe',*sorted(toolchain.glob('*.dll'))]
        if [{'path':str(p),'sha256':_read_digest(p,contents)} for p in runtime]!=receipt['runtime_files']:
            raise ValueError('Lean runtime file inventory or contents changed')
    if 'configuration_files' in receipt:
        if [{'path':str(p.resolve()), 'sha256':_read_digest(p,contents)}
                for p in lean_environment.configuration_files(project)] != receipt['configuration_files']:
            raise ValueError('Lean package configuration set or contents changed')
    if 'package_resolution' in receipt:
        args = receipt['logical_arguments']
        if (lean_environment.path_resolution(args) != receipt['argument_resolution']
                or lean_environment.package_resolution(Path(args[0])) != receipt['package_resolution']):
            raise ValueError('Lean logical package or search path changed')
    paths_key = ('lean-paths', str(project), str(toolchain))
    prepared = cache.get(paths_key) if cache is not None else None
    if prepared is None:
        paths = lean_environment.cached_import_paths(project, current)
        resolved_paths = [Path(path).resolve() for path in paths]
        prepared = paths, resolved_paths
        if cache is not None:
            cache[paths_key] = prepared
    paths, resolved_paths = prepared
    if receipt.get('runner') == 'cached' and paths != receipt.get('import_paths'):
        raise ValueError('Lean import search directories changed')
    search = resolved_paths + [toolchain.parent / 'lib' / 'lean']
    entries = manifest.get('imports')
    if not isinstance(entries, list) or not entries:
        raise ValueError('Empty Lean dependency inventory')
    if manifest['schema_version'] == 2:
        configuration_key = ('lean-configuration', str(project))
        configuration = cache.get(configuration_key) if cache is not None else None
        if configuration is None:
            configuration = lean_environment.build_configuration(project), lean_environment.library_specs(project)
            if cache is not None:
                cache[configuration_key] = configuration
        if configuration[0] != receipt.get('build_configuration_sha256'):
            raise ValueError('Lean build configuration or source directory changed')
        if configuration[1] != receipt.get('source_roots', []):
            raise ValueError('Owned Lean source directories changed')
    shared_key = (manifest['schema_version'], tuple(paths), str(toolchain),
                  receipt.get('build_configuration_sha256'), lean_environment.fingerprint(receipt.get('source_roots', [])))
    for entry in entries:
        entry_key = ('lean-import', shared_key, lean_environment.fingerprint(entry))
        if cache is not None and entry_key in cache:
            continue
        artifact = Path(entry['path']).resolve()
        relative = Path(*entry['module'].split('.')).with_suffix('.olean')
        actual = (resolve_module(entry['module'], paths, toolchain, resolved_paths) if manifest['schema_version'] == 2 else
                  next((root / relative for root in search if (root / relative).is_file()), None))
        if actual is None or actual.resolve() != artifact:
            raise ValueError(f"Lean module resolution changed: {entry['module']}")
        if manifest['schema_version'] == 1:
            expected_parts = [str(path.resolve()) for path in _parts(artifact)]
        else:
            expected_parts = _actual_parts(entry, artifact)
        recorded_parts = [item['path'] for item in entry['files'] if not item['path'].endswith('.lean')]
        if expected_parts != recorded_parts:
            raise ValueError(f"Lean module artifact parts changed: {entry['module']}")
        for item in entry['files']:
            if _read_digest(Path(item['path']), contents) != item['sha256']:
                raise ValueError(f"Lean dependency contents changed: {item['path']}")
        if manifest['schema_version'] == 2:
            source = source_for(entry['module'], artifact, paths, toolchain,
                                receipt.get('source_roots', []), resolved_paths)
            recorded_sources = [i['path'] for i in entry['files'] if i['path'].endswith('.lean')]
            if recorded_sources != ([str(source)] if source else []):
                raise ValueError(f'Lean source resolution changed: {entry["module"]}')
        if cache is not None:
            cache[entry_key] = True
    if manifest['schema_version'] == 2:
        build_key = ('lean-owned-build', shared_key, receipt.get('lean_binary_sha256'),
                     tuple(entry['module'] for entry in entries), lean_environment.fingerprint(receipt.get('owned_build', {})))
        if cache is None or build_key not in cache:
            _validate_owned_build(receipt, cache, contents)
            if cache is not None:
                cache[build_key] = True


def _validate_owned_build(receipt: dict[str, Any], cache: dict | None = None, contents=None) -> None:
    if contents is None:
        contents = {}
    libraries = receipt.get('source_roots', [])
    required = {entry['module'] for entry in receipt['dependency_manifest']['imports']
                if lean_environment.owner(entry['module'], libraries)}
    if not required:
        return
    build = receipt.get('owned_build', {})
    schema=build.get('schema_version')
    if schema not in {1,2} or build.get('configuration_sha256') != receipt['build_configuration_sha256']:
        raise ValueError('Missing matching owned-source build evidence')
    groups = {group['group_id']: group for group in build.get('external_inputs', [])}
    records = {entry['module']: entry for entry in build.get('modules', []) if entry.get('returncode') == 0}
    if not required.issubset(records):
        raise ValueError('Owned import has no successful source-to-artifact build binding')
    checked_groups = set()
    checked_inventories = set()
    if schema==2:
        context=receipt['probe_context']
        if (context.get('protocol') not in {2,3,4,5} or context.get('tools')!=receipt.get('runtime_files')
                or (context.get('protocol') in (3,4,5) and context.get('configuration_files')!=receipt.get('configuration_files'))
                or (context.get('protocol') in (4,5) and context.get('package_resolution')!=receipt.get('package_resolution'))
                or (context.get('protocol')==5 and context.get('resolution_guard')!=RESOLUTION_GUARD)
                or context.get('search_paths')!=receipt['import_paths'] or context.get('configuration')!=build['configuration_sha256']
                or context.get('runtime_directory')!=receipt['toolchain_bin'] or context.get('mathlib')!=receipt.get('mathlib')):
            raise ValueError('Owned compilation environment differs from recorded dependency search')
        environment_key=lean_environment.fingerprint(context)
        current=CheckFiles(lambda:None)
    for name, entry in records.items():
        library = lean_environment.owner(name, libraries)
        if library is None:
            raise ValueError('Build receipt claims an unowned module')
        source = (Path(library['source_root']) / Path(*name.split('.')).with_suffix('.lean')).resolve()
        artifact = (Path(library['artifact_root']) / Path(*name.split('.')).with_suffix('.olean')).resolve()
        if (str(source) != entry['source'] or str(artifact) != entry['artifact']
                or _read_digest(source, contents) != entry['source_sha256']):
            raise ValueError(f'Owned build source changed: {name}')
        _check_literal_includes(entry.get('literal_includes', []), contents=contents)
        parts = [{'path': str(p), 'sha256': _read_digest(p, contents)} for p in artifact_parts(artifact)]
        if parts != entry['artifacts']:
            raise ValueError(f'Owned build products changed: {name}')
        group = groups.get(entry['external_group'])
        if group is None:
            raise ValueError('Owned build external-input inventory changed')
        if schema==2:
            req=group['request']
            key=lean_environment.fingerprint({'context':context,'request':req})
            inventory_id=group['inventory_id']
            if (entry.get('binding_version')!=context['protocol'] or entry.get('binding_status')!='complete'
                    or (context['protocol']==5 and entry.get('resolution_guard')!=RESOLUTION_GUARD)
                    or entry.get('environment_key')!=environment_key or req['options']!=library['lean_args']
                    or req['owned']!=entry['own_inputs'] or group['request_key']!=key
                    or group['group_id']!=lean_environment.group_identity(key,inventory_id,group['owned_loaded'])
                    or any(s not in entry['own_inputs'] for _,s in group['owned_loaded'])):
                raise ValueError('Invalid owned module checkpoint or import request')
            if inventory_id not in checked_inventories:
                payload=build['inventories'][inventory_id]
                if lean_environment.fingerprint(payload)!=inventory_id:
                    raise ValueError('Recorded actual Lean inputs were modified')
                check_group_inventory(payload,receipt['import_paths'],Path(receipt['toolchain_bin']),libraries,current)
                checked_inventories.add(inventory_id)
        elif group['group_id'] not in checked_groups:
            if lean_environment.fingerprint(group['files']) != group['group_id']:
                raise ValueError('Owned build external-input inventory changed')
            group_key = ('lean-owned-external-group', group['group_id'])
            if cache is None or group_key not in cache:
                for item in group['files']:
                    if _read_digest(Path(item['path']), contents) != item['sha256']:
                        raise ValueError(f'Owned build input changed: {item["path"]}')
                if cache is not None:
                    cache[group_key] = True
            checked_groups.add(group['group_id'])
        for item in entry['own_inputs']:
            if _read_digest(Path(item['path']), contents) != item['sha256']:
                raise ValueError(f'Owned build input changed: {item["path"]}')
        fingerprint = (lean_environment.module_binding(entry['source_sha256'],group['group_id'],entry['own_inputs'],
                    environment_key, library['lean_args'], version=context['protocol'],
                    literal_includes=entry.get('literal_includes')) if schema==2 else lean_environment.fingerprint({'source': entry['source_sha256'], 'external': group['group_id'],
                    'owned': entry['own_inputs'], 'configuration': receipt['build_configuration_sha256'],
                    'compiler': receipt['lean_binary_sha256'], 'options': library['lean_args']}))
        if fingerprint != entry['input_fingerprint']:
            raise ValueError(f'Owned source-to-artifact binding changed: {name}')

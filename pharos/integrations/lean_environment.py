"""Read the Lake/Lean environment recorded by both checks and evidence validation."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager, ExitStack
from pathlib import Path
from typing import Any

from pharos.platform import file_lock


def project_lock_keys(project, *, source_root=None):
    """Identify overlapping projects, source trees and output trees."""
    directories = [Path(source_root)] if source_root is not None else []
    if project is not None:
        project = Path(project).expanduser().resolve()
        directories.extend([project, project / '.lake/build/lib/lean'])
        for library in library_specs(project):
            directories.extend(Path(library[key]) for key in ('source_root', 'artifact_root'))
    keys = set()
    for directory in directories:
        directory = directory.resolve()
        # Keep both the namespace and the physical directory identity. The
        # namespace survives initialization; the identity joins volume aliases.
        keys.add(fingerprint(['path', os.path.normcase(str(directory))]))
        try:
            info = directory.stat()
        except FileNotFoundError:
            continue
        if info.st_ino:
            keys.add(fingerprint(['directory', info.st_dev, info.st_ino]))
    return tuple(sorted(keys))


@contextmanager
def _scope_lock(key):
    if os.name != 'nt':
        directory = Path('/tmp') / ('pharos-lean-locks-' + str(os.getuid()))
        directory.mkdir(mode=0o700, exist_ok=True)
        with file_lock(directory / (key + '.lock'), blocking=False) as acquired:
            yield acquired
        return

    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    # One Windows-wide name across runtimes and sessions. Access denial is
    # an error, so a different process can never choose a second lock.
    handle = kernel.CreateMutexW(None, False, 'Global\\PharosLean-' + key)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = kernel.WaitForSingleObject(handle, 0)
        if result not in (0, 0x80, 0x102):
            raise ctypes.WinError(ctypes.get_last_error())
        acquired = result != 0x102
        try:
            yield acquired
        finally:
            if acquired and not kernel.ReleaseMutex(handle):
                raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


@contextmanager
def project_lock(project, *, source_root=None, keys=None):
    """Try acquiring every shared scope, using one order in every caller."""
    if keys is None:
        keys = project_lock_keys(project, source_root=source_root)
    with ExitStack() as stack:
        acquired = all(stack.enter_context(_scope_lock(key)) for key in keys)
        yield acquired and project_lock_keys(project, source_root=source_root) == keys


def configured_project(config):
    return config.get('lean_project') or os.environ.get('PHAROS_LEAN_PROJECT')


def paper_input_directories(project, libraries, toolchain):
    """Include shared package outputs even when a junction places them elsewhere."""
    layout = package_resolution(project)
    return {
        project.resolve(), toolchain.resolve().parent, *package_roots(project),
        *(Path(library[key]).resolve() for library in libraries for key in ('source_root', 'artifact_root')),
        *(Path(item['resolved']) for item in layout['paths'] if item['kind'] == 'directory'),
    }


def paper_receipt_directories(project, libraries, toolchain, receipt):
    protected = paper_input_directories(project, libraries, toolchain)
    output_dirs = (receipt.parent, (receipt.parent / 'sources').resolve())
    if any(output.is_relative_to(root) for output in output_dirs for root in protected):
        raise ValueError('Paper receipt and source snapshots must be outside shared Lean input directories')
    return protected


def paper_runtime(runtime_root, *, source, protected):
    """Return a writable scratch parent outside all real Lean inputs."""
    directory = (Path(runtime_root).expanduser() / 'lean-checks'
                 if runtime_root is not None else Path(tempfile.gettempdir()) / 'pharos-lean-checks').resolve()
    if any(directory.is_relative_to(root) for root in (*protected, source.parent)):
        raise ValueError('Lean paper check runtime must be outside the shared Lean input directories')
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def toolchain_matches(project: Path, bin_dir: Path, version: str) -> tuple[bool, str | None]:
    toolchain_file = project / "lean-toolchain"
    if not toolchain_file.is_file():
        return True, None
    try:
        requested = toolchain_file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        return False, f"Cannot read project lean-toolchain: {exc}"
    # Lean toolchain names encode '/' as '--' and ':' as '---' in elan dirs.
    encoded = requested.replace("/", "--").replace(":", "---")
    directory_match = bin_dir.parent.name.casefold() == encoded.casefold()
    requested_version = requested.rsplit(":", 1)[-1].lstrip("v")
    version_match = bool(requested_version and re.search(
        rf"\bversion\s+v?{re.escape(requested_version)}(?:[,\s])", version, re.IGNORECASE
    ))
    if directory_match or version_match:
        return True, None
    return False, f"Selected Lean toolchain does not match project pin {requested!r}: {version}"


def project_build_metadata(project: Path, *, remaining=None, diagnostics=None, read_only=False) -> dict[str, Any]:
    """Record the exact local Lake/Mathlib inputs used for reproducibility."""
    metadata: dict[str, Any] = {"lean_toolchain": None, "lake_manifest_sha256": None,
                                "mathlib": None}
    query_failures=[]
    toolchain_file = project / "lean-toolchain"
    try:
        if toolchain_file.is_file():
            metadata["lean_toolchain"] = toolchain_file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        pass
    manifest = project / "lake-manifest.json"
    try:
        if manifest.is_file():
            manifest_bytes = manifest.read_bytes()
            metadata["lake_manifest_sha256"] = hashlib.sha256(manifest_bytes).hexdigest()
            manifest_data = json.loads(manifest_bytes.decode("utf-8"))
            for package in manifest_data.get("packages", []):
                if package.get("name", "").casefold() != "mathlib":
                    continue
                mathlib_path = (project / package.get("dir", ".")).resolve()
                mathlib: dict[str, Any] = {"manifest_type": package.get("type"),
                                           "path": str(mathlib_path),
                                           "revision": package.get("rev")}
                mathlib_manifest = mathlib_path / "lake-manifest.json"
                if mathlib_manifest.is_file():
                    mathlib["lake_manifest_sha256"] = hashlib.sha256(
                        mathlib_manifest.read_bytes()).hexdigest()
                if package.get("type") == "path" and (mathlib_path / ".git").exists():
                    query = 'revision'
                    try:
                        revision = subprocess.run(
                            ["git", "--no-optional-locks", "-c", f"safe.directory={mathlib_path.as_posix()}", "-C", str(mathlib_path),
                             "rev-parse", "HEAD"], check=True, capture_output=True,
                            text=True, encoding="utf-8", errors="replace",
                            timeout=min(30, remaining()) if remaining else 3)
                        mathlib["revision"] = revision.stdout.strip()
                        query = 'worktree_diff'
                        diff_options = ['--no-ext-diff', '--binary']
                        if read_only:
                            # A configured text converter may write conversion
                            # notes to the shared Git object store.
                            diff_options.append('--no-textconv')
                        diff = subprocess.run(
                            ["git", "--no-optional-locks", "-c", f"safe.directory={mathlib_path.as_posix()}", "-C", str(mathlib_path),
                             "diff", *diff_options, "HEAD", "--"], check=True,
                            capture_output=True, timeout=min(30, remaining()) if remaining else 3)
                        mathlib["worktree_diff_sha256"] = hashlib.sha256(diff.stdout).hexdigest()
                    except (OSError, subprocess.SubprocessError) as exc:
                        failure={'query':query, 'path':str(mathlib_path),
                                'failure':type(exc).__name__,
                                'timeout':getattr(exc,'timeout',None),
                                'returncode':getattr(exc,'returncode',None)}
                        query_failures.append(failure)
                        if diagnostics is not None:
                            diagnostics.append(failure)
                metadata["mathlib"] = mathlib
                break
    except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError):
        pass
    if query_failures and diagnostics is None:
        raise ValueError('Lean package metadata query unavailable: ' +
                         ', '.join(item['query']+' ('+item['failure']+')' for item in query_failures))
    return metadata


def toolchain_bin(project: Path, *, resolve=True) -> Path:
    """Resolve the project-pinned elan toolchain without a user-specific path."""
    configured = os.environ.get("PHAROS_LEAN_TOOLCHAIN_BIN")
    if configured:
        path = Path(configured).expanduser()
        return path.resolve() if resolve else path.absolute()
    elan_home = Path(os.environ.get("ELAN_HOME", str(Path.home() / ".elan"))).expanduser()
    try:
        requested = (project / "lean-toolchain").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        requested = "leanprover/lean4:v4.31.0-rc2"
    encoded = requested.replace("/", "--").replace(":", "---")
    path = elan_home / "toolchains" / encoded / "bin"
    return path.resolve() if resolve else path.absolute()


def library_specs(project: Path) -> list[dict[str, Any]]:
    """Read the existing Lake TOML libraries, not a second library registry."""
    config = project / 'lakefile.toml'
    if not config.is_file():
        return []
    try:
        import tomllib
    except ImportError:
        raise ValueError('Shared Lean source builds require Python 3.11 or later') from None
    data = tomllib.loads(config.read_text(encoding='utf-8-sig'))
    package_source = project / data.get('srcDir', '.')
    result = []
    for library in data.get('lean_lib', []):
        name = library['name']
        args = []
        for options in (data, library):
            if any(options.get(k) for k in ('precompileModules', 'precompileImports',
                                            'precompileLibrary', 'dynlibs', 'plugins', 'needs', 'extraDepTargets')):
                raise ValueError('Cached owned builds do not construct native plugins or extra Lake targets')
            args.extend(options.get('moreLeanArgs', []))
            args.extend(options.get('weakLeanArgs', []))
            for key, value in options.get('leanOptions', {}).items():
                if not isinstance(value, (str, int, bool)):
                    raise ValueError(f'Unsupported Lean option value: {key}')
                args.append('-D' + key + '=' + (str(value).lower() if isinstance(value, bool) else str(value)))
        result.append({'name': name, 'module_roots': library.get('roots', [name]),
                       'source_root': str((package_source / library.get('srcDir', '.')).resolve()),
                       'artifact_root': str((project / '.lake/build/lib/lean').resolve()),
                       'lean_args': args})
    return result


def build_configuration(project: Path) -> str:
    values = {}
    for name in ('lakefile.toml', 'lakefile.lean', 'lake-manifest.json', 'lean-toolchain',
                 '.lake/package-overrides.json'):
        path = project / name
        if path.is_file():
            values[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    values['source_roots'] = library_specs(project)
    return fingerprint(values)


class InitializationPathRequired(ValueError):
    """Preparation would need a new output location outside this project."""
    def __init__(self, paths):
        self.required_paths = [str(path) for path in paths]
        super().__init__('Project initialization needs separately authorized output paths: ' + ', '.join(self.required_paths))


def initialize_owned_outputs(project: Path, libraries: list[dict]) -> dict[str, Any]:
    """Create only missing, already planned project-owned directories.

    Existing configured outputs are left alone, including existing custom
    paths. New directories must resolve inside the selected project; an
    intermediate junction must not turn mkdir into an external write.
    This is engineering preparation, before any proof-input decision.
    """
    project = project.resolve(strict=True)
    config = project / '.lake/config'
    targets = list(dict.fromkeys([config, *(Path(lib['artifact_root']) for lib in libraries)]))
    needed = [path for path in targets if not path.is_dir()]
    outside = [path for path in needed if not path.resolve().is_relative_to(project)]
    if outside:
        raise InitializationPathRequired(outside)
    for path in needed:
        path.mkdir(parents=True, exist_ok=True)
    return {'created_directories':[str(path) for path in needed],
            'configuration_directory':str(config),
            # Do not newly write through an existing external config junction.
            # Such a warm/custom project keeps its original guarded behavior.
            'load_configuration':config.resolve().is_relative_to(project)}


def _package_layout(project):
    layout = [(project, ())]
    manifest = project / 'lake-manifest.json'
    if manifest.is_file():
        data = json.loads(manifest.read_bytes())
        packages = project / data.get('packagesDir','.lake/packages')
        for entry in data.get('packages',[]):
            path = project / entry['dir'] if entry.get('type') == 'path' else packages / entry['name']
            if entry.get('type') == 'git' and entry.get('subDir'):
                path = path / entry['subDir']
            declared = tuple(entry[key] for key in ('configFile','manifestFile') if entry.get(key))
            layout.append((Path(os.path.abspath(path)), declared))
    return layout


def package_roots(project):
    # Track the nearest existing directory even when a declared nested manifest
    # does not exist yet. This also covers a config resolved through a junction.
    roots = []
    for root,declared in _package_layout(project):
        for candidate in [root, *((root/name).parent for name in declared)]:
            path = candidate.resolve()
            while not path.is_dir() and path.parent != path:
                path = path.parent
            roots.append(path)
    return list(dict.fromkeys(roots))


def configuration_files(project):
    standard = ('lakefile.toml','lakefile.lean','lake-manifest.json','lean-toolchain','.lake/package-overrides.json')
    return list(dict.fromkeys(root/name for root,declared in _package_layout(project)
                for name in (*standard,*declared) if (root/name).is_file()))


def package_resolution(project):
    """Keep the lexical Lake names, each reparse hop and the effective targets."""
    roots = _package_layout(project)
    names = []
    for root,declared in roots:
        names.extend([root,root/'.lake/build/lib/lean',root/'.lake/packages',
                      *(root/name for name in (*declared,'lakefile.toml','lakefile.lean','lake-manifest.json',
                                               'lean-toolchain','.lake/package-overrides.json'))])
    packages = project/'.lake/packages'
    if packages.is_dir():
        names.extend(p/'.lake/build/lib/lean' for p in sorted(packages.iterdir()) if p.is_dir())
    return path_resolution(names)


def path_resolution(names):
    names = list(dict.fromkeys(Path(os.path.abspath(p)) for p in names))
    links = {}
    inspected = set()

    def trace(path):
        for p in [*reversed(path.parents),path]:
            if p in inspected:
                continue
            inspected.add(p)
            try:
                info = p.lstat()
            except (FileNotFoundError,NotADirectoryError):
                continue
            tag = getattr(info,'st_reparse_tag',0)
            if not tag:
                continue
            target = os.readlink(p)
            # Normalize Windows NT namespace prefixes for tracing further reparse hops.
            display = target
            if target.startswith('\\\\?\\UNC\\'):
                display = '\\\\' + target[8:]
            elif target.startswith('\\\\?\\'):
                display = target[4:]
            dest = Path(display)
            if not dest.is_absolute():
                dest = p.parent/dest
            links[str(p)] = {'path':str(p),'target':target,'parent':str(p.parent.resolve()),
                             'tag':tag,'device':info.st_dev,'file_id':info.st_ino}
            trace(Path(os.path.abspath(dest)))

    for p in names:
        trace(p)
    return {'paths':[{'logical':str(p),'resolved':str(p.resolve()),
                      'kind':'directory' if p.is_dir() else 'file' if p.is_file() else 'missing'} for p in names],
            'links':[links[name] for name in sorted(links)]}


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def group_identity(request_key, inventory_id, owned_loaded):
    return fingerprint({'request_key':request_key,'inventory':inventory_id,'owned_loaded':owned_loaded})


def module_binding(source,group,owned,context,options,*,version=5,literal_includes=None):
    inputs = {'version':version,'source':source,'group':group,'owned':owned,
              'context':context,'options':options}
    if literal_includes:
        inputs['literal_includes'] = literal_includes
    return fingerprint(inputs)


_SOURCE_TOKEN = re.compile(
    r'(?P<space>\s+|--[^\n]*)|(?P<comment>/-)|(?P<interpolated>[sfm]![ \t]*")'
    r'|(?P<syntax_quote>`+\()'
    r'|(?P<raw>r(?P<hashes>#*)")|(?P<string>"(?:\\[\s\S]|[^"\\])*")'
    r"|(?P<quoted>«[^»]*»|'(?:\\(?:x..|u....|.)|[^'\\\n])')"
    r"|(?P<word>\w[\w'!?]*(?:\.\w[\w'!?]*)*)|(?P<symbol>.)", re.DOTALL)
_BLOCK_TOKEN = re.compile(r'/-|-/')
_STRING_ESCAPE = re.compile(r'''\\(?:[\\'"rnt]|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|\r?\n\s*)''')


def _string_value(text):
    escapes = {'r': '\r', 'n': '\n', 't': '\t', '\\': '\\', "'": "'", '"': '"'}

    def decode(match):
        chars = match[0][1:]
        if chars[0] in 'xu':
            return chr(int(chars[1:], 16))
        return escapes.get(chars, '')

    return _STRING_ESCAPE.sub(decode, text[1:-1])


def _source_tokens(code):
    position = 0

    def scan(terminator=None):
        nonlocal position
        depth = 0
        while position < len(code):
            match = _SOURCE_TOKEN.match(code, position)
            start, position = match.span()
            kind, value = match.lastgroup, match[0]
            if kind == 'space':
                continue
            if kind == 'comment':
                level = 1
                for marker in _BLOCK_TOKEN.finditer(code, position):
                    level += 1 if marker[0] == '/-' else -1
                    if not level:
                        position = marker.end()
                        break
                if level:
                    return
                continue
            if kind == 'raw':
                delimiter = '"' + match['hashes']
                end = code.find(delimiter, position)
                if end < 0:
                    return
                value, position = code[position:end], end + len(delimiter)
                kind = 'literal'
            if kind == 'string':
                value, kind = _string_value(value), 'literal'
            if kind == 'syntax_quote':
                # Quoted syntax can elaborate later from a different source.
                for _ in scan(')'):
                    pass
                yield 'quoted', '<syntax quote>', start, position
                continue
            if kind == 'interpolated':
                yield 'symbol', '<interpolated>', start, position
                while position < len(code):
                    char = code[position]
                    position += 1
                    if char == '\\':
                        position += 1
                    elif char == '{':
                        yield from scan('}')
                    elif char == '"':
                        break
                continue
            yield kind, value, start, position
            if terminator is not None and kind == 'symbol':
                if value == terminator and depth == 0:
                    return
                opening = '{' if terminator == '}' else '('
                depth += (value == opening) - (value == terminator)

    return scan()


def literal_include_paths(source: Path, code: str) -> list[Path]:
    """Recognize direct Lean include_str literals and literal FilePath joins."""
    if 'include_str' not in code:
        return []
    tokens = [*_source_tokens(code), ('eof', '', len(code), len(code))]

    def term(index, depth=0):
        parts = []
        while index < len(tokens):
            kind, value, _, _ = tokens[index]
            if kind == 'literal':
                parts.append(value)
                index += 1
            elif value == '(' and kind == 'symbol' and depth < 32:
                nested, index = term(index + 1, depth + 1)
                if not nested or tokens[index][:2] != ('symbol', ')'):
                    return [], index
                parts.extend(nested)
                index += 1
            else:
                return [], index
            if tokens[index][:2] != ('symbol', '/'):
                break
            index += 1
        return parts, index

    selected = {}
    for index, (kind, value, start, _) in enumerate(tokens):
        if (kind, value) != ('word', 'include_str'):
            continue
        parts, end = term(index + 1)
        if not parts:
            continue
        next_kind, next_value, next_start, _ = tokens[end]
        follows = code[tokens[end - 1][3]:next_start]
        next_column = next_start - code.rfind('\n', 0, next_start)
        include_column = start - code.rfind('\n', 0, start)
        ends_here = (next_kind == 'eof' or
                     (next_kind == 'symbol' and next_value in ')]},;|') or
                     (next_kind == 'word' and next_value in {'in', 'then', 'else', 'where', 'with'}) or
                     ('\n' in follows and next_column <= include_column and
                      (next_kind == 'word' or next_value in {'#', '@'})))
        if not ends_here or any(not part or '\x00' in part for part in parts):
            continue
        paths = [Path(part) for part in parts]
        # A Windows drive-relative or drive-less rooted path depends on the
        # process drive and is outside direct source-relative path tracking.
        if os.name == 'nt' and any(bool(item.drive) != bool(item.root) for item in paths):
            continue
        candidate = source.parent.joinpath(*paths)
        is_reserved = getattr(os.path, 'isreserved', lambda path: path.is_reserved())
        if os.name != 'nt' or not is_reserved(candidate):
            selected[candidate] = None
    return list(selected)


def owner(module: str, libraries: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((lib for lib in libraries if any(module == n or module.startswith(n + '.')
                 for n in lib['module_roots'])), None)


def cached_import_paths(project: Path, metadata: dict[str, Any]) -> list[str]:
    """Use existing compiled imports only; this runner never asks Lake to fetch/build."""
    roots = [project]
    mathlib = metadata.get("mathlib")
    if isinstance(mathlib, dict) and mathlib.get("path"):
        roots.append(Path(mathlib["path"]))
    manifest = project / 'lake-manifest.json'
    if manifest.is_file():
        for package in json.loads(manifest.read_text(encoding='utf-8')).get('packages', []):
            if package.get('type') == 'path' and package.get('dir'):
                root = (project / package['dir']).resolve()
                if root not in roots:
                    roots.append(root)
    packages = project / ".lake" / "packages"
    if packages.is_dir():
        roots.extend(sorted((p for p in packages.iterdir() if p.is_dir()), key=str))
    paths = []
    for root in roots:
        compiled = (root / ".lake" / "build" / "lib" / "lean").resolve()
        if compiled.is_dir() and str(compiled) not in paths:
            paths.append(str(compiled))
    if not paths:
        raise ValueError("No existing compiled import directories; cached runner will not download/build them")
    return paths

"""Content and attachment inventory shared by the converter and publisher."""
import hashlib
import json
import os
from pathlib import Path
import re


def _is_link(path):
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def _link_record(root, path):
    target = path.resolve()
    kind = 'symlink' if path.is_symlink() else 'junction'
    if target.is_relative_to(root):
        return {'type':'internal_link', 'link_kind':kind, 'target_relative':target.relative_to(root).as_posix()}
    return {'type':'external_link', 'link_kind':kind, 'target':os.path.normcase(str(target))}


# A migration with external attachments requires a site-selected dependency root.
_DEPENDENCY_ROOT = os.environ.get('PHAROS_LEAN_DEPENDENCIES')
LEAN_DEPENDENCIES = Path(_DEPENDENCY_ROOT) if _DEPENDENCY_ROOT else None


def _check_link_location(relative, entry):
    # Other external attachments may contain project-owned mathematics. Never
    # silently classify those as disposable third-party dependency contents.
    if entry['type'] != 'external_link':
        return
    outputs = {'lean/mathlib4': 'mathlib4', 'lean/.lake/packages': '.lake/packages'}
    key = outputs.get(relative)
    if (key is None or LEAN_DEPENDENCIES is None or not LEAN_DEPENDENCIES.is_absolute()
            or Path(entry['target']) != (LEAN_DEPENDENCIES / key).resolve(strict=True)):
        raise ValueError('Unexpected external dependency link location or target: ' + relative)


def install_planned_link(*, staging, relative_path, entry):
    """Recreate exactly the approved no-copy attachment or an internal link."""
    root = Path(staging).resolve(strict=True)
    destination = root / relative_path
    if destination.parent.resolve() != destination.parent or not destination.is_relative_to(root) or '..' in destination.parts:
        raise ValueError('Invalid link destination')
    _check_link_location(relative_path, entry)
    if entry['type'] == 'external_link':
        target = Path(entry['target']).resolve(strict=True)
    else:
        target = (root / entry['target_relative']).resolve()
        if not target.is_relative_to(root):
            raise ValueError('Internal dependency target leaves its generation')
    destination.parent.mkdir(parents=True, exist_ok=True)
    if entry['link_kind'] == 'junction':
        if entry['type'] == 'internal_link':
            # An absolute junction to a disposable staging name breaks on rename.
            raise ValueError('Internal absolute junction needs explicit relocation before conversion')
        import _winapi
        _winapi.CreateJunction(str(target), str(destination))
    elif entry['link_kind'] == 'symlink':
        value = os.path.relpath(target, destination.parent) if entry['type'] == 'internal_link' else target
        destination.symlink_to(value, target_is_directory=target.is_dir())
    else:
        raise ValueError('Unknown dependency link kind')


def validate_lean_attachments(root):
    """Validate package paths including Lake git subDir at the final project."""
    import tomllib
    project = Path(root) / 'lean'
    for relative in ('lean/mathlib4', 'lean/.lake/packages'):
        path = Path(root) / relative
        if not _is_link(path) or not path.is_dir():
            raise ValueError('Expected a directory dependency attachment: ' + relative)
        entry = _link_record(Path(root), path)
        if entry['type'] != 'external_link':
            raise ValueError('Expected external Lean dependency: ' + relative)
        _check_link_location(relative, entry)
    lake = tomllib.loads((project / 'lakefile.toml').read_text(encoding='utf-8-sig'))
    if (project / 'lean-toolchain').read_text(encoding='utf-8-sig').strip() != 'leanprover/lean4:v4.35.0':
        raise ValueError('The published project must keep the approved Lean 4.35.0 toolchain')
    libs = [lib for lib in lake.get('lean_lib', []) if lib.get('name') == 'MyMathProject']
    if len(libs) != 1 or (project / lake.get('srcDir', '.') / libs[0].get('srcDir', '.')).resolve() != project:
        raise ValueError('MyMathProject must use this project as its source directory')
    build = (project / lake.get('buildDir', '.lake/build')).resolve()
    if build != project / '.lake/build' or (build / lake.get('leanLibDir', 'lib/lean')).resolve() != build / 'lib/lean':
        raise ValueError('Owned build outputs must remain under the approved project')
    manifest = json.loads((project / 'lake-manifest.json').read_text(encoding='utf-8-sig'))
    packages = (project / '.lake/packages').resolve(strict=True)
    if manifest.get('packagesDir') != '.lake/packages':
        raise ValueError('Unexpected Lake packagesDir')
    mathlib = [p for p in manifest['packages'] if p.get('name') == 'mathlib']
    if len(mathlib) != 1 or mathlib[0].get('type') != 'path' or mathlib[0].get('dir') != 'mathlib4':
        raise ValueError('Lake must bind mathlib to the approved mathlib4 attachment')
    for package in manifest['packages']:
        if package == mathlib[0]:
            base = (project / 'mathlib4').resolve(strict=True)
        else:
            name = package['name']
            if package.get('type') != 'git' or not re.fullmatch(r'[A-Za-z0-9_.-]+', name) or name in ('.','..'):
                raise ValueError('Unexpected Lake dependency name or type')
            base = (packages / name).resolve(strict=True)
            if not base.is_relative_to(packages):
                raise ValueError('Package resolves outside the approved dependencies')
        relative = Path(package.get('subDir') or '.')
        if relative.anchor or '..' in relative.parts:
            raise ValueError('Invalid Lake package subDir')
        actual = (base / relative).resolve(strict=True)
        declared = [package.get('configFile', 'lakefile.lean')]
        if package.get('manifestFile'):
            declared.append(package['manifestFile'])
        for filename in declared:
            name = Path(filename)
            if name.anchor or '..' in name.parts:
                raise ValueError('Lake package configuration escapes the declared subDir')
            file = (actual / name).resolve(strict=True)
            if not actual.is_relative_to(base) or not file.is_relative_to(actual) or not file.is_file():
                raise ValueError('Lake package configuration escapes the declared subDir')


def scan_tree(root, *, directory_entries=None):
    """Never descend through Windows junctions, symlinks or unknown reparse points."""
    root = Path(root).resolve()
    regular, links, pending = [], {}, [root]
    while pending:
        directory = pending.pop()
        if directory != root and _is_link(directory):
            relative = directory.relative_to(root).as_posix()
            record = _link_record(root, directory)
            _check_link_location(relative, record)
            links[relative] = record
            continue
        with os.scandir(directory) as entries:
            if directory_entries is not None and directory != root:
                directory_entries[directory.relative_to(root).as_posix()] = {'type':'directory'}
            for entry in entries:
                if directory_entries is None and entry.name.lower() == '.git':
                    continue
                path = Path(entry.path)
                if _is_link(path):
                    relative = path.relative_to(root).as_posix()
                    record = _link_record(root, path)
                    _check_link_location(relative, record)
                    links[relative] = record
                    continue
                attributes = getattr(entry.stat(follow_symlinks=False), 'st_file_attributes', 0)
                if attributes & 0x400:
                    raise ValueError('Unsupported reparse point; classify it before migration: ' + str(path))
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                elif entry.is_file(follow_symlinks=False):
                    regular.append(path)
    return sorted(regular), links


def files(root):
    return scan_tree(root)[0]


def generation(root, *, complete=False):
    root = Path(root).resolve()
    directories = {} if complete else None
    regular, links = scan_tree(root, directory_entries=directories)
    result = {**(directories or {}), **links}
    for path in regular:
        h = hashlib.sha256()
        with path.open('rb') as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b''):
                h.update(chunk)
        result[path.relative_to(root).as_posix()] = {'sha256': h.hexdigest(), 'size': path.stat().st_size}
    serialized = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return result, hashlib.sha256(serialized).hexdigest()

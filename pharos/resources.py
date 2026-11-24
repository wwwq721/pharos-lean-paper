"""Read only the public instructions and assets declared by the loaded release."""
from __future__ import annotations

import hashlib
from pathlib import Path

from pharos.release_runtime import GUIDES, module_specs


PROGRAM = Path(__file__).resolve().parent.parent


def _inside(root, name):
    path = root / name
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError('Program resource is outside its registered location: ' + name)
    return path


def _public(name, *, shared=False):
    return (name.startswith('agents/') or name in GUIDES.values()
            or shared and Path(name).parent.as_posix() == 'docs' and name.endswith('.md')
            or name in {'pharos/orchestration/paper.css', 'pharos/orchestration/book-reference.css'})


def route_files(module, route, *, root=None, specs=None, required_resource=None):
    """Resolve registered text redirects on Windows and matching directory links on Unix."""
    root = (root or PROGRAM).resolve()
    specs = module_specs() if specs is None else specs
    spec = specs.get(module, {})
    names = spec.get('routes', {}).get(route)
    if not isinstance(names, list) or not names:
        raise ValueError(f'Unknown or empty program guidance route: {module}/{route}')
    owners = {name: owner for owner, item in specs.items() for name in item['files']}
    rows = []
    for name in names:
        resource = None
        if isinstance(name, str) and name.startswith('@'):
            resource = name[1:]
            name = spec.get('shared_resources', {}).get(resource)
            if not resource or not isinstance(name, str) or owners.get(name) != module:
                raise ValueError(f'Unknown or unowned shared resource: {module}/{resource}')
        if not isinstance(name, str) or not _public(name, shared=resource is not None):
            raise ValueError(f'Unregistered public program resource: {name}')
        owner = owners.get(name)
        if owner is None or owner != module and owner not in spec['requires']:
            raise ValueError('Unregistered public program resource: ' + name)
        target = specs[owner].get('redirects', {}).get(name, name)
        if not _public(target, shared=resource is not None) or target not in specs[owner]['files']:
            raise ValueError('Unregistered guidance destination: ' + target)
        actual = _inside(root, target)
        if target != name:
            alias = root / name
            if alias.is_symlink():
                destination = alias.resolve() / 'SKILL.md'
            else:
                relative = _inside(root, name).read_text(encoding='utf-8').strip()
                destination = (alias.parent / relative / 'SKILL.md').resolve()
            if destination != actual:
                raise ValueError(f'Guidance redirect {name} does not match {target}')
        if not actual.is_file():
            raise ValueError('Required program resource is missing: ' + target)
        row = {'path': name, 'source': target}
        if resource is not None:
            row['resource'] = resource
        rows.append(row)
    if required_resource is not None and not any(row.get('resource') == required_resource for row in rows):
        raise ValueError(f'{module}/{route} requires shared resource: {required_resource}')
    return rows


def _page(root, name, offset, limit, expected_sha256):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 20000:
        raise ValueError('Use a nonnegative character offset and a limit between 1 and 20000')
    data = _inside(root, name).read_bytes()
    fingerprint = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None and expected_sha256 != fingerprint:
        raise ValueError('The program resource changed; reread it from the first page')
    original = data.decode('utf-8-sig')
    end = min(offset + limit, len(original))
    return {'path': name, 'sha256': fingerprint, 'text': original[offset:end],
            'offset': offset, 'total': len(original), 'next_offset': end if end < len(original) else None}


def guidance(*, entry=None, module=None, route=None, path=None, offset=0, limit=4000,
             expected_sha256=None, root=None, specs=None):
    root = (root or PROGRAM).resolve()
    specs = module_specs() if specs is None else specs
    if entry is not None:
        if entry not in GUIDES or any(value is not None for value in (module, route, path)):
            raise ValueError('Select one of the use or modify guides')
        name = GUIDES[entry]
        if name not in specs.get('guides', {}).get('files', ()):
            raise ValueError('Guide is unavailable in this program release: ' + name)
        return {'entry': entry, **_page(root, name, offset, limit, expected_sha256)}
    if path is not None and route is None or route is not None and module is None:
        raise ValueError('Select the module and route before reading a program resource')
    if module is None:
        return {'entries': [{'entry': entry, 'path': name} for entry, name in GUIDES.items()]}
    spec = specs.get(module, {})
    if not spec.get('routes'):
        raise ValueError('No public guidance routes for module: ' + module)
    if route is None:
        return {'module': module, 'routes': list(spec['routes'])}
    rows = route_files(module, route, root=root, specs=specs)
    if path is None:
        return {'module': module, 'route': route, 'files': rows}
    row = next((item for item in rows if path in (item['path'], item['source'], item.get('resource'))), None)
    if row is None:
        raise ValueError('Choose a file from the selected public guidance route')
    return {'module': module, 'route': route, 'requested_path': path,
            **_page(root, row['source'], offset, limit, expected_sha256)}


def validate_release(root, specs):
    """Exercise program interfaces without starting a tool, model, compiler, or research store."""
    import importlib
    import inspect
    import json
    import re

    root = Path(root).resolve()
    result = {'routes': 0, 'redirects': 0, 'call_shapes': 0, 'tex_inputs': 0, 'knowledge_versions': []}
    for consumer, spec in specs.items():
        for route in spec.get('routes', {}):
            rows = route_files(consumer, route, root=root, specs=specs)
            for row in rows:
                if not _inside(root, row['source']).read_text(encoding='utf-8-sig').strip():
                    raise ValueError('Empty program guidance: ' + row['source'])
            result['routes'] += 1
        result['redirects'] += len(spec.get('redirects', {}))
        for source, inputs in spec.get('tex_inputs', {}).items():
            source_path = _inside(root, source)
            if source not in spec['files']:
                raise ValueError('Unregistered TeX template: ' + source)
            text = re.sub(r'(?<!\\)%[^\n]*', '', source_path.read_text(encoding='utf-8'))
            for target in inputs:
                target_path = _inside(root, target)
                if target not in spec['files'] or not target_path.is_file():
                    raise ValueError('Missing registered TeX input: ' + target)
                relative = target_path.relative_to(source_path.parent).as_posix()
                if not re.search(r'\\input\s*\{\s*' + re.escape(relative) + r'\s*\}', text):
                    raise ValueError(f'{source} does not include its required {relative}')
                result['tex_inputs'] += 1
        for call in spec.get('calls', []):
            provider = call['provider']
            optional = spec.get('optional_requires', {})
            if provider in optional and provider not in specs:
                continue
            if provider not in specs or provider not in spec['requires'] and provider not in optional:
                raise ValueError(f'{consumer}: undeclared interface dependency on {provider}')
            mod_name, qualified = call['target'].split(':')
            module = importlib.import_module(mod_name)
            origin = Path(module.__file__).resolve()
            if not origin.is_relative_to(root) or origin.relative_to(root).as_posix() not in specs[provider]['files']:
                raise ValueError(f"{consumer}: {call['target']} loaded outside registered {provider}")
            function = module
            try:
                for name in qualified.split('.'):
                    function = getattr(function, name)
                inspect.signature(function).bind(*[None] * call['positional'],
                                                 **dict.fromkeys(call['keywords']))
            except (AttributeError, TypeError, ValueError) as exc:
                raise ValueError(f"{consumer} cannot call {call['target']}: {exc}") from exc
            result['call_shapes'] += 1
    if 'guides' in specs:
        for name in GUIDES.values():
            if name not in specs['guides']['files'] or not _inside(root, name).read_text(encoding='utf-8').strip():
                raise ValueError('Missing public guide: ' + name)
    if 'knowledge_rules' in specs:
        from pharos.knowledge.catalog import _load_release
        directory = root / 'pharos/knowledge/definitions'
        index = json.loads((directory / 'versions.json').read_text(encoding='utf-8'))
        expected = {'pharos/knowledge/definitions/' + v + '.json' for v in index['releases']}
        expected.add('pharos/knowledge/definitions/versions.json')
        if expected != set(specs['knowledge_rules']['files']) or index['current'] not in index['releases']:
            raise ValueError('The registered knowledge files and published version index differ')
        for version in index['releases']:
            _load_release(directory, index, version, check_readers=version == index['current'])
            result['knowledge_versions'].append(version)
    return result

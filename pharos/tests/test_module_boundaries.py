"""Public release contracts. All samples live in temporary program/data roots."""
import ast
import asyncio
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from pharos.client import Client, PharosHTTPError
from pharos.core import FactGraph
from pharos.orchestration import paper_delivery
from pharos.resources import PROGRAM, guidance, module_specs, route_files, validate_release
from pharos.service import ResearchService
from pharos.tests.test_mcp_bridge import serving, tool_data
from pharos.tests.test_paper_acceptance import built, reviewer, accept


def test_real_release_resolves_interfaces_assets_and_historical_definitions():
    specs = module_specs()
    report = validate_release(PROGRAM, specs)
    assert report['call_shapes'] == sum(len(spec.get('calls', [])) for spec in specs.values())
    assert report['redirects'] == sum(len(v.get('redirects', {})) for v in specs.values())
    assert report['tex_inputs'] and report['knowledge_versions']
    assert set(specs['knowledge_rules']['files']) == {
        p.relative_to(PROGRAM).as_posix() for p in (PROGRAM / 'pharos/knowledge/definitions').glob('*.json')}
    for spec in specs.values():
        assert all((PROGRAM / p).is_file() for p in spec['checks'])


def test_python_import_edges_have_declared_provider_modules():
    specs = module_specs()
    owners = {}
    for owner, spec in specs.items():
        for file in spec['files']:
            if file.endswith('.py'):
                name = file[:-3].replace('/', '.').removesuffix('.__init__')
                owners[name] = owner
    for module, owner in owners.items():
        path = PROGRAM.joinpath(*module.split('.'))
        is_package = path.is_dir()
        source = path / '__init__.py' if is_package else path.with_suffix('.py')
        package = module if is_package else module.rpartition('.')[0]
        allowed = {owner} | set(specs[owner]['requires']) | set(specs[owner].get('optional_requires', {}))
        for node in ast.walk(ast.parse(source.read_text(encoding='utf-8-sig'))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = importlib.util.resolve_name('.' * node.level + (node.module or ''), package)
                names = [base + '.' + a.name if base + '.' + a.name in owners else base for a in node.names]
            else:
                continue
            for name in names:
                if name in owners:
                    assert owners[name] in allowed, (module, name, owner, owners[name])


def test_importable_api_with_missing_consumer_keyword_is_incompatible(monkeypatch):
    from pharos.core.fact_files import FactFiles
    def obsolete(self, fact_id, version=None):
        pass
    monkeypatch.setattr(FactFiles, 'resolve_fact', obsolete)
    with pytest.raises(ValueError, match='task_materials.*resolve_fact.*path'):
        validate_release(PROGRAM, module_specs())


def guidance_copy(tmp_path):
    specs = module_specs()
    for module in ('paper_writing', 'paper_style', 'guides'):
        for relative in specs[module]['files']:
            destination = tmp_path / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(PROGRAM / relative, destination)
    return specs


def test_registered_redirect_must_reach_its_declared_skill(tmp_path):
    specs = guidance_copy(tmp_path)
    alias = 'agents/skills/section/statement-writing'
    target = specs['paper_writing']['redirects'][alias]
    result = guidance(module='paper_writing', route='section_writer', path=alias, root=tmp_path, specs=specs)
    assert result['path'] == target
    assert result['sha256'] == hashlib.sha256((tmp_path / target).read_bytes()).hexdigest()
    (tmp_path / alias).write_text('../main/paper/paper-style', encoding='utf-8')
    with pytest.raises(ValueError, match='does not match'):
        route_files('paper_writing', 'section_writer', root=tmp_path, specs=specs)
    with pytest.raises(ValueError, match='does not match'):
        validate_release(tmp_path, {k: specs[k] for k in ('paper_style', 'paper_writing')})


def test_guidance_rejects_arbitrary_files_and_cross_version_pagination(tmp_path):
    specs = guidance_copy(tmp_path)
    for unregistered in ('../config/pharos.json', 'pharos/service.py', 'tasks/policies/example.json'):
        with pytest.raises(ValueError, match='selected public guidance'):
            guidance(module='paper_writing', route='section_writer', path=unregistered, root=tmp_path, specs=specs)
    first = guidance(entry='use', root=tmp_path, specs=specs, limit=8)
    (tmp_path / first['path']).write_bytes('变更后的安装指引'.encode())
    with pytest.raises(ValueError, match='changed'):
        guidance(entry='use', root=tmp_path, specs=specs, offset=first['next_offset'],
                 expected_sha256=first['sha256'])
    hostile = deepcopy(specs)
    hostile['paper_writing']['routes']['section_writer'] = ['pharos/service.py']
    with pytest.raises(ValueError, match='Unregistered public'):
        route_files('paper_writing', 'section_writer', root=tmp_path, specs=hostile)


def test_changed_paper_review_method_retains_history_but_cannot_approve_old_build(built, tmp_path, monkeypatch):
    service, _, _, record = built
    review_id = reviewer(built)
    history = (service.root / record['policy']).read_bytes()
    program = tmp_path / 'revised-program'
    guidance_copy(program)
    method = 'agents/skills/paper-verify/verify-sequential-statements/SKILL.md'
    assert method in json.loads(history)['rules']
    with (program / method).open('a', encoding='utf-8') as out:
        out.write('\nNew acceptance instruction for this software fixture.\n')
    monkeypatch.setattr(paper_delivery, 'ROOT', program)
    with pytest.raises(ValueError, match='Paper policy or PDF changed'):
        accept(built, review_id)
    assert (service.root / record['policy']).read_bytes() == history


def test_reader_gets_the_same_two_guides_and_digest_over_http_and_stdio(tmp_path, monkeypatch):
    monkeypatch.delenv('PHAROS_HTTP_TOKEN', raising=False)
    service, paths = ResearchService(tmp_path / 'unused-data'), []
    with serving(service, paths) as endpoint, (tmp_path / 'stdio.log').open('w+', encoding='utf-8') as stderr:
        client = Client(endpoint, role='reader')
        entries = client.call('agent_guidance', {})
        assert entries['entries'] == [{'entry': 'use', 'path': 'skill.md'},
                                      {'entry': 'modify', 'path': 'modify.md'}]
        args = {'module': 'paper_writing', 'route': 'section_writer',
                'path': 'agents/skills/section/statement-writing', 'limit': 93}
        role_page = client.call('agent_guidance', args)
        params = StdioServerParameters(command=sys.executable, args=['-m', 'pharos.gateway'], cwd=PROGRAM,
            env={'PYTHONPATH': str(PROGRAM), 'PYTHONUTF8': '1', 'PHAROS_API_URL': endpoint,
                 'PHAROS_ROLE': 'reader', 'PHAROS_HTTP_TOKEN': ''})

        async def exercise():
            async with stdio_client(params, errlog=stderr) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                    assert tools['agent_guidance'].annotations.read_only_hint
                    assert tool_data(await session.call_tool('agent_guidance', {})) == entries
                    assert tool_data(await session.call_tool('agent_guidance', args)) == role_page
                    for row in entries['entries']:
                        key = {'entry': row['entry'], 'limit': 31}
                        http = client.call('agent_guidance', key)
                        assert tool_data(await session.call_tool('agent_guidance', key)) == http
                        data = (PROGRAM / row['path']).read_bytes()
                        assert http['sha256'] == hashlib.sha256(data).hexdigest()
                        args2 = {**key, 'offset': http['next_offset'], 'expected_sha256': http['sha256']}
                        second = tool_data(await session.call_tool('agent_guidance', args2))
                        assert http['text'] + second['text'] == data.decode('utf-8-sig')[:62]
                        page = client.call('agent_guidance', {'entry': row['entry'], 'limit': 4096})
                        text = page['text']
                        while page['next_offset'] is not None:
                            page = client.call('agent_guidance', {'entry': row['entry'], 'limit': 4096,
                                'offset': page['next_offset'], 'expected_sha256': http['sha256']})
                            assert page['path'] == row['path'] and page['sha256'] == http['sha256']
                            text += page['text']
                        assert text == data.decode('utf-8-sig')
                        with pytest.raises(PharosHTTPError, match='changed'):
                            client.call('agent_guidance', {'entry': row['entry'], 'expected_sha256': '0' * 64})
        asyncio.run(asyncio.wait_for(exercise(), timeout=30))
    assert not (tmp_path / 'unused-data').exists()

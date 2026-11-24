"""Exercise optional component removal in fresh program processes."""
import asyncio
from contextlib import contextmanager
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import sysconfig
import time
from pathlib import Path

import pytest


@pytest.mark.parametrize(('blocked', 'unavailable', 'hidden'), [
    ('pharos.integrations.matlas', 'literature_search', 'search_arxiv_theorems'),
    ('pharos.core.global_memory', 'exploration_notes', 'gm_add,gm_search,gm_get'),
    ('pharos.executors.model_api', 'model_api', ''),
    ('pharos.orchestration.render', 'markdown_pdf', ''),
    ('pharos.orchestration.paper', 'tex_pdf', 'paper_build'),
    ('pharos.orchestration.render,pharos.orchestration.paper', 'markdown_pdf,tex_pdf', 'paper_build'),
    ('pharos.verify.prechecks', 'mathematical_review', 'fact_submit,lean_review,review_complete'),
    ('pharos.integrations.lean', 'lean_execution', 'lean_check,lean_statement'),
])
def test_removing_implementation_preserves_local_facts(tmp_path, blocked, unavailable, hidden):
    probe = r'''
import sys
from pathlib import Path
sys.modules.update(dict.fromkeys(sys.argv[2].split(',')))
from pharos.core import FactGraph
from pharos.service import ResearchService
from pharos.tasks import TaskStore
root = Path(sys.argv[1])
service = ResearchService(root)
graph = FactGraph(root)
fid = graph.add(author='fixture', statement='中文原命题', proof='测试原文')
assert service.call('fact_get', {'fact_id': fid, 'fields': ['statement']}) == {'statement': '中文原命题'}
caps = service.capabilities()
missing = sys.argv[3].split(',')
for name in missing:
    assert not caps['components'][name]['available'] and caps['components'][name]['reason']
hidden = set(filter(None, sys.argv[4].split(',')))
for role in ('reader', 'researcher', 'worker', 'verifier', 'all'):
    names = {row['name'] for row in service.describe_tools(role)}
    assert 'fact_get' in names
    if role in ('researcher', 'worker', 'all'):
        assert hidden <= names  # Authorization is independent of missing optional code.
if 'model_api' in missing:
    assert not caps['executors']['model_api']['available']
    selector = next(t for t in service.describe_tools() if t['name'] == 'task_create')
    assert selector['parameters']['properties']['executor']['enum'] == ['host_agent']
    try:
        service.call('task_create', {'goal': 'test', 'executor': 'model_api'})
    except ValueError as exc:
        assert 'unavailable' in str(exc)
    else:
        raise AssertionError('Missing executor created a task')
    assert not TaskStore(root).list()
for ext, name in [('.md', 'markdown_pdf'), ('.tex', 'tex_pdf')]:
    if name in missing:
        assert ext not in caps['paper_formats']
        task = service.call('task_create', {'kind': 'paper', 'goal': 'isolated fixture'})
        try:
            service.call('paper_build', {'task_id': task['task_id'], 'source': 'paper' + ext})
        except ImportError:
            pass  # Actual missing implementation; never a role denial or successful build.
        except ValueError as exc:
            if ext == '.md':
                assert 'Markdown is preview only' in str(exc)
            else:
                # No paper source was supplied: reaching real input validation
                # is correct, whereas a capability-based PermissionError is not.
                assert 'Blueprint source entry does not exist' in str(exc)
                assert not list(root.rglob('*.pdf'))
        else:
            raise AssertionError('Unavailable format executed successfully')
if 'exploration_notes' in missing or 'literature_search' in missing:
    result = service.call('fact_submit', {'statement': 'Submission to the local reviewer.',
        'proof': 'This fixture asks for review and never supplies a mathematical verdict.'})
    assert result['status'] == 'review_pending' and not result['accepted'] and graph.list() == [fid]
'''
    run = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', probe, str(tmp_path),
                          blocked, unavailable, hidden], cwd=Path(__file__).resolve().parents[2],
                         capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert run.returncode == 0, run.stderr


def test_physically_removed_knowledge_preserves_http_mcp_and_original_lean_receipts(tmp_path, monkeypatch):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from pharos.client import Client, PharosHTTPError
    from pharos.integrations import lean_environment
    from pharos.integrations.formal_records import read_exact_snapshot, snapshot_status
    from pharos.resources import PROGRAM, module_specs
    from pharos.tests.test_mcp_bridge import tool_data

    if os.name != 'nt':
        pytest.skip('Pharos live Lean execution requires Windows')
    data = tmp_path / 'data'
    project = data / 'lean'
    project.mkdir(parents=True)
    (project / 'lean-toolchain').write_text('leanprover/lean4:v4.35.0\n', encoding='utf-8')
    binary = lean_environment.toolchain_bin(project)
    if not (binary / 'lean.exe').is_file():
        pytest.skip('Lean 4.35.0 is not installed')
    monkeypatch.setenv('PHAROS_LEAN_TOOLCHAIN_BIN', str(binary))
    monkeypatch.delenv('PHAROS_HTTP_TOKEN', raising=False)
    (project / 'lakefile.toml').write_text('name = "detached_fixture"\n', encoding='utf-8')
    (project / 'lake-manifest.json').write_text(json.dumps({
        'version': '1.1.0', 'packagesDir': '.lake/packages', 'packages': [],
        'name': 'detached_fixture', 'lakeDir': '.lake'}), encoding='utf-8')
    (project / '.lake/build/lib/lean').mkdir(parents=True)
    (project / 'Probe.lean').write_text('theorem detachedFixture : True := trivial\n', encoding='utf-8')
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'data_root': str(data), 'lean_project': str(project),
                                 'runtime_root': str(tmp_path / 'runtime')}), encoding='utf-8')
    program = tmp_path / 'program'
    absent = {'fact_store', 'exploration_notes', 'knowledge_query', 'knowledge_rules', 'lean_correspondence'}
    specs = module_specs()
    without_knowledge = {name: spec for name, spec in specs.items() if name not in absent}

    def supply(units):
        for spec in units.values():
            for path in spec['files']:
                target = program / path
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(PROGRAM / path, target)

    def register(units):
        (program / 'modules.json').write_text(json.dumps({'schema': 1, 'modules': units}), encoding='utf-8')

    # On Windows, the venv launcher wraps the interpreter in another process.
    # Start that interpreter directly so this fixture owns the HTTP server PID.
    executable = sys._base_executable
    dependencies = sysconfig.get_path('purelib')
    launcher = ['-c', 'import runpy,site,sys; site.addsitedir(sys.argv.pop(1)); '
                'runpy.run_module(sys.argv.pop(1), run_name="__main__", alter_sys=True)', dependencies]
    pythonpath = os.pathsep.join((str(program), dependencies))
    environment = {**os.environ, 'PYTHONPATH': pythonpath, 'PYTHONUTF8': '1',
                   'PYTHONDONTWRITEBYTECODE': '1'}

    @contextmanager
    def server():
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        url = f'http://127.0.0.1:{port}'
        with (tmp_path / 'http.log').open('w+', encoding='utf-8') as log:
            process = subprocess.Popen([executable, *launcher, 'pharos.api', '--port', str(port),
                                        '--config', str(config)], cwd=program, env=environment,
                                       stdout=log, stderr=log)
            try:
                client = Client(url, timeout=60)
                deadline = time.monotonic() + 20
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        health = Client(url, timeout=0.25).health()
                    except PharosHTTPError:
                        time.sleep(0.05)
                    else:
                        assert health['pid'] == process.pid
                        yield client
                        break
                else:
                    log.seek(0)
                    pytest.fail('Isolated HTTP service did not start: ' + log.read())
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=5)

    supply(without_knowledge)
    register(without_knowledge)
    for name in absent:
        assert all(not (program / path).exists() for path in specs[name]['files'])
        assert all(not (set(unit['requires']) & absent) for unit in without_knowledge.values())

    arguments = {'source': 'lean/Probe.lean', 'theorem': 'detachedFixture', 'timeout': 55}
    with server() as client:
        components = client.capabilities()['components']
        assert components['lean_execution']['available']
        for name in {'fact_store', 'knowledge_query', 'lean_correspondence'}:
            assert not components[name]['available']
        first = client.call('lean_check', arguments)
        assert first['status'] == 'verified', first['receipt'].get('error')
        page = client.call('file_read', {'path': first['receipt_file'], 'expected_sha256': first['receipt_sha256']})
        assert page['text'].startswith('{') and page['sha256'] == first['receipt_sha256']
        document = client.call('blueprint_document_create', {
            'lean_name': 'detachedFixture',
            'paper_task_id': client.call('task_create', {
                'kind': 'paper', 'goal': 'Ordinary paper',
                'materials': [{'text': 'Plain material'}, {'path': 'lean/Probe.lean'}]})['task_id']})
        parsed = client.call('blueprint_document_get', {'document': document['manifest_path']})
        paper = client.call('blueprint_check', {**arguments, 'document': document['manifest_path'],
                                              'node_id': parsed['nodes'][0]['node_id']})
        assert paper['status'] == 'verified', paper
        assert Path(paper['receipt_file']).parent == Path('formal/paper-receipts')
        locator, original, receipt, graph = read_exact_snapshot(data, paper['graph_id'], paper)
        assert graph['root'] == 'detachedFixture'
        assert snapshot_status(data, locator, receipt, original)['freshness'] == 'valid'
        with pytest.raises(PharosHTTPError, match='dependency_unavailable'):
            client.call('task_create', {'goal': 'Fact material', 'materials': [{'fact_id': 'a' * 16}]})
        with pytest.raises(PharosHTTPError, match='dependency_unavailable'):
            client.call('fact_get', {'fact_id': 'a' * 16})

        async def mcp_check():
            params = StdioServerParameters(command=executable, args=[*launcher, 'pharos.gateway'], cwd=program,
                env={**environment, 'PHAROS_API_URL': client.base_url, 'PHAROS_ROLE': 'researcher'})
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return tool_data(await session.call_tool('lean_check', {**arguments, 'mode': 'declaration'}))

        second = asyncio.run(asyncio.wait_for(mcp_check(), timeout=65))
        assert second['status'] == 'checked', second
        assert not (data / 'fact_graph').exists() and not (data / 'global_memory').exists()

    restored = {name: specs[name] for name in absent}
    supply(restored)
    register(specs)
    with server() as client:
        for result in (first, second):
            path = data / result['receipt_file']
            assert hashlib.sha256(path.read_bytes()).hexdigest() == result['receipt_sha256']
            loaded = client.call('fact_get', {'graph_id': result['graph_id'], 'name': 'detachedFixture'})
            assert loaded['receipt_sha256'] == result['receipt_sha256'], loaded
        indexed = client.call('lean_check', arguments)
        assert indexed['status'] == 'verified', indexed
        assert (data / 'fact_graph' / 'lean_dependencies' / (indexed['graph_id'] + '.json')).is_file()
        log = (data / 'global_memory' / 'verification.jsonl').read_text(encoding='utf-8')
        assert json.loads(log)['status'] == 'verified'

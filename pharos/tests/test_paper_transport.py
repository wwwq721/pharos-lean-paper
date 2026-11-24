"""Real HTTP and stdio MCP paper acceptance; mathematical reports are explicit stubs."""
import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from pharos.client import Client
from pharos.tests.test_mcp_bridge import serving, tool_data
from pharos.tests.test_paper_acceptance import built, reviewer


def test_paper_acceptance_is_the_same_over_real_http_and_mcp(built, tmp_path, monkeypatch):
    monkeypatch.delenv('PHAROS_HTTP_TOKEN', raising=False)
    service, task, build, _ = built
    review_id = reviewer(built)
    arguments = {'task_id': task['task_id'], 'build_id': build['build_id'], 'review_task_id': review_id}
    paths = []
    source = Path(__file__).resolve().parents[2]
    with serving(service, paths) as endpoint, (tmp_path / 'mcp-stderr.log').open('w+', encoding='utf-8') as stderr:
        direct = Client(endpoint, caller='transport-author').call('paper_accept', arguments)
        parameters = StdioServerParameters(command=sys.executable, args=['-m', 'pharos.gateway'], cwd=source,
            env={'PYTHONPATH': str(source), 'PYTHONUTF8': '1', 'PHAROS_API_URL': endpoint,
                 'PHAROS_ROLE': 'researcher', 'PHAROS_CALLER': 'transport-author', 'PHAROS_HTTP_TOKEN': ''},
            encoding='utf-8')
        async def exercise():
            async with stdio_client(parameters, errlog=stderr) as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=10) as session:
                    await session.initialize()
                    names = {t.name for t in (await session.list_tools()).tools}
                    assert {'paper_build', 'paper_accept'} <= names
                    assert tool_data(await session.call_tool('paper_accept', arguments)) == direct
                    bad = await session.call_tool('paper_accept', {**arguments, 'build_id': 'invalid'})
                    payload = bad.model_dump(mode='json', by_alias=True)
                    assert payload.get('isError', payload.get('is_error', False))
                    assert 'Invalid paper build_id' in json.dumps(payload)
        asyncio.run(asyncio.wait_for(exercise(), timeout=30))
    assert ('POST', '/v2/tools/paper_accept') in paths
    assert direct['status'] == 'accepted'

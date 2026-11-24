"""Independent processes can append findings and publish facts without a chat owner."""
import json
import os
from pathlib import Path
import subprocess
import sys

from pharos.core import FactGraph, GlobalMemory


def test_parallel_process_writes_preserve_findings_facts_and_glossary(tmp_path):
    source = Path(__file__).resolve().parents[3]
    child_env = os.environ.copy(); child_env["PYTHONPATH"] = str(source); child_env["PYTHONUTF8"] = "1"
    script = '''from pathlib import Path
import sys
from pharos.core import FactGraph, GlobalMemory
p=Path(sys.argv[1]); tag=sys.argv[2]
g=FactGraph(p); m=GlobalMemory(p)
for i in range(20):
 m.append('plan',claim=f'{tag}-{i}',evidence='并行记录',author=tag)
for i in range(5):
 g.add(author=tag,statement=f'unit storage item {tag}-{i}',proof='test fixture only',glossary_introduces={f'symbol_{tag}_{i}':tag})
'''
    processes = [subprocess.Popen([sys.executable, "-c", script, str(tmp_path), tag], env=child_env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
                 for tag in ["A", "B", "C"]]
    try:
        for proc in processes:
            _, err = proc.communicate(timeout=30)
            assert proc.returncode == 0, err
    finally:
        for proc in processes:
            if proc.poll() is None: proc.kill(); proc.wait()
    rows = GlobalMemory(tmp_path).read("plan")
    assert len(rows) == 60 and len({r["id"] for r in rows}) == 60
    graph = FactGraph(tmp_path)
    assert len(graph.list()) == 15 and all("glossary_introduces:" in graph.get_raw(fid) for fid in graph.list())
    assert all(graph.get_raw(fid).endswith("\n") for fid in graph.list())
    assert not list((tmp_path / "fact_graph").rglob("*.tmp"))

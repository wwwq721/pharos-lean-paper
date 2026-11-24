"""Evidence, concurrency and shared-store regressions; all execution is stubbed."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time

import pytest

from pharos.core import FactGraph, GlobalMemory
from pharos.service import ResearchService
from pharos.tasks import TaskStore


@pytest.fixture
def service(tmp_path):
    result = ResearchService(tmp_path / "shared")
    return result


def call(service, name, arguments, **metadata):
    return service.call(name, arguments, caller="author-run",
                        author="test-author", **metadata)


def host_source(run_id="independent-run", *, output=None, harness="test-harness"):
    source = {"source": "host_tool", "harness": harness, "run_id": run_id, "tool": "test-agent"}
    if output is not None:
        source["receipt"] = {"run_id": run_id, "output": output}
    return source


def review_report():
    return {
        "verdict": "correct",
        "verification_report": {
            "summary": "Stub review fixture for storage tests; no real model judgment.",
            "critical_errors": [], "gaps": [],
        },
        "repair_hints": "",
    }


def prepare_review(service, *, start=True):
    pending = call(service, "fact_submit", {
        "statement": "For every integer n, n + 0 equals n.",
        "proof": "Zero is the additive identity of the integers. Therefore adding zero to any integer n leaves n unchanged.",
    })
    assert pending["status"] == "review_pending" and pending["accepted"] is False
    task_id = pending["task_id"]
    if start:
        call(service, "task_start", {"task_id": task_id, "provenance": host_source()})
    return task_id


def complete_review(service, task_id):
    report = review_report()
    result = call(service, "review_complete", {
        "task_id": task_id, "report": report, "provenance": host_source(output=report),
    })
    assert result["accepted"] is True and result["fact_id"]
    return result


def test_concurrent_direct_api_start_claims_one_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("PHAROS_REGRESSION_API_KEY", "not-a-real-key")
    service = ResearchService(tmp_path / "shared", {"model_api": {
        "protocol": "openai_responses", "base_url": "https://invalid.example/v1",
        "model": "stub-model", "api_key_env": "PHAROS_REGRESSION_API_KEY",
    }})
    task = call(service, "task_create", {"goal": "Test one execution claim", "executor": "model_api"})
    barrier = threading.Barrier(2)
    release = threading.Event()
    entered = threading.Event()
    worker_threads = []
    worker_lock = threading.Lock()
    original_start = TaskStore.start

    def simultaneous_start(store, *args, **kwargs):
        barrier.wait(timeout=5)
        return original_start(store, *args, **kwargs)

    def no_model(context, task_id, config):
        with worker_lock:
            worker_threads.append(threading.current_thread())
        entered.set()
        release.wait(timeout=5)

    monkeypatch.setattr(TaskStore, "start", simultaneous_start)
    monkeypatch.setattr(service, "_api_run", no_model)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(
                lambda _: call(service, "task_start", {"task_id": task["task_id"]}), range(2),
            ))
        assert entered.wait(timeout=3)
        # Both request handlers have returned; let any duplicate thread enter its stub.
        time.sleep(0.05)
        assert len(worker_threads) == 1
        assert all(answer["status"] == "running" for answer in answers)
        assert TaskStore(service.root).get(task["task_id"])["attempt"] == 1
    finally:
        release.set()
        for thread in worker_threads:
            thread.join(timeout=5)
            assert not thread.is_alive()


def test_review_application_is_idempotent_and_does_not_duplicate_verification(service):
    task_id = prepare_review(service)
    first = complete_review(service, task_id)
    memory = GlobalMemory(service.root)
    original_entries = memory.read("verification")
    assert call(service, "review_complete", {"task_id": task_id}) == first
    assert memory.read("verification") == original_entries


def test_old_completed_review_cannot_resurrect_a_revoked_fact(service):
    task_id = prepare_review(service)
    first = complete_review(service, task_id)
    fact_id = first["fact_id"]
    call(service, "fact_revoke", {"fact_id": fact_id, "reason": "Regression fixture", "confirm": True}, role="main")
    graph = FactGraph(service.root)
    assert not graph.exists(fact_id)
    with pytest.raises(ValueError):
        call(service, "review_complete", {"task_id": task_id})
    assert not graph.exists(fact_id)


def test_string_false_does_not_confirm_destructive_revocation(service):
    task_id = prepare_review(service)
    fact_id = complete_review(service, task_id)["fact_id"]
    with pytest.raises(ValueError):
        call(service, "fact_revoke", {
            "fact_id": fact_id, "reason": "This must be rejected", "confirm": "false",
        }, role="main")
    assert FactGraph(service.root).exists(fact_id)


def test_shared_reads_ignore_retired_environment_index(service, monkeypatch):
    added = call(service, "gm_add", {"kind": "direction", "claim": "Localisolationmarker belongs to demo"})
    monkeypatch.setenv("PHAROS_INDEX_URL", "http://127.0.0.1:1")

    def unexpected_network(*args, **kwargs):
        pytest.fail("The shared core must not use an inherited retired index URL")

    monkeypatch.setattr("urllib.request.urlopen", unexpected_network)
    found = call(service, "gm_search", {"query": "Localisolationmarker"})
    assert [entry["id"] for entry in found["results"]] == [added["id"]]
    assert call(service, "gm_get", {"entry_id": added["id"]})["entry"]["id"] == added["id"]
    assert call(service, "fact_search", {"query": "Localisolationmarker"})["results"] == []


@pytest.mark.parametrize("output", [
    "fact_graph/forbidden.pdf", "global_memory/forbidden.pdf", "tasks/forbidden.pdf",
    "formal/forbidden.pdf", "project.json", "ordinary.md",
])
def test_paper_output_cannot_overwrite_evidence_or_non_pdf_paths(service, monkeypatch, output):
    task = call(service, "task_create", {"goal": "Explicitly requested test paper", "kind": "paper"})
    call(service, "file_write", {"path": "paper.md", "text": "A paper draft"})
    rendered = []
    monkeypatch.setattr("pharos.orchestration.render.render", lambda *a, **kw: rendered.append(a))
    with pytest.raises((ValueError, PermissionError)):
        call(service, "paper_build", {"task_id": task["task_id"], "source": "paper.md", "output": output})
    assert rendered == []
    assert call(service, "task_get", {"task_id": task["task_id"]})["input"]["kind"] == "paper"


def blueprint_paper_sources(service):
    from pharos.blueprint import register_document
    from pharos.orchestration.paper_structure import ASSETS
    shutil.copytree(ASSETS, service.root / 'paper/src')
    register_document(service.root, service.root / 'paper/src/content.tex')
    return 'paper/src/content.tex.blueprint.json'


def test_existing_paper_output_requires_matching_binary_fingerprint(service, monkeypatch):
    task = call(service, "task_create", {"goal": "Explicitly requested test paper", "kind": "paper"})
    source = blueprint_paper_sources(service)
    destination = service.root / "paper.pdf"
    old_output = b"%PDF-stub-old-output"
    destination.write_bytes(old_output)
    from pharos.orchestration.paper_publication import pdf_identity
    original_identity = pdf_identity(destination)
    def forbidden_compile(*args, **kwargs):
        raise AssertionError('Existing output must fail before compilation')
    monkeypatch.setattr("pharos.orchestration.paper_delivery._compile", forbidden_compile)
    with pytest.raises(ValueError, match='expected_sha256'):
        call(service, "paper_build", {"task_id": task["task_id"], "source": source, "output": "paper.pdf"})
    assert destination.read_bytes() == old_output
    with pytest.raises(ValueError, match='never overwrites'):
        call(service, "paper_build", {
            "task_id": task["task_id"], "source": source, "output": "paper.pdf",
            "expected_sha256": hashlib.sha256(old_output).hexdigest(),
        })
    assert destination.read_bytes() == old_output and pdf_identity(destination) == original_identity


def test_paper_build_passes_the_documents_visual_style(service, monkeypatch):
    task = call(service, "task_create", {"goal": "Explicit paper style test", "kind": "paper"})
    source = blueprint_paper_sources(service)
    own_macro = service.root / 'paper/src/macros/common.tex'
    own_bytes = own_macro.read_bytes() + br'\newcommand{\MyDocumentNotation}{\mathbb{N}}' + b'\n'
    own_macro.write_bytes(own_bytes)
    selected = []
    # Compiler/web outputs are explicit software stubs; real adapter, staging,
    # custom macro closure and source/record freezing remain exercised.
    def compile_stub(engine, output, main, *, source_directory, recorder):
        assert recorder is True
        staged_macro = source_directory / 'macros/common.tex'
        selected.append(('pdf', staged_macro.read_bytes()))
        assert staged_macro.read_bytes() == own_bytes
        (output / Path(main).with_suffix('.pdf').name).write_bytes(b'%PDF-1.4\n% SOFTWARE FIXTURE\n%%EOF\n')
        (output / Path(main).with_suffix('.fls').name).write_text(
            'PWD ' + str(source_directory) + '\nINPUT ' + str(staged_macro) + '\n', encoding='utf-8')
    def web_stub(entry, output):
        selected.append(('web', (entry.parent / 'macros/common.tex').read_bytes()))
        output.mkdir(parents=True)
        (output / 'index.html').write_bytes(b'SOFTWARE WEB FIXTURE')
        return {'scope': 'software stub'}
    monkeypatch.setattr('pharos.orchestration.paper.tex_engine', lambda: sys.executable)
    monkeypatch.setattr('pharos.orchestration.paper.tex_compile', compile_stub)
    monkeypatch.setattr('pharos.orchestration.paper.blueprint_web', web_stub)
    result = call(service, 'paper_build', {'task_id': task['task_id'], 'source': source, 'output': 'own-macros.pdf'})
    assert sorted(selected) == [('pdf', own_bytes), ('web', own_bytes)]
    record = json.loads((service.root / result['build_record']).read_text(encoding='utf-8'))
    assert any(row['path'] == 'paper/src/macros/common.tex' and row['raw_sha256'] == hashlib.sha256(own_bytes).hexdigest()
               for row in record['sources'])
    assert (service.root / result['build_record']).with_suffix('').joinpath('sources/paper/src/macros/common.tex').read_bytes() == own_bytes
    assert result['scope'] == 'Blueprint web and PDF compilation only'


@pytest.mark.skipif(os.name != "nt", reason="Windows paths are case-insensitive")
@pytest.mark.parametrize("path", ["FACT_GRAPH/facts/forged.md", "TASKS/forged/task.json", "FORMAL/receipt.json"])
def test_uppercase_new_evidence_directory_does_not_bypass_write_gate(service, path):
    with pytest.raises(PermissionError):
        call(service, "file_write", {"path": path, "text": "This is not approved evidence"})
    assert not (service.root / path).exists()


def make_host_task(service, *, start=True):
    task = call(service, "task_create", {"goal": "Host result binding fixture"})
    if start:
        call(service, "task_start", {"task_id": task["task_id"], "provenance": host_source()})
    return task["task_id"]


def test_host_result_requires_a_started_execution(service):
    task_id = make_host_task(service, start=False)
    result = {"text": "Stub output"}
    with pytest.raises(ValueError):
        call(service, "task_result", {"task_id": task_id, "result": result, "provenance": host_source(output=result)})
    assert call(service, "task_get", {"task_id": task_id})["status"] == "pending"


@pytest.mark.parametrize("change", ["run", "harness", "receipt_output", "receipt_json_type", "source_label"])
def test_host_result_is_bound_to_execution_and_exact_receipt_output(service, change):
    task_id = make_host_task(service)
    result = {"ok": True, "text": "Stub output"}
    source = host_source(output=copy.deepcopy(result))
    if change == "run":
        source = host_source("another-run", output=result)
    elif change == "harness":
        source = host_source(output=result, harness="another-harness")
    elif change == "receipt_output":
        source["receipt"]["output"]["text"] = "Different output"
    elif change == "receipt_json_type":
        source["receipt"]["output"]["ok"] = 1
    else:
        source["source"] = "role-label"
    with pytest.raises(ValueError):
        call(service, "task_result", {"task_id": task_id, "result": result, "provenance": source})
    assert call(service, "task_get", {"task_id": task_id})["status"] == "running"


def test_host_result_acknowledgement_is_idempotent_and_completed_result_cannot_change(service):
    task_id = make_host_task(service)
    result = {"text": "Stub output"}
    arguments = {"task_id": task_id, "result": result, "provenance": host_source(output=result)}
    first = call(service, "task_result", arguments)
    assert first["status"] == "completed" and first["result"] == result
    assert call(service, "task_result", arguments) == first
    changed = {"text": "Replacement output"}
    with pytest.raises(ValueError):
        call(service, "task_result", {"task_id": task_id, "result": changed, "provenance": host_source(output=changed)})
    assert call(service, "task_get", {"task_id": task_id})["result"] == result


def test_review_cannot_bind_its_authoring_run_as_the_reviewer(service):
    task_id = prepare_review(service, start=False)
    with pytest.raises(ValueError):
        call(service, "task_start", {"task_id": task_id, "provenance": host_source("author-run")})


def test_cancelled_host_task_does_not_promote_late_completion(service):
    task_id = make_host_task(service)
    assert call(service, "task_cancel", {"task_id": task_id})["status"] == "cancel_requested"
    late = {"text": "A late answer"}
    returned = call(service, "task_result", {"task_id": task_id, "result": late, "provenance": host_source(output=late)})
    assert returned["status"] == "cancel_requested" and returned["result"] is None
    stopped = {"stopped": True}
    cancelled = call(service, "task_result", {
        "task_id": task_id, "result": stopped, "provenance": host_source(output=stopped), "status": "cancelled",
    })
    assert cancelled["status"] == "cancelled"
    assert FactGraph(service.root).list() == []


def test_direct_api_executor_can_read_version_bound_file_materials(tmp_path, monkeypatch):
    monkeypatch.setenv("PHAROS_REGRESSION_API_KEY", "not-a-real-key")
    service = ResearchService(tmp_path / "shared", {"model_api": {
        "protocol": "openai_responses", "base_url": "https://invalid.example/v1",
        "model": "stub-model", "api_key_env": "PHAROS_REGRESSION_API_KEY",
    }})
    text = "The supplied hypothesis is n >= 7; preserve this exact material."
    call(service, "file_write", {"path": "materials/lemma.md", "text": text})
    task = call(service, "task_create", {
        "goal": "Read the supplied material", "executor": "model_api", "materials": [{"path": "materials/lemma.md"}],
    })
    observed = []
    def fake_run(config, messages, descriptions, tool_call, event, cancelled, deadline):
        material = json.loads(messages[0]["content"])["materials"][0]
        if "text" in material:
            observed.append(material["text"])
        elif "file_read" in {tool["name"] for tool in descriptions}:
            observed.append(tool_call("file_read", {"path": material["path"]})["text"])
        return {"status": "completed", "text": "No model was called", "conversation": []}

    monkeypatch.setattr("pharos.executors.model_api.run", fake_run)
    call(service, "task_start", {"task_id": task["task_id"]})
    worker = service._threads[task["task_id"]]
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert observed == [text]
    assert call(service, "task_get", {"task_id": task["task_id"]})["status"] == "completed"


@pytest.mark.parametrize("separator", ["/", "\\"])
def test_memory_and_fact_selectors_cannot_traverse_shared_store(service, separator):
    GlobalMemory(service.root).append("plan", claim="Shared marker", evidence="", author="fixture")
    graph = FactGraph(service.root)
    fact_id = graph.add(author="fixture", statement="Shared marker", proof="Storage test fixture only")
    before = graph.get_raw(fact_id)
    kind = "../../other/global_memory/plan".replace("/", separator)
    with pytest.raises(ValueError, match="unknown kind"):
        call(service, "gm_search", {"query": "Shared", "kinds": [kind]})
    with pytest.raises(ValueError, match="unknown kind"):
        GlobalMemory(service.root).read(kind)
    selector = ("../../../fact_graph/facts/" + fact_id).replace("/", separator)
    assert "Invalid fact_id" in call(service, "fact_get", {"fact_id": selector})["error"]
    assert "Invalid fact_id" in call(service, "fact_revoke", {
        "fact_id": selector, "reason": "must be rejected", "confirm": True,
    }, role="main")["error"]
    with pytest.raises(ValueError, match="Invalid fact_id"):
        graph.verification_record(selector)
    assert graph.get_raw(fact_id) == before
    assert not graph.revoked_dir.exists()
    assert call(service, "gm_search", {"query": "Shared"})["results"]
    assert call(service, "fact_search", {"query": "Shared", "kind": "fact"})["results"]

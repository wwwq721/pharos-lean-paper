"""Migration acceptance: immutable inputs, exact bindings and refusal to overwrite."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import zipfile

import pytest


SPEC = importlib.util.spec_from_file_location(
    "shared_store_migration", Path(__file__).resolve().parents[1] / "migrate-shared-store.py")
M = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = M
SPEC.loader.exec_module(M)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value if isinstance(value, bytes) else (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())
    return path


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def fixture(root, name="old", fact_id="a" * 16, task_id="1" * 24, *, task=True):
    origin = root / name
    write(origin / "project.json", {"name": name, "title": "old source metadata"})
    source = write(origin / "lean/proof.lean", b"theorem claim : True := by trivial\n")
    fact = write(origin / f"fact_graph/facts/{fact_id}.md",
                 (f"---\nfact_id: {fact_id}\nproblem_id: {name}\nauthor: original\npredecessors: []\n"
                  "glossary_introduces:\n  X: local object\n---\n\n## statement\nA claim.\n\n## proof\nA proof.\n").encode())
    receipt = write(origin / "formal/receipts/check.json", {"schema_version": 2, "source": str(source),
                    "result": str(origin / "formal/receipts/check.json"), "status": "verified",
                    "source_sha256": M.sha_file(source), "theorem": "claim", "dependencies": {"nodes": [], "edges": []}})
    review = write(origin / "formal/correspondence/review.json", {"coverage": "conditional", "response": {"verdict": "wrong"}})
    assoc = write(origin / f"fact_graph/verification/{fact_id}.json", {"schema_version": 2, "fact_id": fact_id,
                  "source": "lean/proof.lean", "source_sha256": M.sha_file(source),
                  "receipt_file": "formal/receipts/check.json", "receipt_sha256": M.sha_file(receipt),
                  "correspondence": {"review_file": "formal/correspondence/review.json", "coverage": "conditional"}})
    graph_id = "b" * 24
    graph = write(origin / f"fact_graph/lean_dependencies/{graph_id}.json", {"schema_version": 2,
                  "origin": "lean_proof_term_export", "graph_id": graph_id, "fact_id": fact_id,
                  "source": "lean/proof.lean", "source_sha256": M.sha_file(source),
                  "receipt_file": "formal/receipts/check.json", "receipt_sha256": M.sha_file(receipt),
                  "theorem": "claim", "checked_at": "old-time", "graph": {"nodes": [], "edges": []}})
    write(origin / "global_memory/plan.jsonl", b'{"id":"old-memory","kind":"plan","status":"open","claim":"try"}\n')
    material = write(origin / "notes/input.md", "冻结材料\n".encode())
    if task:
        payload = {"goal": "old goal", "materials": [{"path": "notes/input.md", "sha256": digest("冻结材料\n")}], "kind": "research"}
        write(origin / f"tasks/{task_id}/task.json", {"schema_version": 1, "task_id": task_id,
              "input": payload, "input_sha256": digest(payload), "status": "completed",
              "request_id": "request-" + task_id, "application": {"materials_after": payload["materials"]}})
        write(origin / f"tasks/{task_id}/events.jsonl", b'{"kind":"completed","actual":true}\n')
    return {"origin": origin, "source": source, "fact": fact, "receipt": receipt,
            "review": review, "association": assoc, "graph": graph, "material": material}


def test_in_place_preserves_original_bytes_and_frozen_materials(tmp_path):
    files = fixture(tmp_path)
    nested_receipt = write(files["origin"] / "old-subject/formal/check.receipt.json", b'{"actual":"old nested receipt"}\n')
    public_module = write(tmp_path / "lean/Shared/Basic.lean", b"-- current public module\n")
    originals = {key: path.read_bytes() for key, path in files.items() if path.is_file()}
    task_bytes = (files["origin"] / ("tasks/" + "1" * 24 + "/task.json")).read_bytes()
    migration = M.Migration(tmp_path, tmp_path).build()
    report = migration.apply(prune_source=True)
    assert report["validation"]["all_hashes_match"]
    assert (tmp_path / ("fact_graph/facts/" + "a" * 16 + ".md")).read_bytes() == originals["fact"]
    for key in ("source", "receipt", "review", "association", "graph"):
        archived = tmp_path / ("formal/history/old/" + files[key].relative_to(files["origin"]).as_posix())
        assert archived.read_bytes() == originals[key]
    global_task = tmp_path / ("tasks/" + "1" * 24)
    assert (global_task / "task.json").read_bytes() == task_bytes
    locations = json.loads((global_task / "material-locations.json").read_text(encoding="utf-8"))
    for kind in ("input_materials", "applied_materials"):
        row = locations[kind][0]
        assert row["status"] == "available"
        assert (tmp_path / row["path"]).read_bytes() == originals["material"]
    assert files["material"].exists()  # Ordinary material location was not relocated.
    files["material"].write_text("new current text", encoding="utf-8")
    assert (tmp_path / locations["input_materials"][0]["path"]).read_bytes() == originals["material"]
    wrapper = json.loads((tmp_path / ("fact_graph/verification/" + "a" * 16 + ".json")).read_text(encoding="utf-8"))
    assert "coverage" not in wrapper  # The original conditional review was not promoted.
    assert M.sha_file(tmp_path / wrapper["archive"]["association_file"]) == wrapper["archive"]["association_sha256"]
    assert not (files["origin"] / "project.json").exists()
    assert not (files["origin"] / "fact_graph").exists()
    assert not nested_receipt.exists()
    assert (tmp_path / "formal/history/old/old-subject/formal/check.receipt.json").read_bytes() == b'{"actual":"old nested receipt"}\n'
    assert public_module.read_bytes() == b"-- current public module\n"


def test_conflicting_fact_id_stops_before_writing(tmp_path):
    fixture(tmp_path, "one", task=False)
    fixture(tmp_path, "two", task=False)
    with pytest.raises(M.MigrationError, match="Different contents collide"):
        M.Migration(tmp_path, tmp_path).build()
    assert not (tmp_path / "fact_graph").exists()
    assert (tmp_path / "one/project.json").exists()


def test_missing_task_material_is_not_replaced_with_current_text(tmp_path):
    f = fixture(tmp_path)
    f["material"].write_text("changed after the original review", encoding="utf-8")
    stage = tmp_path / "separate-stage"
    migration = M.Migration(tmp_path, stage).build()
    migration.apply()
    row = json.loads((stage / ("tasks/" + "1" * 24 + "/material-locations.json")).read_text(encoding="utf-8"))["input_materials"][0]
    assert row["status"] == "missing" and row["path"] is None
    assert f["source"].exists()  # Staging never prunes the original data root.


def test_exact_historical_material_is_found_when_current_file_changed(tmp_path):
    f = fixture(tmp_path)
    frozen = f["material"].read_bytes()
    f["material"].write_text("current changed material", encoding="utf-8")
    write(f["origin"] / "reviews/original-input.md", frozen)
    stage = tmp_path / "separate-stage"
    M.Migration(tmp_path, stage).build().apply()
    row = json.loads((stage / ("tasks/" + "1" * 24 + "/material-locations.json")).read_text(encoding="utf-8"))["input_materials"][0]
    assert row["status"] == "available"
    assert (stage / row["path"]).read_bytes() == frozen


def test_source_change_after_dry_run_and_destination_collision_are_refused(tmp_path):
    f = fixture(tmp_path)
    stage = tmp_path / "separate-stage"
    migration = M.Migration(tmp_path, stage).build()
    f["source"].write_text("changed source", encoding="utf-8")
    with pytest.raises(M.MigrationError, match="Source changed"):
        migration.apply()
    assert not stage.exists()
    migration = M.Migration(tmp_path, stage).build()
    (stage / "fact_graph").mkdir(parents=True)
    with pytest.raises(M.MigrationError, match="Destination store already exists"):
        migration.apply()


def test_recorded_path_cannot_read_outside_legacy_origin(tmp_path):
    f = fixture(tmp_path)
    task_file = f["origin"] / ("tasks/" + "1" * 24 + "/task.json")
    task = json.loads(task_file.read_text(encoding="utf-8"))
    task["input"]["materials"][0]["path"] = "../../outside.md"
    task["input_sha256"] = digest(task["input"])
    write(task_file, task)
    with pytest.raises(M.MigrationError, match="Path escapes"):
        M.Migration(tmp_path, tmp_path).build()


def test_original_zip_member_is_restored_by_exact_fingerprint(tmp_path):
    data = tmp_path / "data"
    f = fixture(data)
    frozen = f["material"].read_bytes()
    f["material"].write_text("changed present draft", encoding="utf-8")
    extras = tmp_path / "old-archives"
    extras.mkdir()
    archive = extras / "old-inputs.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("old/notes/input.md", frozen)
        z.writestr("../do-not-extract.md", b"unrelated")
    stage = tmp_path / "staged"
    M.Migration(data, stage, [extras]).build().apply()
    row = json.loads((stage / ("tasks/" + "1" * 24 + "/material-locations.json")).read_text(encoding="utf-8"))["input_materials"][0]
    assert row["status"] == "available"
    assert row["recovered_from"]["zip_member"] == "old/notes/input.md"
    assert (stage / row["path"]).read_bytes() == frozen
    assert archive.exists() and not (stage.parent / "do-not-extract.md").exists()


def test_pending_association_recovery_requires_the_complete_recorded_digest(tmp_path):
    f = fixture(tmp_path)
    pending = json.loads(f["association"].read_text(encoding="utf-8"))
    pending["method"] = "lean"
    pending["correspondence"] = {"status": "pending", "proposed_by": "actual-author",
                                 "proposal": "actual proposal", "kernel_checked": False}
    write(f["association"], pending)
    expected = digest(f["association"].read_text(encoding="utf-8"))
    task_file = f["origin"] / ("tasks/" + "1" * 24 + "/task.json")
    task = json.loads(task_file.read_text(encoding="utf-8"))
    task["input"]["materials"] = [{"path": "fact_graph/verification/" + "a" * 16 + ".json", "sha256": expected}]
    task["input_sha256"] = digest(task["input"])
    write(task_file, task)
    accepted = {**pending, "correspondence": {**pending["correspondence"],
                "status": "accepted", "method": "model_correspondence_review", "coverage": "exact",
                "review_file": "formal/correspondence/review.json", "review_sha256": M.sha_file(f["review"])}}
    write(f["association"], accepted)
    stage = tmp_path / "staged"
    M.Migration(tmp_path, stage, recover_pending=True).build().apply()
    row = json.loads((stage / ("tasks/" + "1" * 24 + "/material-locations.json")).read_text(encoding="utf-8"))["input_materials"][0]
    assert row["status"] == "available"
    assert row["recovered_from"]["method"] == "restore_pending_association_exact_text_digest"
    restored = (stage / row["path"]).read_text(encoding="utf-8")
    assert digest(restored) == expected
    assert json.loads(restored) == pending
    assert json.loads(f["association"].read_text(encoding="utf-8")) == accepted

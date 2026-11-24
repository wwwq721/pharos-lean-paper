"""One-time, byte-preserving migration from legacy project stores to one data root.

This is an operator migration, not a lookup service.  It does not import Pharos,
run Lean, call models, change mathematical statuses, or rewrite frozen inputs.
Without --apply it only inspects files and writes the explicitly named report.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any
import uuid
import zipfile


STORES = ("fact_graph", "formal", "global_memory", "tasks")
TERMINAL = {"completed", "failed", "cancelled"}
FACT_ID = re.compile(r"[0-9a-f]{16}")
TASK_ID = re.compile(r"[0-9a-f]{24}")
GRAPH_ID = re.compile(r"[0-9a-f]{24}")


class MigrationError(ValueError):
    pass


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def text_digest(data: bytes) -> str | None:
    try:
        # Match Path.read_text() and the existing TaskStore.digest(text) contract.
        text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return None
    canonical = json.dumps(text, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")).encode("utf-8")
    return sha_bytes(canonical)


def json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def relative(path: Path, base: Path) -> str:
    return path.relative_to(base).as_posix()


def inside(root: Path, name: str | Path) -> Path:
    path = Path(str(name).replace("\\", "/"))
    path = (path if path.is_absolute() else root / path).resolve()
    if path == root or not path.is_relative_to(root):
        raise MigrationError(f"Path escapes the declared source: {name}")
    return path


@dataclass
class Output:
    path: str
    sha256: str
    source: Path | None = None
    data: bytes | None = None
    purposes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class MaterialCandidate:
    file: Path
    member: str | None = None
    member_index: int | None = None
    recovered: bytes | None = None
    method: str | None = None

    def read(self) -> bytes:
        if self.recovered is not None:
            return self.recovered
        if self.member is None:
            return self.file.read_bytes()
        with zipfile.ZipFile(self.file) as archive:
            info = archive.infolist()[self.member_index]
            if info.filename != self.member:
                raise MigrationError(f"Archive member changed: {self.file}")
            return archive.read(info)

    def provenance(self) -> dict:
        return {"file": str(self.file), **({"zip_member": self.member} if self.member else {}),
                **({"method": self.method} if self.method else {})}


class Migration:
    def __init__(self, source: Path, target: Path, extra_candidates=(), recover_pending=False):
        self.source = source.resolve()
        self.target = target.resolve()
        if self.source == self.source.parent:
            raise MigrationError("The source must not be a drive or filesystem root")
        self.outputs: dict[str, Output] = {}
        self.sources: dict[Path, str] = {}
        self.moves: dict[Path, str] = {}
        self.remove: set[Path] = set()
        self.origins: list[Path] = []
        self.extra_candidates = tuple(Path(p).resolve() for p in extra_candidates)
        self.recover_pending = recover_pending
        self.warnings: list[dict] = []
        self.counts: Counter = Counter()
        self.materials: list[dict] = []
        self.request_ids: dict[str, str] = {}
        self._text_files: dict[str, list[MaterialCandidate]] | None = None
        self._archived_bytes: dict[str, str] = {}
        self.missing_materials: list[dict] = []

    def remember(self, path: Path) -> str:
        path = path.resolve()
        if not path.is_relative_to(self.source) and not any(
                path == extra or path.is_relative_to(extra) for extra in self.extra_candidates):
            raise MigrationError(f"Source file leaves data root: {path}")
        value = sha_file(path)
        old = self.sources.setdefault(path, value)
        if old != value:
            raise MigrationError(f"Source changed during inspection: {path}")
        return value

    def add(self, name: str, *, source: Path | None = None, value: Any = None,
            data: bytes | None = None, purpose: str) -> None:
        pure = Path(name)
        if pure.is_absolute() or ".." in pure.parts or not pure.parts or pure.parts[0] not in STORES:
            raise MigrationError(f"Invalid destination: {name}")
        name = pure.as_posix()
        key = name.casefold()
        if source is not None:
            source = source.resolve()
            digest = self.remember(source)
        else:
            data = json_bytes(value) if data is None else data
            digest = sha_bytes(data)
        existing = self.outputs.get(key)
        if existing:
            if existing.sha256 != digest:
                raise MigrationError(f"Different contents collide at {name}")
            if purpose not in existing.purposes:
                existing.purposes.append(purpose)
            return
        self.outputs[key] = Output(name, digest, source, data, [purpose])

    def archive(self, path: Path, origin: Path, purpose: str) -> str:
        path = path.resolve()
        destination = f"formal/history/{origin.name}/{relative(path, origin)}"
        self.add(destination, source=path, purpose=purpose)
        self.moves[path] = destination
        self.remove.add(path)
        self._archived_bytes.setdefault(self.sources[path], destination)
        return destination

    def locator(self, origin: Path, name: str) -> str:
        path = inside(origin, name)
        if not path.is_file():
            self.warnings.append({"kind": "missing_evidence_file", "origin": origin.name,
                                  "path": str(path)})
            return f"formal/history/{origin.name}/{relative(path, origin)}"
        if path not in self.moves:
            return self.archive(path, origin, "referenced historical evidence")
        return self.moves[path]

    def build(self) -> "Migration":
        if not self.source.is_dir():
            raise MigrationError("Source data root does not exist")
        self.origins = sorted(p.resolve() for p in self.source.iterdir()
                              if p.is_dir() and (p / "project.json").is_file())
        if not self.origins:
            raise MigrationError("No legacy stores found; refusing to guess or migrate twice")
        for origin in self.origins:
            if origin.parent != self.source:
                raise MigrationError("Legacy directory link leaves data root")
            self.archive(origin / "project.json", origin, "historical source metadata")
            # Formal trees can contain old modules, receipts, logs and custom evidence.
            # Preserve every file; filenames and contents are not semantic dedup keys.
            files = set(origin.rglob("*.lean"))
            for area in origin.rglob("*"):
                if area.is_dir() and area.name.casefold() == "formal":
                    files.update(p for p in area.rglob("*") if p.is_file())
            for p in sorted(files):
                self.archive(p, origin, "historical Lean source and execution evidence")
            self.facts(origin)
            self.tasks(origin)
        self.memory()
        for origin in self.origins:
            self.associations(origin)
            self.graphs(origin)
        # Material snapshots must be resolved after all original evidence is archived.
        for item in self.materials:
            self.task_materials(*item["args"])
        self.validate_fact_dependencies()
        return self

    def facts(self, origin: Path) -> None:
        graph = origin / "fact_graph"
        if not graph.is_dir():
            return
        known: set[Path] = set()
        for area in ("facts", "_revoked"):
            for p in sorted((graph / area).glob("*.md")):
                if not FACT_ID.fullmatch(p.stem):
                    raise MigrationError(f"Invalid fact filename: {p}")
                raw = p.read_bytes()
                match = re.search(rb"(?m)^fact_id:\s*([0-9a-f]{16})\s*$", raw)
                if not match or match.group(1).decode() != p.stem:
                    raise MigrationError(f"Fact identity disagrees with filename: {p}")
                target = f"fact_graph/{area}/{p.name}"
                other = f"fact_graph/{'_revoked' if area == 'facts' else 'facts'}/{p.name}".casefold()
                if other in self.outputs:
                    raise MigrationError(f"Fact is both active and revoked: {p.stem}")
                self.add(target, source=p, purpose="original fact, ID and mathematical body")
                self.moves[p.resolve()] = target
                self.remove.add(p.resolve())
                known.add(p.resolve())
                self.counts["facts" if area == "facts" else "revoked_facts"] += 1
        for area in ("verification", "lean_dependencies"):
            known.update(p.resolve() for p in (graph / area).glob("*.json"))
        for p in sorted(graph.rglob("*")):
            if p.is_file() and p.resolve() not in known:
                self.archive(p, origin, "retired glossary/cache or fact graph history")

    def tasks(self, origin: Path) -> None:
        directory = origin / "tasks"
        if not directory.is_dir():
            return
        known: set[Path] = set()
        for record_file in sorted(directory.glob("*/task.json")):
            task = json.loads(record_file.read_text(encoding="utf-8"))
            tid = task.get("task_id")
            if not isinstance(tid, str) or not TASK_ID.fullmatch(tid) or tid != record_file.parent.name:
                raise MigrationError(f"Invalid task identity: {record_file}")
            if task.get("status") not in TERMINAL:
                raise MigrationError(f"Task {tid} is not terminal; finish/stop it before migration")
            if "input" not in task or text_input_digest(task["input"]) != task.get("input_sha256"):
                raise MigrationError(f"Frozen task input digest differs: {tid}")
            if task.get("request_id"):
                rid = task["request_id"]
                previous = self.request_ids.setdefault(rid, tid)
                if previous != tid:
                    raise MigrationError(f"Conflicting task request_id: {rid}")
            for p in sorted(record_file.parent.rglob("*")):
                if p.is_file():
                    self.add(f"tasks/{tid}/{relative(p, record_file.parent)}", source=p,
                             purpose="original terminal task input, result and execution history")
                    self.moves[p.resolve()] = f"tasks/{tid}/{relative(p, record_file.parent)}"
                    self.remove.add(p.resolve())
                    known.add(p.resolve())
            self.materials.append({"args": (origin, task)})
            self.counts["tasks"] += 1
        for p in sorted(directory.rglob("*")):
            if not p.is_file() or p.resolve() in known:
                continue
            if p.parent.name == "policies" and p.suffix == ".json":
                self.add(f"tasks/policies/{p.name}", source=p, purpose="frozen review-policy bundle")
                self.moves[p.resolve()] = f"tasks/policies/{p.name}"
                self.remove.add(p.resolve())
            else:
                self.archive(p, origin, "historical task-support file")

    def memory(self) -> None:
        kinds: dict[str, list[tuple[Path, dict, bytes]]] = defaultdict(list)
        seen: dict[str, bytes] = {}
        for origin in self.origins:
            for p in sorted((origin / "global_memory").glob("*")):
                if not p.is_file():
                    continue
                self.archive(p, origin, "original research/event stream")
                if p.suffix != ".jsonl":
                    continue
                for number, line in enumerate(p.read_bytes().splitlines(), 1):
                    if not line.strip():
                        continue
                    try:
                        entry = json.loads(line)
                    except (ValueError, UnicodeDecodeError) as exc:
                        raise MigrationError(f"Invalid JSONL {p}:{number}: {exc}") from exc
                    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                        raise MigrationError(f"Event/finding lacks original ID: {p}:{number}")
                    eid = entry["id"]
                    canonical = json.dumps(entry, ensure_ascii=False, sort_keys=True).encode("utf-8")
                    if eid in seen:
                        if seen[eid] != canonical:
                            raise MigrationError(f"Conflicting research/event ID: {eid}")
                        continue
                    seen[eid] = canonical
                    kinds[p.stem].append((p, entry, line))
                    self.counts["memory:" + p.stem] += 1
        for kind, entries in kinds.items():
            self.add(f"global_memory/{kind}.jsonl", data=b"".join(line + b"\n" for _, _, line in entries),
                     purpose="merged records with original IDs, content and statuses")

    def associations(self, origin: Path) -> None:
        for p in sorted((origin / "fact_graph/verification").glob("*.json")):
            record = json.loads(p.read_text(encoding="utf-8"))
            fid = record.get("fact_id")
            if not isinstance(fid, str) or not FACT_ID.fullmatch(fid) or fid != p.stem:
                raise MigrationError(f"Invalid association identity: {p}")
            archived = self.archive(p, origin, "original fact-to-Lean association")
            archive = {"association_file": archived, "association_sha256": self.sources[p.resolve()],
                       "origin_root": str(origin),
                       "source": self.locator(origin, record["source"]),
                       "receipt_file": self.locator(origin, record["receipt_file"])}
            review = record.get("correspondence", {}).get("review_file")
            if review:
                archive["review_file"] = self.locator(origin, review)
            self.add(f"fact_graph/verification/{p.name}",
                     value={"schema_version": 3, "fact_id": fid, "archive": archive},
                     purpose="direct locations for exact archived association and evidence")
            self.counts["associations"] += 1

    def graphs(self, origin: Path) -> None:
        for p in sorted((origin / "fact_graph/lean_dependencies").glob("*.json")):
            record = json.loads(p.read_text(encoding="utf-8"))
            gid = record.get("graph_id")
            if not isinstance(gid, str) or not GRAPH_ID.fullmatch(gid) or gid != p.stem:
                raise MigrationError(f"Invalid graph identity: {p}")
            archived = self.archive(p, origin, "original Lean dependency export snapshot")
            summary = {key: record[key] for key in ("graph_id", "origin", "fact_id", "fact_content_sha256",
                       "source_sha256", "receipt_sha256", "theorem", "checked_at") if key in record}
            summary.update(schema_version=3,
                           source=self.locator(origin, record["source"]),
                           receipt_file=self.locator(origin, record["receipt_file"]),
                           archive={"record_file": archived, "record_sha256": self.sources[p.resolve()],
                                    "origin_root": str(origin)})
            self.add(f"fact_graph/lean_dependencies/{p.name}", value=summary,
                     purpose="direct graph/receipt references, no duplicated active node graph")
            self.counts["graphs"] += 1

    def candidates(self, root: Path):
        allowed = {".md", ".tex", ".lean", ".json", ".txt", ".css", ".html", ".py", ".toml", ".jsonl", ".yml", ".yaml"}
        paths = [root] if root.is_file() else sorted(root.rglob("*"))
        for p in paths:
            if not p.is_file() or any(x in p.parts for x in (".git", ".lake", "__pycache__")):
                continue
            if any(x.startswith(("migration-staged-data", ".migration-stage-")) for x in p.parts):
                continue
            if p.name in {"before-data.zip", "before-source.zip"} and p.parent.name.startswith("shared-results-implementation-"):
                continue  # These contain the current baseline, already searched directly.
            if p.resolve().is_relative_to(self.target) and self.target != self.source:
                continue  # Never search a previously generated staging tree as evidence.
            if p.suffix.lower() == ".zip":
                try:
                    with zipfile.ZipFile(p) as archive:
                        for index, info in enumerate(archive.infolist()):
                            if not info.is_dir() and info.file_size <= 64 * 1024 * 1024 and Path(info.filename).suffix.lower() in allowed:
                                yield MaterialCandidate(p.resolve(), info.filename, index)
                except (OSError, zipfile.BadZipFile):
                    self.warnings.append({"kind": "unreadable_candidate_archive", "path": str(p)})
            elif p.suffix.lower() in allowed and p.stat().st_size <= 64 * 1024 * 1024:
                yield MaterialCandidate(p.resolve())

    def text_index(self) -> dict[str, list[MaterialCandidate]]:
        if self._text_files is None:
            self._text_files = defaultdict(list)
            recovered = defaultdict(list)
            wanted = {m.get("sha256") for item in self.materials for task in [item["args"][1]]
                      for group in (task["input"].get("materials", []), task.get("application", {}).get("materials_after", []))
                      for m in group if isinstance(m, dict) and m.get("path")}
            for directory in [*self.origins, *self.extra_candidates]:
                for candidate in self.candidates(directory):
                    raw = candidate.read()
                    digest = text_digest(raw)
                    if digest in wanted:
                        self._text_files[digest].append(candidate)
                    # Original review_link replaced pending status and appended review keys.
                    # Recover only this exact known transformation, and only if the old
                    # task's cryptographic text fingerprint proves the full result.
                    if self.recover_pending and b'"correspondence"' in raw and b'"fact_id"' in raw:
                        try:
                            original = json.loads(raw)
                            corr = original.get("correspondence", {})
                            keys = ("status", "proposed_by", "proposal", "kernel_checked")
                            if original.get("method") != "lean" or corr.get("method") != "model_correspondence_review" or not all(k in corr for k in keys):
                                continue
                            original["correspondence"] = {k: "pending" if k == "status" else corr[k] for k in keys}
                            pending = json_bytes(original)
                            pending_digest = text_digest(pending)
                            if pending_digest in wanted:
                                recovered[pending_digest].append(MaterialCandidate(candidate.file, candidate.member,
                                    candidate.member_index, pending, "restore_pending_association_exact_text_digest"))
                        except (ValueError, AttributeError, TypeError):
                            pass
            # Prefer an actual preserved file/member to an exactly reconstructed text.
            for digest, candidates in recovered.items():
                self._text_files[digest].extend(candidates)
        return self._text_files

    def material(self, origin: Path, item: dict, index: int) -> dict:
        original = item["path"]
        expected = item.get("sha256")
        row = {"index": index, "original_path": original, "sha256": expected,
               "path": None, "raw_sha256": None, "status": "missing"}
        if not isinstance(expected, str):
            row["reason"] = "Original material has no recorded text fingerprint"
            self.counts["missing_materials"] += 1
            return row
        direct = inside(origin, original)
        candidates = [MaterialCandidate(direct)] if direct.is_file() and text_digest(direct.read_bytes()) == expected else []
        if not candidates:
            candidates = self.text_index().get(expected, [])
        if not candidates:
            row["reason"] = "No preserved file matches the original TaskStore text fingerprint"
            self.counts["missing_materials"] += 1
            return row
        chosen = candidates[0]
        raw = chosen.read()
        if text_digest(raw) != expected:
            raise MigrationError("Material candidate changed after matching its recorded fingerprint")
        self.remember(chosen.file)
        raw_sha = sha_bytes(raw)
        destination = self._archived_bytes.get(raw_sha)
        if destination is None:
            suffix = Path(chosen.member or chosen.file.name).suffix.lower() or ".txt"
            destination = f"formal/history/materials/{raw_sha}{suffix}"
            if chosen.member or chosen.recovered is not None:
                purpose = ("exact task text restored by the original pending-review transformation"
                           if chosen.recovered is not None else "exact frozen historical task material from original archive member")
                self.add(destination, data=raw, purpose=purpose)
            else:
                self.add(destination, source=chosen.file, purpose="exact frozen historical task material")
            self._archived_bytes[raw_sha] = destination
        row.update(path=destination, raw_sha256=raw_sha, status="available", recovered_from=chosen.provenance())
        self.counts["located_materials"] += 1
        if chosen.method:
            self.counts["restored_pending_materials"] += 1
        return row

    def task_materials(self, origin: Path, task: dict) -> None:
        record = {"schema_version": 1, "input_sha256": task["input_sha256"],
                  "origin_root": str(origin), "input_materials": [], "applied_materials": []}
        pairs = [("input_materials", task["input"].get("materials", [])),
                 ("applied_materials", task.get("application", {}).get("materials_after", []))]
        for key, items in pairs:
            for index, item in enumerate(items):
                if isinstance(item, dict) and item.get("path"):
                    row = self.material(origin, item, index)
                    record[key].append(row)
                    if row["status"] == "missing":
                        self.missing_materials.append({"task_id": task["task_id"], "kind": key, "origin": origin.name, **row})
        self.add(f"tasks/{task['task_id']}/material-locations.json", value=record,
                 purpose="current immutable attachment locations bound to untouched old task input")

    def validate_fact_dependencies(self) -> None:
        active = {Path(o.path).stem for o in self.outputs.values() if o.path.startswith("fact_graph/facts/")}
        for output in self.outputs.values():
            if not output.path.startswith("fact_graph/facts/") or output.source is None:
                continue
            raw = output.source.read_text(encoding="utf-8")
            match = re.search(r"(?m)^predecessors:\s*\[(.*?)\]\s*$", raw)
            for fid in [x.strip() for x in match.group(1).split(",") if x.strip()] if match else []:
                if fid not in active:
                    raise MigrationError(f"Missing/revoked predecessor {fid} in {output.path}")

    def link_changes(self) -> list[dict]:
        result = []
        moved = {path: name for path, name in self.moves.items() if path in self.remove}
        for origin in self.origins:
            for doc in sorted(origin.rglob("*.md")):
                if doc.resolve() in self.remove:
                    continue
                text = doc.read_text(encoding="utf-8")
                for match in re.finditer(r"\]\(([^)]+)\)", text):
                    target = match.group(1).strip("<>").split("#", 1)[0]
                    if target.startswith(("https://", "http://", "#", "plugin://")):
                        continue
                    path = (doc.parent / target.replace("\\", "/")).resolve()
                    if path in moved:
                        result.append({"document": relative(doc, self.source),
                                       "document_sha256": sha_file(doc), "old_target": match.group(1),
                                       "new_data_root_path": moved[path]})
        return result

    def report(self) -> dict:
        return {"schema_version": 1, "source": str(self.source), "target": str(self.target),
                "origins": [p.name for p in self.origins], "counts": dict(self.counts),
                "extra_candidate_roots": [str(p) for p in self.extra_candidates],
                "exact_pending_recovery_enabled": self.recover_pending,
                "outputs": [{"path": o.path, "sha256": o.sha256,
                             "source": str(o.source) if o.source else None,
                             "purposes": o.purposes} for o in sorted(self.outputs.values(), key=lambda x: x.path)],
                "original_file_sha256": {(relative(p, self.source) if p.is_relative_to(self.source) else str(p)): digest for p, digest in sorted(self.sources.items())},
                "source_files_to_remove": sorted(relative(p, self.source) for p in self.remove),
                "warnings": self.warnings, "missing_task_materials": self.missing_materials,
                "current_markdown_links_to_update": self.link_changes()}

    def unchanged(self) -> None:
        for p, digest in self.sources.items():
            if not p.is_file() or sha_file(p) != digest:
                raise MigrationError(f"Source changed before publication: {p}")

    def apply(self, prune_source: bool = False) -> dict:
        self.unchanged()
        self.target.mkdir(parents=True, exist_ok=True)
        for name in STORES:
            path = self.target / name
            if path.exists():
                raise MigrationError(f"Destination store already exists; refusing to overwrite: {path}")
        stage = self.target / (".migration-stage-" + uuid.uuid4().hex)
        stage.mkdir()
        if stage.resolve().parent != self.target:
            raise MigrationError("Publication staging directory leaves destination root")
        published: list[str] = []
        try:
            for output in self.outputs.values():
                path = stage / output.path
                path.parent.mkdir(parents=True, exist_ok=True)
                if output.source is not None:
                    shutil.copyfile(output.source, path)
                else:
                    path.write_bytes(output.data or b"")
                if sha_file(path) != output.sha256:
                    raise MigrationError(f"Copied file digest mismatch: {output.path}")
            self.unchanged()
            for name in STORES:
                (stage / name).mkdir(exist_ok=True)
                final = self.target / name
                if final.exists():
                    raise MigrationError(f"Destination appeared concurrently: {final}")
                os.replace(stage / name, final)
                published.append(name)
        except Exception:
            for name in reversed(published):
                os.replace(self.target / name, stage / name)
            raise
        # Never recursively delete a computed path: prune only inventoried files.
        if prune_source:
            if self.target != self.source:
                raise MigrationError("--prune-source is allowed only for in-place publication")
            self.unchanged()
            for path in sorted(self.remove, reverse=True):
                resolved = path.resolve()
                if not resolved.is_relative_to(self.source) or not any(resolved.is_relative_to(o) for o in self.origins):
                    raise MigrationError(f"Unsafe cleanup target: {path}")
                path.unlink()
            for origin in self.origins:
                directories = sorted((p for p in origin.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True)
                for directory in directories:
                    try:
                        directory.rmdir()
                    except OSError:
                        pass  # Ordinary materials and unselected metadata stay in place.
        stage.rmdir()
        result = self.report()
        result.update(applied=True, source_pruned=prune_source)
        result["validation"] = validate_outputs(self.target, result)
        return result


def text_input_digest(value: Any) -> str:
    return sha_bytes(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":")).encode("utf-8"))


def validate_outputs(root: Path, report: dict) -> dict:
    checked = 0
    for output in report["outputs"]:
        path = inside(root.resolve(), output["path"])
        if not path.is_file() or sha_file(path) != output["sha256"]:
            raise MigrationError(f"Published file differs: {output['path']}")
        checked += 1
    return {"files_checked": checked, "all_hashes_match": True}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--target", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--prune-source", action="store_true")
    parser.add_argument("--validate", type=Path, metavar="EXISTING_REPORT")
    parser.add_argument("--extra-candidates", type=Path, action="append", default=[],
                        help="Explicit additional historical text/archive roots; exact fingerprint matches only")
    parser.add_argument("--recover-pending-associations", action="store_true",
                        help="Restore the known pending-review form only when its entire original text digest matches")
    args = parser.parse_args(argv)
    if args.validate:
        report = json.loads(args.validate.read_text(encoding="utf-8"))
        root = (args.target or Path(report["target"])).resolve()
        result = {"validation": validate_outputs(root, report), "target": str(root)}
    else:
        if args.source is None:
            parser.error("--source is required except with --validate")
        if args.prune_source and not args.apply:
            parser.error("--prune-source requires explicit --apply")
        target = args.target or args.source
        if args.prune_source and target.resolve() != args.source.resolve():
            parser.error("--prune-source requires an in-place target")
        migration = Migration(args.source, target, args.extra_candidates, args.recover_pending_associations).build()
        result = migration.apply(args.prune_source) if args.apply else migration.report()
        result.setdefault("applied", False)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_bytes(json_bytes(result))
    print(json.dumps({key: result[key] for key in ("applied", "source_pruned", "counts", "validation") if key in result}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

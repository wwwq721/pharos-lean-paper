"""Editorial reading notes belong to a project and to one exact fact version."""
import json
from pathlib import Path
import re

from pharos.core.factgraph import fact_content_digest


def read_erratum(graph, fact_id, raw=None):
    if not re.fullmatch(r"[0-9a-f]{16}", fact_id):
        raise ValueError("Invalid fact_id for erratum")
    root = Path(graph.root).resolve()
    directory = root / "notes" / "errata" / fact_id
    if not directory.is_dir():
        return None
    raw = graph.get_raw(fact_id) if raw is None else raw
    if raw is None:
        return None
    revision = fact_content_digest(raw)
    path = directory / (revision + ".json")
    result = {"path": path.relative_to(root).as_posix(), "revision": revision}
    try:
        if not path.resolve().is_relative_to(root):
            raise ValueError("Erratum path leaves the data root")
        note = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(note, dict) or not isinstance(note.get("text"), str) or not note["text"].strip():
            raise ValueError("Expected nonempty erratum text")
        result["text"] = note["text"]
        if "replacement" in note:
            target = note["replacement"]
            if not isinstance(target, dict):
                raise ValueError("Invalid erratum replacement")
            target_id, target_revision = target.get("fact_id"), target.get("revision")
            if not isinstance(target_id, str) or not re.fullmatch(r"[0-9a-f]{16}", target_id):
                raise ValueError("Invalid replacement fact_id")
            if not isinstance(target_revision, str) or not re.fullmatch(r"[0-9a-f]{64}", target_revision):
                raise ValueError("Expected a fact_id and exact revision for the replacement")
            result["replacement"] = {"fact_id": target_id, "revision": target_revision}
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        return {"path": result["path"], "status": "unavailable", "reason": str(exc)}
    return result

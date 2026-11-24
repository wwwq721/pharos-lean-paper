"""Write portable Windows paths and a generic MCP example, without credentials."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import tempfile


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def configure(
    root: Path, *, data_root: Path, output_root: Path, runtime_root: Path,
    lean_project: Path, lean_bin: Path | None = None,
) -> dict:
    """Update paths while preserving an existing explicit model API selection.

    This function never reads login files, writes OPERATOR.md, launches a model,
    or starts research. Runtime state is separate from the venv.
    """
    root = Path(root).resolve()
    location = root / "config" / "pharos.json"
    settings = json.loads(location.read_text(encoding="utf-8-sig")) if location.is_file() else {}
    if not isinstance(settings, dict):
        raise ValueError("Existing config/pharos.json must be an object")
    settings.pop("projects_root", None)
    settings.update({
        "data_root": str(Path(data_root).resolve()),
        "output_root": str(Path(output_root).resolve()),
        "runtime_root": str(Path(runtime_root).resolve()),
        "lean_project": str(Path(lean_project).resolve()),
        "lean_environment": {
            "PHAROS_LEAN_TOOLCHAIN_BIN": str(Path(lean_bin).resolve()) if lean_bin else "",
            "PHAROS_LEAN_RUNNER": "cached",
            "PHAROS_LEAN_MAX_TIMEOUT": 180,
        },
    })
    settings.setdefault("default_executor", "host_agent")
    settings.setdefault("review_executor", "host_agent")
    settings.setdefault("model_api", {
        "protocol": "openai_responses", "base_url": "https://api.openai.com/v1",
        "api_key_env": "OPENAI_API_KEY", "model": None,
    })
    _write_json(location, settings)
    example = {
        "mcpServers": {"pharos": {
            "command": str(root / "runtime" / "venv" / "Scripts" / "python.exe"),
            "args": ["-m", "pharos.gateway"], "cwd": str(root),
            "env": {"PHAROS_API_URL": "http://127.0.0.1:8765", "PHAROS_ROLE": "researcher"},
        }},
    }
    _write_json(root / "config" / "mcp.json.example", example)
    runtime = Path(settings["runtime_root"])
    (runtime / "api" / "logs").mkdir(parents=True, exist_ok=True)
    (runtime / "tmp").mkdir(parents=True, exist_ok=True)
    return {"installed_root": str(root), "config": str(location),
            "mcp_example": str(root / "config" / "mcp.json.example"), "runtime_root": str(runtime)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Configure local Pharos paths; no login or model startup")
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--runtime-root", required=True, type=Path)
    parser.add_argument("--lean-project", required=True, type=Path)
    parser.add_argument("--lean-bin", type=Path,
                        help="Optional explicit compiler override; normally use each environment's lean-toolchain")
    args = parser.parse_args(argv)
    try:
        result = configure(Path(__file__).resolve().parents[1], **vars(args))
    except (OSError, ValueError):
        parser.error("Cannot write configuration; check paths and the existing JSON object")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

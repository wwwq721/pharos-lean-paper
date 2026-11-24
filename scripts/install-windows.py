"""Offline Windows installation/upgrade of the tested checkout, without models."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile


# These are program resources. Declared research paths are checked separately
# before replacing anything; runtime/ is deliberately absent from this manifest.
MANAGED_TREES = ("pharos", "scripts", "docs", ".agents", "agents")
MANAGED_FILES = ("skill.md", "modify.md", "AGENTS.md", "OPERATOR.md", "README.md", "LICENSE", "pyproject.toml", "requirements-windows.lock", "modules.json")
REQUIRED_IMPORTS = "import fastapi, uvicorn, pydantic, mcp, markdown_it, mdit_py_plugins, setuptools"


def _overlap(left: Path, right: Path) -> bool:
    return left == right or left.is_relative_to(right) or right.is_relative_to(left)


def _check_tree(path: Path, root: Path) -> None:
    """Reject links/junctions before archiving, replacing, or deleting a tree."""
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise ValueError("Managed files must not contain links or junctions")
    if not path.resolve().is_relative_to(root):
        raise ValueError("A managed path escapes the installation")
    for current, directories, files in os.walk(path, followlinks=False):
        for item in [Path(current), *(Path(current) / n for n in directories + files)]:
            if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
                raise ValueError("Managed files must not contain links or junctions")


def _existing_data_paths(target: Path) -> list[Path]:
    result = []
    config = target / "config" / "pharos.json"
    if config.is_file():
        data = json.loads(config.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("Existing JSON configuration must be an object")
        result += [Path(data[k]).resolve() for k in ("data_root", "projects_root", "output_root", "runtime_root") if data.get(k)]
    # Migration reads only declared data paths, never the referenced login files.
    legacy = target / "config" / "pharos.env"
    if legacy.is_file():
        for line in legacy.read_text(encoding="utf-8-sig").splitlines():
            match = re.fullmatch(r'\s*(PHAROS_AGENTS_ROOT|PHAROS_OUTPUT_ROOT|PHAROS_RUNTIME)\s*=\s*"?(.*?)"?\s*', line)
            if match and match[2]:
                result.append(Path(match[2]).resolve())
    return result


def validate_layout(source: Path, target: Path, data_paths: list[Path], backup: Path | None) -> None:
    if _overlap(source, target):
        raise ValueError("Source and target must be separate directories, neither containing the other")
    managed = [target / name for name in (*MANAGED_TREES, *MANAGED_FILES, "config")]
    for path in managed:
        for protected in data_paths:
            if _overlap(path.resolve(), protected.resolve()):
                raise ValueError("Research/output/runtime paths overlap managed program files")
        if path.exists():
            _check_tree(path, target)
    if backup is not None:
        if backup.exists() or backup.suffix.lower() != ".zip":
            raise ValueError("Choose a new .zip backup path")
        if any(backup.is_relative_to(path) for path in managed) or backup.is_relative_to(source):
            raise ValueError("The backup must be outside the source and managed target trees")


def backup_program(target: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(destination, "x", compression=ZIP_DEFLATED) as archive:
        for name in (*MANAGED_TREES, *MANAGED_FILES, "config"):
            path = target / name
            if not path.exists():
                continue
            _check_tree(path, target)
            entries = sorted(path.rglob("*")) if path.is_dir() else [path]
            for item in entries:
                if item.is_file() and "__pycache__" not in item.parts:
                    archive.write(item, item.relative_to(target).as_posix())


def deploy_program(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    ignored = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", "*.egg-info", ".publish.lock")
    for name in MANAGED_TREES:
        origin, destination = source / name, target / name
        if destination.exists():
            _check_tree(destination, target)
            shutil.rmtree(destination)
        if origin.is_dir():
            _check_tree(origin, source)
            shutil.copytree(origin, destination, ignore=ignored)
    for name in MANAGED_FILES:
        origin, destination = source / name, target / name
        if origin.is_file():
            shutil.copy2(origin, destination)
    config = target / "config"
    config.mkdir(exist_ok=True)
    # Preserve local JSON/model choices; configure updates only selected paths.
    for origin in (source / "config").glob("*"):
        if origin.is_file() and origin.name != "pharos.json" and not origin.name.endswith(".env"):
            shutil.copy2(origin, config / origin.name)


def _run(command, target: Path, *, probe: bool = False) -> None:
    environment = os.environ.copy()
    environment.update(PYTHONUTF8="1", PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_CACHE_DIR="1")
    try:
        subprocess.run([str(x) for x in command], cwd=target, env=environment, check=True,
                       capture_output=probe, text=True)
    except (OSError, subprocess.CalledProcessError):
        raise RuntimeError("Offline environment preparation failed. If the venv base Python moved, rebuild the venv with a working Python; do not copy credentials.") from None


def install(
    source: Path, target: Path, *, data_root: Path, output_root: Path, runtime_root: Path,
    lean_project: Path, lean_bin: Path | None = None, upgrade: bool = False, backup_zip: Path | None = None,
) -> dict:
    source, target = Path(source).resolve(), Path(target).resolve()
    backup = Path(backup_zip).resolve() if backup_zip is not None else None
    if upgrade and ((target / ".pharos-modules").exists() or (source / "modules.json").is_file()):
        raise ValueError("Use scripts/manage-modules.py audit/bootstrap/plan/apply for module releases")
    if target.exists() and not upgrade:
        raise ValueError("Target exists; use --upgrade with a new --backup-zip after stopping the service")
    if upgrade and (not target.is_dir() or backup is None):
        raise ValueError("An upgrade requires an existing target and --backup-zip")
    if upgrade and not (target / "pharos").is_dir():
        raise ValueError("The upgrade target is not a Pharos installation")
    data_paths = [Path(p).resolve() for p in (data_root, output_root, runtime_root)]
    data_paths += _existing_data_paths(target)
    validate_layout(source, target, data_paths + [target / "runtime"], backup)
    for runtime in [Path(runtime_root), *(_existing_data_paths(target))]:
        if (runtime / "api" / "service.json").exists():
            raise ValueError("Stop the recorded API service before upgrading; installation never kills processes")
    python = target / "runtime" / "venv" / "Scripts" / "python.exe"
    wheels = source / "runtime" / "wheels"
    existing_environment = python.is_file()
    if existing_environment:
        _run([python, "-c", "import sys; assert sys.version_info >= (3, 10)"], target, probe=True)
    elif not list(wheels.glob("*.whl")):
        raise ValueError("No working target venv or offline wheels are available; downloads are disabled")
    required = ("pharos/api.py", "pyproject.toml", "scripts/configure-windows.py",
                "scripts/start-service.ps1", "scripts/stop-service.ps1")
    if any(not (source / name).is_file() for name in required):
        raise ValueError("The source checkout is incomplete; program files were not changed")
    if not re.search(r'(?m)^pharos-serve\s*=\s*[\"\']pharos\.api:main[\"\']',
                     (source / "pyproject.toml").read_text(encoding="utf-8")):
        raise ValueError("Source metadata must register pharos-serve, not a retired CLI")
    for name in MANAGED_TREES:
        if (source / name).exists():
            _check_tree(source / name, source)
    if upgrade:
        backup_program(target, backup)
    deploy_program(source, target)
    if not existing_environment:
        _run([sys.executable, "-m", "venv", python.parents[1]], target)
    try:
        _run([python, "-c", REQUIRED_IMPORTS], target, probe=True)
    except RuntimeError:
        if not list(wheels.glob("*.whl")):
            raise RuntimeError("Required dependencies are missing and no offline wheels are staged") from None
        _run([python, "-m", "pip", "install", "--no-index", "--find-links", wheels,
              "-r", target / "requirements-windows.lock"], target)
    _run([python, "-m", "pip", "install", "--no-index", "--no-deps", "--no-build-isolation", "-e", target], target)
    scripts = python.parent
    for name in ("pharos.exe", "pharos-script.py", "pharos", "codex.exe", "codex-script.py", "codex"):
        retired = scripts / name
        if retired.resolve().parent != scripts.resolve():
            raise ValueError("A retired entry point escapes the venv scripts directory")
        retired.unlink(missing_ok=True)
    if not (scripts / "pharos-serve.exe").is_file():
        raise RuntimeError("Editable metadata did not register pharos-serve; inspect the backup before retrying")
    location = target / "scripts" / "configure-windows.py"
    specification = importlib.util.spec_from_file_location("pharos_windows_configuration", location)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    configured = module.configure(target, data_root=data_root, output_root=output_root,
                                  runtime_root=runtime_root, lean_project=lean_project, lean_bin=lean_bin)
    return {"installed": str(target), "python": str(python), "backup": str(backup) if backup else None,
            "config": configured["config"], "runtime_preserved": existing_environment,
            "operator_backed_up": upgrade, "models_started": False}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install or upgrade the tested Pharos checkout offline")
    for name in ("target", "data-root", "output-root", "runtime-root", "lean-project"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--lean-bin", type=Path)
    parser.add_argument("--upgrade", action="store_true")
    parser.add_argument("--backup-zip", type=Path)
    args = vars(parser.parse_args(argv))
    try:
        result = install(Path(__file__).resolve().parents[1], **args)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

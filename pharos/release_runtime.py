"""Bind a program process to its installed release before importing business code."""
from __future__ import annotations

import atexit
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from types import ModuleType


ROOT = Path(__file__).resolve().parents[1]
GUIDES = {'use': 'skill.md', 'modify': 'modify.md'}
_STATE = None
_SPECS = None
_LEASE = None
_SOURCE_RELEASE = None


def _manager(path, expected):
    module = ModuleType("pharos_offline_module_manager")
    module.__file__ = str(path)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise RuntimeError("The installed module manager differs from its registered version")
    exec(compile(data, str(path), "exec"), module.__dict__)
    return module


def bind_installation():
    global _STATE, _LEASE
    control = ROOT / ".pharos-modules"
    if not control.exists() or getattr(sys, "_pharos_readonly_release_probe", False):
        return
    expected = json.loads((control / "state.json").read_bytes())["manager"]
    manager = _manager(control / "manage-modules.py", expected)
    active, selected = manager.active_manager(control, expected)
    if selected != expected:
        manager = _manager(active, selected)
    lease = manager.lock(manager.inside(control, "program.lock"), shared=True)
    lease.__enter__()
    try:
        # Keep the registry and file inventory consistent with a live guides update.
        with manager.lock(manager.inside(control, "writer.lock"), shared=True):
            _STATE = manager.clean_state(ROOT)
    except BaseException:
        lease.__exit__(None, None, None)
        raise
    _LEASE = lease
    atexit.register(lease.__exit__, None, None, None)


def module_specs():
    """Return registered contracts for this process, or the checkout manifest."""
    global _SPECS
    if _SPECS is None:
        if getattr(sys, "_pharos_readonly_release_probe", False):
            _SPECS = sys._pharos_release_probe_specs
        elif _STATE is not None:
            _SPECS = {n: m["spec"] for n, m in _STATE["modules"].items() if m["known"]}
        else:
            path = ROOT / "modules.json"
            _SPECS = json.loads(path.read_text(encoding="utf-8"))["modules"] if path.is_file() else {}
    return deepcopy(_SPECS)


def startup_release():
    """Versions verified for this process and which Python modules it imported."""
    global _SOURCE_RELEASE
    if _STATE is not None:
        state = _STATE
        mode = "managed"
    else:
        if _SOURCE_RELEASE is None:
            entries = {}
            for name, spec in module_specs().items():
                files = {}
                for relative in spec["files"]:
                    path = ROOT / relative
                    if path.is_file():
                        files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
                known = len(files) == len(spec["files"])
                raw = json.dumps({"spec": spec, "files": files, "known": known}, ensure_ascii=False,
                                 separators=(",", ":"), sort_keys=True) + "\n"
                entries[name] = {"files": files, "known": known,
                                 "version": hashlib.sha256(raw.encode("utf-8")).hexdigest()}
            _SOURCE_RELEASE = {"head": None, "modules": entries}
        state = _SOURCE_RELEASE
        mode = "checkout" if state["modules"] else "unmanaged"
    owned = {p: n for n, m in state["modules"].items() for p in m["files"]}
    imported = {}
    for name, module in tuple(sys.modules.items()):
        if name != "pharos" and not name.startswith("pharos."):
            continue
        filename = getattr(module, "__file__", None)
        if filename:
            path = Path(filename).resolve()
            if path.is_relative_to(ROOT):
                relative = path.relative_to(ROOT).as_posix()
                if relative in owned:
                    imported[name] = relative
    return {"mode": mode, "head": state["head"], "program_root": str(ROOT),
            "modules": {n: {"version": m["version"], "known": m["known"]}
                        for n, m in state["modules"].items()},
            "imported_python": imported, "guides": list(GUIDES.values())}

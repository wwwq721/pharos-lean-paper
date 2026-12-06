"""Small cross-platform process and file-lock helpers used by Pharos."""

from __future__ import annotations

import contextlib
import os
import subprocess
import time
from pathlib import Path
from typing import Iterator

_PROCESS_TREE_JOB_HANDLE = None


def process_popen_kwargs() -> dict:
    """Return Popen options that detach a child into a manageable process group."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def process_is_alive(pid: int | None) -> bool:
    """Check a PID without relying on Unix ``kill(pid, 0)`` semantics."""
    if not pid or pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            # Permission denied means the process exists but belongs to another user.
            return True
        try:
            # os.kill(pid, 0) also succeeds for a zombie on Linux.
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            return state != "Z"
        except (OSError, IndexError):
            return True
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(handle, 0) == 0x00000102  # WAIT_TIMEOUT
    finally:
        kernel32.CloseHandle(handle)


def terminate_process_tree(pid: int | None, grace: float = 5.0) -> bool:
    """Stop a process and descendants; return whether the root was initially live.

    Windows has no standard-library Job Object integration here. After an
    optional console break, a Toolhelp snapshot is terminated leaf-first and
    ``taskkill /T /F`` catches children visible in its tree walk. This is best
    effort across late-spawning orphans; POSIX process groups provide stronger
    tree membership semantics and receive TERM followed by KILL.
    """
    if not pid or pid <= 0:
        return False
    assert pid is not None
    if os.name == "nt":
        root_alive = process_is_alive(pid)
        if grace > 0:
            # CREATE_NEW_PROCESS_GROUP makes CTRL_BREAK_EVENT target this
            # detached tree when a shared console is available.
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GenerateConsoleCtrlEvent(1, pid)  # CTRL_BREAK_EVENT
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline and process_is_alive(pid):
                time.sleep(min(0.1, deadline - time.monotonic()))
        # Snapshot descendants first and terminate deepest processes before
        # their parent, then use taskkill's tree walk to catch late children.
        descendants = _windows_descendants(pid)
        for child_pid in reversed(descendants):
            _windows_terminate(child_pid)
        if root_alive:
            _windows_terminate(pid)
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        return root_alive or bool(descendants)
    try:
        os.killpg(pid, 15)
    except ProcessLookupError:
        return False
    except PermissionError:
        try:
            os.kill(pid, 15)
        except (ProcessLookupError, PermissionError):
            return False
    deadline = time.monotonic() + max(0, grace)
    while time.monotonic() < deadline:
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(min(0.1, max(0, deadline - time.monotonic())))
    try:
        os.killpg(pid, 9)
    except ProcessLookupError:
        pass
    return True


def process_is_descendant(root_pid: int | None, candidate_pid: int | None) -> bool:
    """Whether a live PID is the root or a descendant in the current snapshot.

    On Windows this handles venv launcher PIDs by checking the live process tree.
    On Linux it follows PPIDs through ``/proc``. Other POSIX systems only support
    the exact root PID.
    """
    if not root_pid or not candidate_pid:
        return False
    if root_pid == candidate_pid:
        return process_is_alive(candidate_pid)
    if os.name == "nt":
        return candidate_pid in _windows_descendants(root_pid)
    if os.name == "posix" and Path("/proc").is_dir():
        current = candidate_pid
        seen = set()
        while current > 1 and current not in seen:
            if current == root_pid:
                return True
            seen.add(current)
            try:
                fields = Path(f"/proc/{current}/stat").read_text().rsplit(")", 1)[1].split()
                current = int(fields[1])  # PPID follows process state.
            except (OSError, IndexError, ValueError):
                return False
        return False
    return False


def enable_process_tree_guard() -> bool:
    """Put this process in a kill-on-close Windows Job Object.

    Descendants inherit job membership, so they are terminated if this process
    exits unexpectedly. Keep the returned native handle alive for the process
    lifetime. Returns False on non-Windows; raises OSError if Windows refuses
    assignment (for example, due to restrictive parent Job Object policy).
    """
    global _PROCESS_TREE_JOB_HANDLE
    if os.name != "nt":
        return False
    if _PROCESS_TREE_JOB_HANDLE:
        return True
    import ctypes
    from ctypes import wintypes

    class BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    api.CreateJobObjectW.restype = wintypes.HANDLE
    api.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    api.SetInformationJobObject.restype = wintypes.BOOL
    api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    api.AssignProcessToJobObject.restype = wintypes.BOOL
    api.GetCurrentProcess.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]

    job = api.CreateJobObjectW(None, None)
    if not job:
        raise OSError(ctypes.get_last_error(), "CreateJobObject failed")
    info = EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    try:
        if not api.SetInformationJobObject(
                job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")
        if not api.AssignProcessToJobObject(job, api.GetCurrentProcess()):
            raise OSError(ctypes.get_last_error(),
                          "AssignProcessToJobObject failed (host may restrict nested jobs)")
    except BaseException:
        api.CloseHandle(job)
        raise
    _PROCESS_TREE_JOB_HANDLE = job
    return True


# Backward-compatible spelling for early callers.
install_process_tree_guard = enable_process_tree_guard


def _windows_descendants(root_pid: int) -> list[int]:
    """Return a parent-before-child list from a Toolhelp process snapshot."""
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == wintypes.HANDLE(-1).value:
        return []
    parents: dict[int, int] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    children: dict[int, list[int]] = {}
    for child, parent in parents.items():
        children.setdefault(parent, []).append(child)
    ordered: list[int] = []

    def visit(parent: int) -> None:
        for child in children.get(parent, []):
            ordered.append(child)
            visit(child)

    visit(root_pid)
    return ordered


def _windows_terminate(pid: int) -> None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x0001 | 0x00100000, False, pid)  # TERMINATE | SYNCHRONIZE
    if not handle:
        return
    try:
        kernel32.TerminateProcess(handle, 1)
        kernel32.WaitForSingleObject(handle, 5000)
    finally:
        kernel32.CloseHandle(handle)


@contextlib.contextmanager
def file_lock(path: Path | str, *, blocking: bool = True, deadline: float | None = None) -> Iterator[bool]:
    """Lock one byte. Yield False if nonblocking or bounded acquisition fails."""
    if deadline is not None:
        while True:
            with file_lock(path, blocking=False) as acquired:
                if acquired:
                    yield True
                    return
            remaining = deadline - time.monotonic()
            if not blocking or remaining <= 0:
                yield False
                return
            time.sleep(min(0.01, remaining))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as fh:
        if os.name == "nt":
            import msvcrt
            # Windows can lock a byte range beyond EOF. Writing a sentinel
            # before acquiring the lock races another process locking that
            # still-empty file and can itself fail with PermissionError.
            mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), mode, 1)
                    acquired = True
                    break
                except OSError:
                    if not blocking:
                        acquired = False
                        break
                    time.sleep(0.05)
            try:
                yield acquired
            finally:
                if acquired:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
            try:
                fcntl.flock(fh.fileno(), flags)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

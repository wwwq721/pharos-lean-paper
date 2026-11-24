"""Cross-platform process and lock helpers (safe local Python children only)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import unittest
from unittest import mock
from types import SimpleNamespace

import pharos.platform as platform_module

from pharos.platform import (
    _windows_descendants, enable_process_tree_guard, file_lock,
    process_is_alive, process_is_descendant, process_popen_kwargs,
    terminate_process_tree,
)


def _wait_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not process_is_alive(pid):
            return True
        time.sleep(0.05)
    return not process_is_alive(pid)


class PlatformTests(unittest.TestCase):
    def test_posix_process_probe_distinguishes_zombie_from_live_process(self):
        for state, expected in (("Z", False), ("S", True)):
            with self.subTest(state=state), mock.patch.object(
                platform_module, "os", SimpleNamespace(name="posix", kill=mock.Mock()),
            ), mock.patch.object(platform_module, "Path") as path:
                path.return_value.read_text.return_value = f"123 (worker name) {state} 1 0"
                self.assertEqual(process_is_alive(123), expected)

    def test_tree_termination_repeated_stop_and_chinese_path(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp) / "中文路径"
            work.mkdir()
            child_pid_file = work / "child.pid"
            script = work / "parent.py"
            script.write_text(
                "import subprocess,sys,time,pathlib\n"
                "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\n"
                "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
                "time.sleep(60)\n", encoding="utf-8")
            parent = subprocess.Popen([sys.executable, str(script), str(child_pid_file)],
                                      cwd=work, **process_popen_kwargs())
            try:
                deadline = time.monotonic() + 5
                while not child_pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(child_pid_file.exists())
                child_pid = int(child_pid_file.read_text())
                self.assertTrue(process_is_alive(parent.pid))
                self.assertTrue(process_is_alive(child_pid))
                self.assertTrue(process_is_descendant(parent.pid, child_pid))

                with self.assertRaises(subprocess.TimeoutExpired):
                    parent.wait(timeout=0.1)
                self.assertTrue(terminate_process_tree(parent.pid, grace=0))
                try:
                    parent.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    parent.kill()
                    parent.wait(timeout=5)
                self.assertTrue(_wait_dead(parent.pid))
                self.assertTrue(_wait_dead(child_pid))
                self.assertFalse(terminate_process_tree(parent.pid, grace=0))
            finally:
                if parent.poll() is None:
                    terminate_process_tree(parent.pid, grace=0)
                    try:
                        parent.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        parent.kill()
                        parent.wait()

    def test_tree_cleanup_when_parent_exits_first(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp) / "worker"
            work.mkdir()
            child_pid_file = work / "child.pid"
            script = work / "parent_exits.py"
            python_exe = getattr(sys, "_base_executable", sys.executable)
            script.write_text(
                "import os,subprocess,sys,pathlib\n"
                "pathlib.Path(sys.argv[2]).write_text(str(os.getpid()))\n"
                "child=subprocess.Popen([sys.argv[3],'-c','import time; time.sleep(60)'])\n"
                "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n", encoding="utf-8")
            parent_pid_file = work / "actual_parent.pid"
            parent = subprocess.Popen([python_exe, str(script), str(child_pid_file),
                                       str(parent_pid_file), python_exe],
                                      cwd=work, **process_popen_kwargs())
            self.assertEqual(parent.wait(timeout=5), 0)
            child_pid = int(child_pid_file.read_text())
            actual_parent_pid = int(parent_pid_file.read_text())
            self.assertEqual(parent.pid, actual_parent_pid)
            self.assertTrue(process_is_alive(child_pid))
            stopped = terminate_process_tree(parent.pid, grace=0)
            self.assertTrue(stopped, msg=(f"root={parent.pid}, actual_parent={actual_parent_pid}, "
                                         f"child={child_pid}, descendants="
                                         f"{_windows_descendants(parent.pid) if os.name == 'nt' else []}"))
            self.assertTrue(_wait_dead(child_pid))

    def test_job_guard_kills_venv_descendant_on_parent_exit(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp) / "guard"
            work.mkdir()
            child_pid_file = work / "child.pid"
            script = work / "guarded_parent.py"
            script.write_text(
                "import subprocess,sys,pathlib\n"
                "from pharos.platform import enable_process_tree_guard\n"
                "enable_process_tree_guard()\n"
                "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\n"
                "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n", encoding="utf-8")
            child_pid = None
            env = os.environ.copy()
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2]) + os.pathsep + env.get("PYTHONPATH", "")
            parent = subprocess.Popen([sys.executable, str(script), str(child_pid_file)],
                                      cwd=work, env=env, **process_popen_kwargs())
            try:
                self.assertEqual(parent.wait(timeout=5), 0)
                child_pid = int(child_pid_file.read_text())
                self.assertTrue(_wait_dead(child_pid))
            finally:
                if child_pid and process_is_alive(child_pid):
                    terminate_process_tree(child_pid, grace=0)

    def test_file_lock_nonblocking_is_exclusive(self):
        with tempfile.TemporaryDirectory() as temp:
            lock = Path(temp) / "锁.pid.lock"
            with file_lock(lock, blocking=False) as first:
                self.assertTrue(first)
                with file_lock(lock, blocking=False) as second:
                    self.assertFalse(second)
            with file_lock(lock, blocking=False) as after_release:
                self.assertTrue(after_release)

    @unittest.skipUnless(os.name == 'nt', 'Windows byte-range lock race')
    def test_empty_file_locked_by_another_handle_does_not_need_a_sentinel_write(self):
        import msvcrt
        with tempfile.TemporaryDirectory() as temp:
            lock = Path(temp) / 'empty.lock'
            with lock.open('w+b') as owner:
                msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
                try:
                    with file_lock(lock, blocking=False) as acquired:
                        self.assertFalse(acquired)
                    self.assertEqual(lock.stat().st_size, 0)
                finally:
                    owner.seek(0)
                    msvcrt.locking(owner.fileno(), msvcrt.LK_UNLCK, 1)
            with file_lock(lock, blocking=False) as acquired:
                self.assertTrue(acquired)

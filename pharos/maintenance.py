"""Cross-process admission for the public service, outside its swappable data root."""
from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
from threading import Lock


class MaintenanceActive(RuntimeError):
    pass


def linked_root(path):
    import stat
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


class _Admission:
    """A foreground call and its local worker can share one OS lease."""
    def __init__(self, lease):
        self.lease = lease
        self.users = 1
        self.lock = Lock()

    def retain(self):
        with self.lock:
            self.users += 1
        return self.release

    def release(self):
        with self.lock:
            self.users -= 1
            if not self.users:
                self.lease.__exit__(None, None, None)


class DataAccess:
    def __init__(self, root):
        self.root = Path(root).absolute()
        self.control = self.root.parent / ('.' + self.root.name + '.pharos-publication')
        self.marker = self.control / 'transaction.json'
        self.current = ContextVar('pharos_data_admission')

    def paused(self):
        try:
            self.marker.stat()
        except FileNotFoundError:
            pass
        else:
            return True
        # A foreign reparse point at the configured data name must not select
        # another storage tree, even if the publisher has not started.
        return linked_root(self.root)

    @contextmanager
    def lock(self, name, *, exclusive, blocking):
        self.control.mkdir(exist_ok=True, parents=True)
        with (self.control / name).open('a+b') as stream:
            if os.name == 'nt':
                import msvcrt
                import pywintypes
                import win32file
                flags = (2 if exclusive else 0) | (0 if blocking else 1)
                handle = msvcrt.get_osfhandle(stream.fileno())
                offset = pywintypes.OVERLAPPED()
                try:
                    win32file.LockFileEx(handle, flags, 0, 1, offset)
                except pywintypes.error as exc:
                    if exc.winerror != 33:
                        raise
                    raise MaintenanceActive('Pharos data maintenance is in progress') from exc
                try:
                    yield
                finally:
                    win32file.UnlockFileEx(handle, 0, 1, offset)
            else:
                import fcntl
                flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
                try:
                    fcntl.flock(stream, flags | (0 if blocking else fcntl.LOCK_NB))
                except BlockingIOError as exc:
                    raise MaintenanceActive('Pharos data maintenance is in progress') from exc
                yield

    request_lock = 'access.lock'

    @contextmanager
    def request(self):
        if self.paused():
            raise MaintenanceActive('Pharos data maintenance is in progress')
        lease = self.lock(self.request_lock, exclusive=False, blocking=False)
        lease.__enter__()
        admission = _Admission(lease)
        token = self.current.set(admission)
        try:
            if self.paused():
                raise MaintenanceActive('Pharos data maintenance is in progress')
            yield
        finally:
            self.current.reset(token)
            admission.release()

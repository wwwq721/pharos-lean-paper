"""NTFS directory membership and file-content protection for data publication.

This module is loaded only by a Windows publisher. ACL changes affect existing
directories themselves; ordinary files, hard links and external packages keep
their ACLs. A durable per-directory record precedes every temporary change.
"""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3

import pywintypes
import win32con as con
import win32file as fs
import win32security as sec


def identity(path):
    info = Path(path).lstat()
    if info.st_file_attributes & 0x400 or not info.st_file_attributes & 0x10:
        raise ValueError('A real directory is required: ' + str(path))
    if not info.st_ino:
        raise ValueError('The volume supplies no stable directory identity')
    return [info.st_dev, info.st_ino]


def local_volume(path):
    import ctypes as c
    from ctypes import wintypes as w
    import win32api
    volume = c.create_unicode_buffer(32768)
    resolve = c.WinDLL('kernel32', use_last_error=True).GetVolumePathNameW
    resolve.argtypes = [w.LPCWSTR, w.LPWSTR, w.DWORD]
    resolve.restype = w.BOOL
    if not resolve(str(path), volume, len(volume)):
        raise c.WinError(c.get_last_error())
    if fs.GetDriveType(volume.value) != 3 or win32api.GetVolumeInformation(volume.value)[-1].upper() != 'NTFS':
        raise ValueError('Formal publication requires a local fixed NTFS volume')
    return volume.value


def move_directory(source, destination, expected):
    """Rename the bound directory on the same volume, never replace a name."""
    import ctypes as c
    from ctypes import wintypes as w
    destination = Path(destination)
    if destination.parent.resolve(strict=True) != destination.parent or os.path.lexists(destination):
        raise ValueError('The destination must be an unused name under a real directory')
    handle = _open(source, con.GENERIC_READ | con.DELETE, con.FILE_SHARE_READ)
    try:
        if identity(source) != expected:
            raise ValueError('Directory identity changed before move')
        value = str(destination)
        if value.startswith(chr(92) * 2):
            raise ValueError('Data publication requires a local Windows volume')
        name = chr(92) * 2 + '?' + chr(92) + value
        size = len(name.encode('utf-16-le'))
        class Rename(c.Structure):
            _fields_ = [('flags', w.DWORD), ('root', w.HANDLE), ('length', w.DWORD),
                        ('name', w.WCHAR * (size // 2 + 1))]
        info = Rename(flags=0, root=None, length=size, name=name)
        rename = c.WinDLL('kernel32', use_last_error=True).SetFileInformationByHandle
        rename.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
        rename.restype = w.BOOL
        if not rename(int(handle), 22, c.byref(info), c.sizeof(info)):
            raise c.WinError(c.get_last_error())
        if identity(destination) != expected:
            raise ValueError('New pathname does not identify the original directory')
    finally:
        handle.Close()


def _open(path, access, share):
    try:
        return fs.CreateFile(str(path), access, share, None, con.OPEN_EXISTING,
                             0x02000000 | 0x00200000, None)
    except pywintypes.error as exc:
        import ctypes
        raise ctypes.WinError(exc.winerror) from exc


@contextmanager
def pin_names(*paths):
    """Keep the inspected root names bound while a maintenance marker is retired."""
    with ExitStack() as stack:
        for path in paths:
            handle = _open(path, con.GENERIC_READ, con.FILE_SHARE_READ)
            stack.callback(handle.Close)
            identity(path)
        yield


@contextmanager
def _security_handle(path):
    handle = _open(path, con.GENERIC_READ | con.WRITE_DAC, con.FILE_SHARE_READ)
    try:
        yield handle
    finally:
        handle.Close()


def _dacl(path):
    descriptor = sec.GetFileSecurity(str(path), sec.DACL_SECURITY_INFORMATION)
    return sec.ConvertSecurityDescriptorToStringSecurityDescriptor(
        descriptor, 1, sec.DACL_SECURITY_INFORMATION)


def _set_dacl(path, text):
    # NTFS consumes the auto-inherit request bit during SetFileSecurity.
    # Without it an already auto-inherited DACL loses AI on writeback. Add
    # AR to the submitted control flags only; the journal and exact readback
    # continue to use the original, persisted descriptor.
    flags = re.match(r'^D:(?:P|AI|AR)*', text)
    if flags and 'AI' in flags[0] and 'AR' not in flags[0]:
        text = flags[0].replace('AI', 'ARAI') + text[flags.end():]
    descriptor = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(text, 1)
    # The caller pins this exact directory. SetFileSecurity edits its DACL
    # without propagating the parent's existing ACEs to children.
    sec.SetFileSecurity(str(path), sec.DACL_SECURITY_INFORMATION, descriptor)


class TreeBarrier:
    def __init__(self, journal):
        self.path = Path(journal)

    def status(self):
        """Read legacy recovery obligations without creating a DB or asking WRITE_DAC."""
        if not self.path.exists():
            return {'rows': 0, 'original': 0, 'frozen': 0, 'unresolved': []}
        result = {'rows': 0, 'original': 0, 'frozen': 0, 'unresolved': []}
        with sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True) as db:
            rows = db.execute('SELECT * FROM dirs').fetchall()
        result['rows'] = len(rows)
        for path, inode, original, frozen in rows:
            try:
                if json.dumps(identity(path)) != inode:
                    raise ValueError('Directory identity changed')
                current = _dacl(path)
                if current == original:
                    result['original'] += 1
                elif current == frozen:
                    result['frozen'] += 1
                    result['unresolved'].append({'path':path, 'reason':'legacy frozen ACL needs restoration'})
                else:
                    result['unresolved'].append({'path':path, 'reason':'independently changed ACL'})
            except (OSError, ValueError) as exc:
                result['unresolved'].append({'path':path, 'reason':str(exc)})
        return result

    @contextmanager
    def database(self):
        db = sqlite3.connect(self.path)
        try:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('CREATE TABLE IF NOT EXISTS dirs(path TEXT PRIMARY KEY, identity TEXT, original TEXT, frozen TEXT)')
            yield db
        finally:
            db.close()

    def restore(self):
        # Recovery also runs after a process death. Never write an ACL to an
        # unknown replacement object or overwrite an unrelated permission edit.
        with self.database() as db:
            for path, inode, original, frozen in db.execute('SELECT * FROM dirs ORDER BY length(path) DESC').fetchall():
                # An already restored entry is a read-only verification. Its
                # owner need not grant WRITE_DAC merely to retire a journal row.
                handle = _open(path, con.READ_CONTROL, con.FILE_SHARE_READ)
                try:
                    if json.dumps(identity(path)) != inode:
                        raise ValueError('Directory identity changed during ACL restoration: ' + path)
                    current = _dacl(path)
                    if current not in (original, frozen):
                        raise ValueError('Directory permissions changed independently: ' + path)
                finally:
                    handle.Close()
                if current != original:
                    with _security_handle(path):
                        if json.dumps(identity(path)) != inode or _dacl(path) != frozen:
                            raise ValueError('Directory changed before ACL restoration: ' + path)
                        _set_dacl(path, original)
                        if _dacl(path) != original:
                            raise ValueError('Directory permissions changed independently: ' + path)
                with db:
                    db.execute('DELETE FROM dirs WHERE path=?', (path,))

    @staticmethod
    def _freeze_dir(path, db):
        original = _dacl(path)
        prefix = re.match(r'^D:(?:P|AI|AR)*', original)
        if not prefix or 'NO_ACCESS_CONTROL' in original:
            raise ValueError('Cannot preserve this directory ACL: ' + str(path))
        new_text = original[:prefix.end()] + '(D;;0x46;;;WD)' + original[prefix.end():]
        descriptor = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(new_text, 1)
        frozen = sec.ConvertSecurityDescriptorToStringSecurityDescriptor(descriptor, 1, sec.DACL_SECURITY_INFORMATION)
        with db:
            db.execute('INSERT INTO dirs VALUES(?,?,?,?)',
                       (str(path), json.dumps(identity(path)), original, frozen))
        _set_dacl(path, frozen)
        if _dacl(path) != frozen:
            raise ValueError('Could not establish directory write exclusion: ' + str(path))

    @contextmanager
    def hold(self, *roots):
        self.restore()
        try:
            with self.database() as db, ExitStack() as handles:
                pending = list(map(Path, roots))
                while pending:
                    path = pending.pop()
                    attributes = path.lstat().st_file_attributes
                    real_directory = attributes & 0x10 and not attributes & 0x400
                    # OPEN_REPARSE_POINT locks the entry itself. No external
                    # dependency is opened for writing or recursively walked.
                    handle = _open(path, con.GENERIC_READ, con.FILE_SHARE_READ)
                    handles.callback(handle.Close)
                    info = fs.GetFileInformationByHandle(handle)
                    if bool(info[0] & 0x400) != bool(attributes & 0x400):
                        raise ValueError('Directory entry changed during exclusion: ' + str(path))
                    if real_directory:
                        self._freeze_dir(path, db)
                        with os.scandir(path) as children:
                            pending.extend(Path(child.path) for child in children)
                yield
        finally:
            self.restore()

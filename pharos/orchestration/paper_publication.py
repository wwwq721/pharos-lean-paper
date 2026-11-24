"""Native Windows create-only PDF publication, never a pathname overwrite.

The incoming file is complete before its name is published. Windows sharing
rules deny ordinary opens for writing/deleting while the file handle is held.
The handle-based rename is atomic and has replacement disabled. A pre-existing
name (including one created by a racer) is always retained.
"""
from __future__ import annotations
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path


def _api():
    if os.name!='nt':
        raise ValueError('Protected formal PDF publication is implemented for Windows in this release; no untested overwrite fallback is used')
    import ctypes as c
    from ctypes import wintypes as w
    dll=c.WinDLL('kernel32',use_last_error=True)
    dll.CreateFileW.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,c.c_void_p,w.DWORD,w.DWORD,w.HANDLE];dll.CreateFileW.restype=w.HANDLE
    dll.CloseHandle.argtypes=[w.HANDLE];dll.CloseHandle.restype=w.BOOL
    dll.ReadFile.argtypes=[w.HANDLE,c.c_void_p,w.DWORD,c.POINTER(w.DWORD),c.c_void_p];dll.ReadFile.restype=w.BOOL
    dll.SetFilePointerEx.argtypes=[w.HANDLE,c.c_longlong,c.c_void_p,w.DWORD];dll.SetFilePointerEx.restype=w.BOOL
    dll.SetFileInformationByHandle.argtypes=[w.HANDLE,c.c_int,c.c_void_p,w.DWORD];dll.SetFileInformationByHandle.restype=w.BOOL
    dll.FlushFileBuffers.argtypes=[w.HANDLE];dll.FlushFileBuffers.restype=w.BOOL
    class Info(c.Structure):
        _fields_=[('attributes',w.DWORD),('creation',w.FILETIME),('access',w.FILETIME),('modified',w.FILETIME),
                  ('volume',w.DWORD),('size_high',w.DWORD),('size_low',w.DWORD),('links',w.DWORD),('index_high',w.DWORD),('index_low',w.DWORD)]
    dll.GetFileInformationByHandle.argtypes=[w.HANDLE,c.POINTER(Info)];dll.GetFileInformationByHandle.restype=w.BOOL
    return c,w,dll,Info


def _name(path):
    value=str(Path(path).absolute())
    if chr(0) in value: raise ValueError('Invalid PDF pathname')
    slash=chr(92);prefix=slash*2+'?'+slash
    if value.startswith(prefix): return value
    if value.startswith(slash*2): return prefix+'UNC'+slash+value[2:]
    return prefix+value


def _information(api,handle):
    c,w,dll,Info=api;info=Info()
    if not dll.GetFileInformationByHandle(handle,c.byref(info)): raise c.WinError(c.get_last_error())
    if info.attributes & 0x400: raise ValueError('PDF publication does not follow reparse points')
    return info,{'volume_serial':format(info.volume,'08x'),'file_index':format(info.index_high,'08x')+format(info.index_low,'08x')}


def _digest(api,handle):
    c,w,dll,_=api
    if not dll.SetFilePointerEx(handle,0,None,0): raise c.WinError(c.get_last_error())
    result=hashlib.sha256();buffer=c.create_string_buffer(1024*1024);read=w.DWORD()
    while True:
        if not dll.ReadFile(handle,buffer,len(buffer),c.byref(read),None): raise c.WinError(c.get_last_error())
        if not read.value: break
        result.update(buffer.raw[:read.value])
    return result.hexdigest()


@contextmanager
def _handle(path,access,share=1,flags=0x00200000):
    api=_api();c,w,dll,_=api
    handle=dll.CreateFileW(_name(path),access,share,None,3,flags,None)
    if handle==c.c_void_p(-1).value: raise c.WinError(c.get_last_error())
    try: yield api,handle
    finally: dll.CloseHandle(handle)


def pdf_identity(path):
    """Read the actual file object identity, without claiming a write lock."""
    with _handle(path,0x80,share=7) as (api,handle):
        return _information(api,handle)[1]


@contextmanager
def guard_pdf(path,expected_sha256,expected_identity=None):
    """Deny ordinary write/delete opens for the duration of acceptance."""
    with _handle(path,0x80000000) as (api,handle):
        info,identity=_information(api,handle)
        if info.attributes & 0x10: raise ValueError('PDF must be a regular file')
        if expected_identity is not None and identity!=expected_identity:
            raise ValueError('PDF file identity changed')
        if _digest(api,handle)!=expected_sha256: raise ValueError('PDF bytes changed')
        yield identity


@contextmanager
def publish_new_pdf(compiled,target,*,expected_pdf_sha256,expected_identity):
    """Publish exactly this complete file to a fresh name under OS protection.

    This Windows boundary covers ordinary file opens/writes and rename/replace
    APIs while held. Administrative/raw-device interference is outside the API.
    After the context closes, external edits make the build stale at acceptance.
    """
    target=Path(target);compiled=Path(compiled)
    # Protect the destination directory itself from ordinary rename/delete.
    with _handle(target.parent,0x80,share=3,flags=0x02000000|0x00200000) as (parent_api,parent):
        _information(parent_api,parent)
        with _handle(compiled,0x80000000|0x40000000|0x10000) as (api,handle):
            c,w,dll,_=api;info,identity=_information(api,handle)
            if info.attributes & 0x10 or identity!=expected_identity:
                raise ValueError('Incoming PDF file identity changed')
            if _digest(api,handle)!=expected_pdf_sha256:
                raise ValueError('Incoming PDF bytes changed before publication')
            if not dll.FlushFileBuffers(handle): raise c.WinError(c.get_last_error())
            value=_name(target);units=len(value.encode('utf-16-le'))//2
            class Rename(c.Structure):
                _fields_=[('flags',w.DWORD),('root',w.HANDLE),('length',w.DWORD),('name',w.WCHAR*(units+1))]
            rename=Rename();rename.flags=0;rename.root=None;rename.length=units*2;rename.name=value
            # FileRenameInfoEx, flags=0: atomic rename, never replace any name.
            if not dll.SetFileInformationByHandle(handle,22,c.byref(rename),c.sizeof(rename)):
                error=c.get_last_error()
                if error in (80,183) or target.exists() or target.is_symlink():
                    raise ValueError('PDF output appeared at publication; choose a new output path')
                raise c.WinError(error)
            with _handle(target,0x80,share=7) as (verify_api,verify_handle):
                if _information(verify_api,verify_handle)[1]!=identity:
                    raise ValueError('Published PDF identity does not match the guarded file')
            yield {'mode':'windows_native_create_only','file_identity':identity,
                   'scope':'atomic no-replace rename while ordinary write/delete opens are denied; existing paths are never overwritten'}

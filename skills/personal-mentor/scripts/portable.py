"""Platform-specific I/O shared by the standalone Skill commands."""

from contextlib import contextmanager
import os
import stat
import sys


def utf8_stdio():
    """Pipes, including those opened by Codex, must not use a local code page."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace" if stream is sys.stderr else "strict")


def is_link(path):
    """Include Windows junctions, even on Python versions before Path.is_junction."""
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    # The name-surrogate bit distinguishes path redirection from e.g. cloud files.
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0) & 0x20000000)


@contextmanager
def directory_lock(directory, *, write=True, blocking=True):
    """Lock an existing directory without creating files on read-only operations."""
    if os.name == "nt":
        with _windows_mutex(directory, blocking):
            yield
        return

    import fcntl
    fd = os.open(directory, os.O_RDONLY)
    try:
        mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
        fcntl.flock(fd, mode if blocking else mode | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


@contextmanager
def _windows_mutex(directory, blocking):
    """Serialize readers and writers across local Windows sessions."""
    import ctypes
    from ctypes import wintypes
    import hashlib

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.ReleaseMutex.restype = kernel.CloseHandle.restype = wintypes.BOOL

    key = os.path.normcase(str(directory.resolve(strict=True)))
    name = "Global\\PersonalMentor-" + hashlib.sha256(key.encode("utf-8")).hexdigest()
    handle = kernel.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = kernel.WaitForSingleObject(handle, 0xffffffff if blocking else 0)
        if result == 0x102:  # WAIT_TIMEOUT
            raise BlockingIOError("Directory is locked")
        # WAIT_ABANDONED also grants ownership. The caller checks the undo log.
        if result not in (0, 0x80):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)

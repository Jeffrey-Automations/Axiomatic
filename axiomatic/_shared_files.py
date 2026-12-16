"""File operations shared by cooperating Bot and WebRunner processes."""
from __future__ import annotations

import asyncio
import hashlib
import os
import threading
import time
import uuid
from contextlib import ExitStack, asynccontextmanager, contextmanager
from pathlib import Path

_local = threading.local()


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@contextmanager
def _windows_mutex(path: Path, timeout: float):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    create.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    token = hashlib.sha256(os.fsencode(os.path.normcase(path))).hexdigest()
    handle = create(None, False, f"Global\\axiomatic-{token}")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = kernel.WaitForSingleObject(handle, int(timeout * 1000))
        if result == 258:  # WAIT_TIMEOUT
            raise TimeoutError(f"file lock busy: {path.name}")
        if result not in (0, 128):  # WAIT_OBJECT_0 or WAIT_ABANDONED
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


@contextmanager
def file_lock(path: Path, timeout: float = 5.0):
    """Lock a stable path across atomic replacements. Never await while held."""
    key = path.resolve()
    if _on_event_loop():
        timeout = 0.0
    if os.name == "nt":
        with _windows_mutex(key, timeout):
            yield
        return
    import fcntl
    if not hasattr(_local, "held"):
        _local.held = set()
    if key in _local.held:
        yield
        return
    deadline = time.monotonic() + timeout
    with key.with_name(f".{key.name}.lck").open("a+b") as stream:
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"file lock busy: {key.name}") from None
                threading.Event().wait(0.01)
        _local.held.add(key)
        try:
            yield
        finally:
            _local.held.remove(key)


@asynccontextmanager
async def async_file_lock(path: Path, timeout: float = 5.0):
    """Wait cooperatively, then perform the whole edit without yielding."""
    deadline = time.monotonic() + timeout
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(file_lock(path, timeout=0))
                break
            except TimeoutError:
                if time.monotonic() >= deadline:
                    raise
                await asyncio.sleep(0.01)
        yield


def replace_retry(source: Path, target: Path) -> None:
    for delay in (0.01, 0.02, 0.04, 0.08, None):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if delay is None or os.name != "nt":
                raise
            if not _on_event_loop():
                threading.Event().wait(delay)


def atomic_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(text, encoding=encoding)
        replace_retry(tmp, path)
    except BaseException:
        # 不只 OSError：無法編碼的文字（例如落單的代理字元）在暫存檔建好之後才丟
        # `UnicodeEncodeError`。暫存檔名每次都不同，漏收一次就多留一個檔。
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise

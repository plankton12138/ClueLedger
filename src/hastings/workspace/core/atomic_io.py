"""状态文件的原子写入、读取、跨进程锁与幂等回执存储。

Windows 上另一进程正在读旧文件时替换会短暂失败，这里按短间隔重试同一个替换，
不放弃已经写好的内容。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, BinaryIO, cast

__all__ = [
    "RequestReceiptStore",
    "atomic_write_bytes",
    "atomic_write_json",
    "atomic_write_text",
    "locked",
    "read_json_dict",
]

_THREAD_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """同一路径的进程内互斥，再加一层跨进程文件锁。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCKS_GUARD:
        lock = _THREAD_LOCKS.setdefault(str(path.resolve()), threading.Lock())
    with lock, _open_lock(path) as stream:
        if stream.seek(0, os.SEEK_END) == 0:
            stream.write(b"\0")
            stream.flush()
        _file_lock(stream, unlock=False)
        try:
            yield
        finally:
            _file_lock(stream, unlock=True)


def atomic_write_json(path: Path, value: object, *, prefix: str = ".state-") -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    atomic_write_bytes(path, text.encode("utf-8"), prefix=prefix)


def atomic_write_text(path: Path, text: str, *, prefix: str = ".state-") -> None:
    atomic_write_bytes(path, text.encode("utf-8"), prefix=prefix)


def atomic_write_bytes(path: Path, data: bytes, *, prefix: str = ".state-") -> None:
    """写临时文件、刷盘、再替换；失败时不留半份内容。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=prefix, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _replace(temporary, path)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary)


def read_json_dict(path: Path) -> dict[str, Any]:
    """读取 JSON 对象；文件缺失、损坏或不是字典时返回空字典。"""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


class RequestReceiptStore:
    """按 ``request_key`` 持久化幂等回执，带跨进程锁与容量上限。"""

    def __init__(self, path: Path, *, max_entries: int = 500, prefix: str = ".req-") -> None:
        self.path = Path(path)
        self.max_entries = max_entries
        self.prefix = prefix

    @contextmanager
    def lock(self) -> Iterator[None]:
        with locked(self.path.with_suffix(".lock")):
            yield

    def get(self, key: str) -> dict[str, Any] | None:
        if not key:
            return None
        row = read_json_dict(self.path).get(key)
        return row if isinstance(row, dict) else None

    def put(self, key: str, receipt: dict[str, Any]) -> None:
        if not key:
            return
        log = read_json_dict(self.path)
        log[key] = receipt
        if len(log) > self.max_entries:
            overflow = len(log) - self.max_entries
            for old_key in list(log.keys())[:overflow]:
                del log[old_key]
        atomic_write_json(self.path, log, prefix=self.prefix)


def _open_lock(path: Path) -> BinaryIO:
    """打开锁文件；Windows 上新建或查毒扫描期间会短暂占用，稍后重试同一操作。"""
    deadline = time.monotonic() + 2.0
    while True:
        try:
            return path.open("a+b")
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def _replace(source: str, target: Path) -> None:
    deadline = time.monotonic() + 2.0
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _file_lock(stream: BinaryIO, *, unlock: bool) -> None:
    if os.name == "nt":
        import msvcrt

        # msvcrt / fcntl 的符号只存在于对应平台的 typeshed 里，按 Any 访问才能在两处都通过检查。
        api = cast(Any, msvcrt)
        stream.seek(0)
        api.locking(stream.fileno(), api.LK_UNLCK if unlock else api.LK_LOCK, 1)
    else:
        import fcntl

        api = cast(Any, fcntl)
        api.flock(stream.fileno(), api.LOCK_UN if unlock else api.LOCK_EX)

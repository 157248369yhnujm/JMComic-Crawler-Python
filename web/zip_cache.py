"""Bounded cache of ZIP handles that cannot be evicted during a read."""
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from weakref import WeakValueDictionary
from zipfile import BadZipFile, ZipFile
import atexit
import logging
import os

_log = logging.getLogger('web.zip_cache')
_MAX_IDLE_ARCHIVES = 32
_cache = OrderedDict()
_cache_lock = Lock()
_path_locks = WeakValueDictionary()


def _lock_for_path(path):
    # Readers and publishers of the same archive serialize. Distinct archives can
    # be borrowed together; idle paths need no permanent lock-table entry.
    with _cache_lock:
        lock = _path_locks.get(path)
        if lock is None:
            lock = Lock()
            _path_locks[path] = lock
        return lock


@dataclass
class Archive:
    file: ZipFile
    identity: tuple
    borrowed: bool = False


def _close_idle(limit):
    # Caller holds _cache_lock.
    idle = [path for path, entry in _cache.items() if not entry.borrowed]
    for path in idle[:max(0, len(idle) - limit)]:
        _cache.pop(path).file.close()


@atexit.register
def close_idle_archives():
    with _cache_lock:
        _close_idle(0)


@contextmanager
def borrow_archive(path):
    path = os.path.abspath(path)
    with _lock_for_path(path):
        try:
            stat = os.stat(path)
            identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        except OSError:
            identity = None

        with _cache_lock:
            entry = _cache.get(path)
            if entry is not None and entry.identity != identity:
                _cache.pop(path).file.close()
                entry = None
            if entry is not None:
                entry.borrowed = True
                _cache.move_to_end(path)
        if entry is None and identity is not None:
            try:
                entry = Archive(ZipFile(path, 'r'), identity, borrowed=True)
            except (OSError, BadZipFile) as error:
                _log.warning('ZIP 无法打开 (%s): %s', os.path.basename(path), type(error).__name__)
            if entry is not None:
                with _cache_lock:
                    _cache[path] = entry
                    _close_idle(_MAX_IDLE_ARCHIVES)
        try:
            yield entry.file if entry is not None else None
        finally:
            if entry is not None:
                with _cache_lock:
                    entry.borrowed = False
                    _close_idle(_MAX_IDLE_ARCHIVES)


@contextmanager
def replace_archive(path):
    """Close the cached handle before an in-process rename or removal."""
    path = os.path.abspath(path)
    with _lock_for_path(path):
        with _cache_lock:
            entry = _cache.pop(path, None)
            if entry is not None:
                entry.file.close()
        yield

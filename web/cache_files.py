"""Atomic Web cache writes and batched removal of expired entries."""
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock, Thread
import logging
import os
import time

_log = logging.getLogger('web.cache')
_maintenance_lock = Lock()
_next_sweep = 0.0
_sweeping = False


def atomic_cache_write(path, content):
    path = Path(path)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix='.cache-', suffix='.tmp', delete=False) as output:
            temporary = Path(output.name)
            output.write(content)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def expire_cache(root, max_age_days=7):
    """Check file access times even in directories that receive new entries."""
    cutoff = time.time() - max_age_days * 86400
    removed = 0
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        with os.scandir(entry.path) as files:
                            removed += _expire_files(files, cutoff)
                    else:
                        removed += _expire_files((entry,), cutoff)
                except OSError as error:
                    _log.debug('缓存维护跳过条目: %s', type(error).__name__)
    except FileNotFoundError:
        return 0
    except OSError as error:
        _log.warning('缓存目录无法扫描: %s', type(error).__name__)
    return removed


def _expire_files(entries, cutoff):
    removed = 0
    for entry in entries:
        try:
            if entry.is_file(follow_symlinks=False):
                stat = entry.stat(follow_symlinks=False)
                if max(stat.st_atime, stat.st_mtime) < cutoff:
                    os.unlink(entry.path)
                    removed += 1
        except FileNotFoundError:
            continue
        except OSError as error:
            _log.debug('缓存条目无法清理: %s', type(error).__name__)
    return removed


def schedule_cache_sweep(root):
    global _next_sweep, _sweeping
    with _maintenance_lock:
        now = time.monotonic()
        if _sweeping or now < _next_sweep:
            return
        _next_sweep = now + 3600
        _sweeping = True
    try:
        Thread(target=_sweep, args=(root,), name='web-cache-sweep', daemon=True).start()
    except RuntimeError:
        with _maintenance_lock:
            _sweeping = False
        _log.warning('缓存清理线程无法启动')


def _sweep(root):
    global _sweeping
    try:
        removed = expire_cache(root)
        if removed:
            _log.info('缓存清理移除 %s 个过期文件', removed)
    finally:
        with _maintenance_lock:
            _sweeping = False

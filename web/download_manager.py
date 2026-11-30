"""后台下载任务管理器 — 通过自定义 JmDownloader 子类追踪进度"""

import uuid
import re
import threading
import time
import os
import traceback
import logging
from pathlib import Path
from shutil import rmtree

from download_storage import prepare_download, publish_download, staging_path
from dataclasses import dataclass, field
from typing import Dict, Optional, Callable, List

from config import DEFAULT_SETTINGS
from utils.upstream import parse_id
from utils.local_images import IMAGE_SUFFIXES

_log = logging.getLogger('web.download_manager')


# 模块级订阅者列表 — 每次进度变化 / 任务状态变化都会回调
_progress_subscribers: List[Callable[[dict], None]] = []
_subscribers_lock = threading.Lock()


def subscribe_progress(callback: Callable[[dict], None]) -> Callable[[], None]:
    """订阅下载进度事件，返回取消订阅的函数。"""
    with _subscribers_lock:
        _progress_subscribers.append(callback)
    def _unsubscribe():
        with _subscribers_lock:
            try:
                _progress_subscribers.remove(callback)
            except ValueError:
                pass
    return _unsubscribe


def _emit_event(task, event_type: str):
    """向所有订阅者派发事件。事件结构：
       {type: 'progress'|'status', task_id, status, progress?, ts}"""
    payload = {
        "type": event_type,
        "task_id": task.task_id,
        "status": task.status,
        "jm_id": task.jm_id,
        "kind": task.type,
        "created_at": task.created_at,
        "ts": time.time(),
    }
    if event_type in ('progress', 'status'):
        payload["progress"] = task.progress_snapshot()
    if event_type == 'status':
        payload.update(save_path=task.save_path, error=task.error, extras=task.extras)
    _dispatch_event(payload)


def _dispatch_event(payload):
    with _subscribers_lock:
        subs = list(_progress_subscribers)
    for cb in subs:
        try:
            cb(payload)
        except Exception:
            traceback.print_exc()


@dataclass
class DownloadProgress:
    """下载进度信息"""
    current_photo: int = 0
    total_photos: int = 0
    current_image: int = 0
    total_images: int = 0
    current_photo_name: str = ''
    album_title: str = ''
    percentage: float = 0.0
    downloaded_mb: float = 0.0   # 已下载 MB
    total_mb: float = 0.0        # 预估总 MB
    download_speed: str = ''     # 下载速度


@dataclass
class DownloadTask:
    """单个下载任务"""
    task_id: str
    type: str          # 'album' 或 'photo'
    jm_id: str
    status: str = 'pending'
    progress: DownloadProgress = field(default_factory=DownloadProgress)
    save_path: str = ''
    error: str = ''
    start_time: float = 0.0
    end_time: float = 0.0
    extras: dict = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    _thread: Optional[threading.Thread] = None
    _last_bytes: int = 0
    _last_time: float = field(default_factory=time.monotonic)
    _total_bytes: int = 0
    _progress_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _photo_progress: dict = field(default_factory=dict, repr=False)
    _completed_photos: set = field(default_factory=set, repr=False)
    _superseded: bool = False
    _root: str = ''
    _attempts: int = 0
    _publish_attempts: int = 0
    _format_options: dict = field(default_factory=dict)
    _manifest: dict | None = None

    def to_dict(self) -> dict:
        elapsed = 0
        if self.start_time > 0:
            if self.end_time > 0:
                elapsed = round(self.end_time - self.start_time, 1)
            else:
                elapsed = round(time.time() - self.start_time, 1)

        return {
            "task_id": self.task_id,
            "type": self.type,
            "jm_id": self.jm_id,
            "status": self.status,
            "progress": self.progress_snapshot(),
            "created_at": self.created_at,
            "save_path": self.save_path,
            "error": self.error,
            "elapsed": elapsed,
            "extras": self.extras
        }

    def progress_snapshot(self):
        with self._progress_lock:
            return {
                "current_photo": self.progress.current_photo,
                "total_photos": self.progress.total_photos,
                "current_image": self.progress.current_image,
                "total_images": self.progress.total_images,
                "current_photo_name": self.progress.current_photo_name,
                "album_title": self.progress.album_title,
                "percentage": round(self.progress.percentage, 1),
                "downloaded_mb": round(self.progress.downloaded_mb, 2),
                "total_mb": round(self.progress.total_mb, 2),
                "download_speed": self.progress.download_speed,
            }


class DownloadCancelledException(Exception):
    pass


class ProgressDownloaderMixin:
    """
    混入 JmDownloader — 重写生命周期回调来追踪进度。
    实际类由 _make_progress_downloader 动态创建。
    """
    pass


def _make_progress_downloader(task: DownloadTask):
    """
    动态创建一个 JmDownloader 子类，注入进度追踪逻辑。
    因为我们需要闭包访问 task 对象，而 download_album 的 downloader 参数是类不是实例。
    """
    from jmcomic import JmDownloader

    class ProgressDownloader(JmDownloader):
        """自定义下载器：追踪进度到 DownloadTask"""

        def before_album(self, album):
            with task._progress_lock:
                task.progress.album_title = getattr(album, 'name', '') or getattr(album, 'title', '')
                task.progress.total_photos = len(album)
                task.progress.total_mb = (getattr(album, 'page_count', 0) or 0) * 0.3
            super().before_album(album)

        def before_photo(self, photo):
            self._check_cancel()
            with task._progress_lock:
                if not task.progress.album_title:
                    album = getattr(photo, 'from_album', None)
                    task.progress.album_title = getattr(album, 'name', '') or getattr(album, 'title', '')
                task.progress.total_photos = max(1, task.progress.total_photos)
                task._photo_progress[str(photo.photo_id)] = {
                    'name': getattr(photo, 'name', '') or getattr(photo, 'title', ''),
                    'pages': len(photo), 'completed': set(),
                }
            super().before_photo(photo)

        def after_photo(self, photo):
            with task._progress_lock:
                pid = str(photo.photo_id)
                task._completed_photos.add(pid)
                self._report_progress(pid)
            super().after_photo(photo)

        def before_image(self, image, img_save_path):
            self._check_cancel()
            super().before_image(image, img_save_path)

        def after_image(self, image, img_save_path):
            try:
                size = os.path.getsize(img_save_path)
            except OSError:
                size = 0
            with task._progress_lock:
                pid = str(image.from_photo.photo_id)
                chapter = task._photo_progress[pid]
                if img_save_path not in chapter['completed']:
                    chapter['completed'].add(img_save_path)
                    task._total_bytes += size
                    task._last_bytes += size
                task.progress.downloaded_mb = task._total_bytes / (1024 * 1024)
                now = time.monotonic()
                elapsed = now - task._last_time
                if elapsed >= 0.5:
                    speed = task._last_bytes / elapsed
                    if speed >= 1024 * 1024:
                        task.progress.download_speed = f'{speed / (1024 * 1024):.1f} MB/s'
                    else:
                        task.progress.download_speed = f'{speed / 1024:.0f} KB/s'
                    task._last_bytes = 0
                    task._last_time = now
                self._report_progress(pid)
            super().after_image(image, img_save_path)

        def _report_progress(self, pid):
            chapter = task._photo_progress[pid]
            total = task.progress.total_photos
            finished = len(task._completed_photos)
            partial = sum(min(1, len(info['completed']) / info['pages'])
                          for key, info in task._photo_progress.items()
                          if key not in task._completed_photos and info['pages'])
            task.progress.current_photo = finished
            task.progress.current_photo_name = chapter['name']
            task.progress.current_image = len(chapter['completed'])
            task.progress.total_images = chapter['pages']
            task.progress.percentage = min(99.9, (finished + partial) * 100 / total)
            _emit_event(task, 'progress')

        def _check_cancel(self):
            if task.cancel_event.is_set():
                raise DownloadCancelledException(f"下载 {task.task_id} 已被取消")

    return ProgressDownloader


class DownloadManager:
    """下载任务管理器"""

    def __init__(self, settings_provider):
        self._tasks: Dict[str, DownloadTask] = {}
        self._lock = threading.RLock()
        self._publish_lock = threading.Lock()
        self._settings = settings_provider
        self._queue = []  # 排队中的 task_id 列表
        self._max_parallel = 3  # 默认值，会被 settings 覆盖
        self._active_count = 0
        self._db = None  # 由 set_db 注入

    def set_db(self, db):
        """由 app.py 在创建 DownloadManager 后注入 LibraryDB 实例。"""
        self._db = db

    def _journal(self, task, status=None):
        if self._db is None:
            return
        self._db.save_download_task(task.task_id, {
            'type': task.type, 'jm_id': task.jm_id, 'extras': task.extras,
            'status': status or task.status, 'root': task._root, 'attempts': task._attempts,
            'format_options': task._format_options, 'manifest': task._manifest,
            'publish_attempts': task._publish_attempts,
            'cancel_requested': task.cancel_event.is_set(), 'created_at': task.created_at,
        })

    def publication_guard(self):
        return self._publish_lock

    @staticmethod
    def _restored_task(task_id, record):
        statuses = ('queued', 'pending', 'running', 'publishing', 'completed', 'failed', 'cancelled')
        if not isinstance(task_id, str) or not re.fullmatch(r'[0-9a-f]{8}', task_id):
            raise ValueError('Invalid journal task ID')
        if not isinstance(record, dict) or record.get('status') not in statuses:
            raise ValueError('Invalid journal status')
        if record.get('type') not in ('album', 'photo'):
            raise ValueError('Invalid journal task type')
        task = DownloadTask(task_id, record['type'], parse_id(record['jm_id']))
        for key in ('extras', 'format_options'):
            if not isinstance(record.get(key, {}), dict):
                raise ValueError(f'Invalid journal {key}')
        task.extras = record.get('extras', {})
        task._format_options = record.get('format_options', {})
        task._root = record.get('root', '')
        if not isinstance(task._root, str) or (task._root and not Path(task._root).is_absolute()):
            raise ValueError('Invalid journal download directory')
        task._attempts = record.get('attempts', 0)
        task._publish_attempts = record.get('publish_attempts', 0)
        if any(type(value) is not int or value < 0 for value in (task._attempts, task._publish_attempts)):
            raise ValueError('Invalid journal attempt count')
        task._manifest = record.get('manifest')
        if task._manifest is not None:
            if (not isinstance(task._manifest, dict) or not task._root
                    or not {'album_id', 'title', 'directory', 'zip', 'publish_zip', 'archive_only',
                            'pages', 'chapters', 'image_count', 'tags', 'album_complete'} <= task._manifest.keys()):
                raise ValueError('Invalid journal manifest')
            parse_id(task._manifest['album_id'])
        if record['status'] == 'publishing' and task._manifest is None:
            raise ValueError('Missing journal manifest')
        created_at = record.get('created_at')
        if isinstance(created_at, (int, float)) and 0 < created_at < float('inf'):
            task.created_at = created_at
        return task

    def remove_stale_publications(self, album_id, keep=None):
        # Called with the publication lock inside the library transaction.
        retired = []
        for task_id, record in self._db.load_download_tasks():
            if keep and task_id == keep.task_id:
                continue
            if not isinstance(record, dict) or record.get('status') not in ('publishing', 'failed'):
                continue
            manifest = record.get('manifest')
            if not isinstance(manifest, dict) or str(manifest.get('album_id')) != album_id:
                continue
            if keep and (record.get('root') != keep._root or
                         (keep.type == 'photo' and (record.get('type'), record.get('jm_id'))
                          != (keep.type, keep.jm_id))):
                continue
            try:
                retired.append(self._restored_task(task_id, record))
            except (KeyError, ValueError, TypeError):
                _log.warning('忽略无效的过期下载记录 %s', task_id)
            self._db.remove_download_tasks([task_id])
        return retired

    def cleanup_superseded_stages(self, tasks):
        for journal_task in tasks:
            with self._lock:
                active = self._tasks.get(journal_task.task_id)
                if active:
                    active._superseded = True
                    if active.task_id in self._queue:
                        self._queue.remove(active.task_id)
                        active.status = 'cancelled'
                        active.end_time = time.time()
                        _emit_event(active, 'status')
            self._remove_stage(journal_task)

    def restore_tasks(self):
        if self._db is None:
            return
        with self._lock:
            for task_id, record in self._db.load_download_tasks():
                try:
                    task = self._restored_task(task_id, record)
                except (KeyError, ValueError, TypeError):
                    _log.warning('丢弃无效的下载任务记录 %s', task_id)
                    self._db.remove_download_tasks([task_id])
                    continue
                status = record['status']
                if status in ('completed', 'failed', 'cancelled'):
                    if self._remove_stage(task):
                        self._db.remove_download_tasks([task_id])
                    continue
                self._tasks[task_id] = task
                if record.get('cancel_requested'):
                    task.status = 'cancelled'
                elif (task._publish_attempts < 2 if status == 'publishing' else task._attempts < 2):
                    task.status = 'queued'
                    self._queue.append(task_id)
                    continue
                else:
                    task.status = 'failed'
                    task.error = '恢复下载后再次中断'
                task.end_time = time.time()
                self._journal(task)
                self._remove_stage(task)
            self._update_max_parallel()
        self._try_start_next()

    @staticmethod
    def _find_zip_by_prefix(zip_dir: str, album_id: str) -> str | None:
        import os
        import os.path
        if not os.path.isdir(zip_dir):
            return None
        prefix = f'[JM{album_id}]'
        try:
            for entry in os.listdir(zip_dir):
                if entry.startswith(prefix) and entry.endswith('.zip'):
                    return os.path.join(zip_dir, entry)
        except OSError:
            pass
        return None

    def _update_max_parallel(self):
        """从设置中读取最大并行数"""
        try:
            s = self._settings()
            self._max_parallel = int(s.get('max_parallel_downloads', 3) or 3)
        except Exception:
            self._max_parallel = 3
        if self._max_parallel < 1:
            self._max_parallel = 1

    def _try_start_next(self):
        with self._lock:
            while self._queue and self._active_count < self._max_parallel:
                task = self._tasks[self._queue.pop(0)]
                if task.status != 'queued':
                    continue
                try:
                    if not task._root:
                        settings = self._settings()
                        raw_dir = settings.get('download_dir') or DEFAULT_SETTINGS['download_dir']
                        task._root = str(Path(raw_dir).resolve())
                        task._format_options = {
                            key: settings.get(key, default) for key, default in
                            (('zip_enabled', True), ('zip_delete_after', False), ('image_suffix', None))
                        }
                    if task._manifest is None:
                        task._attempts += 1
                    else:
                        task._publish_attempts += 1
                    task.start_time = time.time()
                    self._journal(task, 'publishing' if task._manifest is not None else 'running')
                    task.status = 'running'
                    thread = threading.Thread(target=self._run_download, args=(task,), daemon=True)
                    task._thread = thread
                    self._active_count += 1
                    try:
                        thread.start()
                    except RuntimeError:
                        self._active_count -= 1
                        raise
                except Exception as error:
                    task.status = 'failed'
                    task.error = str(error)
                    task.end_time = time.time()
                    _log.exception('无法启动下载 JM%s', task.jm_id)
                    if task._manifest is None:
                        try:
                            self._journal(task)
                        except Exception as journal_error:
                            _log.warning('下载状态未能写入任务记录: %s', type(journal_error).__name__)
                _emit_event(task, 'status')

    def _on_task_done(self):
        with self._lock:
            self._active_count -= 1
        self._try_start_next()

    def _album_local_exists(self, jm_id: str) -> bool:
        import zipfile

        settings = self._settings()
        download_dir = settings.get('download_dir') or DEFAULT_SETTINGS['download_dir']
        if not download_dir or not os.path.isdir(download_dir):
            return False
        root = Path(download_dir).resolve()
        zip_dir = root / 'zip'

        def contains_pages(folder):
            return folder.is_dir() and not folder.is_symlink() and any(
                page.is_file() and not page.is_symlink() and page.suffix.lower() in IMAGE_SUFFIXES
                for page in folder.iterdir()
            )

        album = self._db.get_album(jm_id) if self._db else None
        if album:
            folder = Path(album['album_dir']) if album.get('album_dir') else None
            archive = Path(album['zip_path']) if album.get('zip_path') else None
            same_folder = folder and folder.parent.resolve() == root
            same_archive = archive and archive.parent.resolve() == zip_dir
            if (same_folder or same_archive) and self._db.download_is_partial(jm_id):
                return False
            try:
                if same_folder and contains_pages(folder):
                    return True
                if same_archive and not archive.is_symlink() and zipfile.is_zipfile(archive):
                    return True
            except OSError as error:
                _log.info('无法核验 JM%s 已登记的本地文件: %s', jm_id, type(error).__name__)
        found_zip = self._find_zip_by_prefix(str(zip_dir), jm_id) if not zip_dir.is_symlink() else None
        if found_zip and not os.path.islink(found_zip) and zipfile.is_zipfile(found_zip):
            return True
        prefix = f'[JM{jm_id}]'
        try:
            return any(entry.name.startswith(prefix) and contains_pages(entry) for entry in root.iterdir())
        except OSError as error:
            _log.warning('检查 JM%s 下载目录失败: %s', jm_id, type(error).__name__)
            return False

    def _enqueue(self, kind, jm_id, extras, force: bool = False):
        jm_id = parse_id(jm_id)
        with self._lock:
            self._update_max_parallel()
            for task in self._tasks.values():
                if task.type == kind and task.jm_id == jm_id and task.status in ('pending', 'queued', 'running'):
                    return task.task_id
            if kind == 'album' and not force and self._album_local_exists(jm_id):
                _log.info('[下载] JM%s 已存在，跳过', jm_id)
                return None
            task = DownloadTask(uuid.uuid4().hex[:8], kind, jm_id, extras=extras or {}, status='queued')
            self._journal(task)
            self._tasks[task.task_id] = task
            self._queue.append(task.task_id)
            _emit_event(task, 'status')
        self._try_start_next()
        return task.task_id

    def start_album_download(self, jm_id: str, extras: dict = None, force: bool = False) -> str | None:
        return self._enqueue('album', jm_id, extras, force=force)

    def start_photo_download(self, jm_id: str, extras: dict = None) -> str:
        return self._enqueue('photo', jm_id, extras)

    def start_batch_download(self, jm_ids: list, dtype: str = 'album', extras: dict = None,
                             dedup: bool = None, meta: list = None) -> tuple:
        """批量下载，自动跳过已存在的 album_id。

        单本启动失败（如非法 ID）只计入 failed 并继续下一个，
        不中断整个批量队列。返回 (task_ids, skipped, skipped_similar, failed_items)。
        其中 skipped_similar 为相似去重判定的重复漫画列表：
        当请求显式传 dedup 时以其为准，否则取设置项 dedup_similar（默认关闭）。
        meta 为前端提供的 [{id, name, tags}] 列表，用于免请求完成相似去重判定。
        """
        task_ids = []
        skipped = []
        skipped_similar = []
        failed = []

        if not isinstance(jm_ids, list) or dtype not in ('album', 'photo'):
            raise ValueError('需要 ID 数组及有效的下载类型')
        normalized = []
        for value in jm_ids:
            try:
                normalized.append(parse_id(value))
            except ValueError as error:
                failed.append({'album_id': str(value), 'reason': str(error)})
        jm_ids = list(dict.fromkeys(normalized))

        # 相似漫画智能去重（可选开关，默认关闭；仅对 album 批量生效）
        enable_dedup = self._settings().get('dedup_similar', False) if dedup is None else bool(dedup)
        if dtype == 'album' and enable_dedup and jm_ids:
            try:
                skipped_similar = self._dedup_similar(jm_ids, meta)
            except Exception as e:
                _log.warning(f'[下载] 相似去重判定失败，按原逻辑继续批量下载: {e}')
                skipped_similar = []

            if skipped_similar:
                similar_ids = {item['album_id'] for item in skipped_similar}
                jm_ids = [str(i) for i in jm_ids if str(i) not in similar_ids]
                _log.info('[下载] 相似去重: 跳过 '
                          + '; '.join(f"JM{item['album_id']} [{item['name']}] ({item['reason']})"
                                      for item in skipped_similar))

        for jm_id in jm_ids:
            try:
                if dtype == 'album':
                    tid = self.start_album_download(jm_id, extras)
                    if tid is None:
                        skipped.append(str(jm_id))
                    elif tid not in task_ids:
                        task_ids.append(tid)
                else:
                    tid = self.start_photo_download(jm_id, extras)
                    if tid not in task_ids:
                        task_ids.append(tid)
            except Exception as e:
                _log.warning(f'[下载] 批量项 JM{jm_id} 启动失败，跳过该项: {e}')
                failed.append({"album_id": str(jm_id), "reason": str(e)})
        return task_ids, skipped, skipped_similar, failed

    def _dedup_similar(self, jm_ids: list, meta: list = None) -> list:
        """仅为可能影响选择的条目补拉详情，在入队前分别核对书架和本次选择。"""
        from concurrent.futures import ThreadPoolExecutor
        from jmcomic.jm_deduplicate import EditionIndex, SimilarAlbum, SimilarAlbumDeduplicator, same_edition
        from services import jm_client_manager

        metadata = {}
        for entry in meta or []:
            if not isinstance(entry, dict) or not entry.get('name'):
                continue
            try:
                metadata[parse_id(entry.get('id'))] = entry
            except ValueError:
                continue
        ids = list(dict.fromkeys(parse_id(value) for value in jm_ids))
        books = {}
        for aid in ids:
            if aid in metadata:
                m = metadata[aid]
                books[aid] = SimilarAlbum(aid, m['name'], tags=m.get('tags'), authors=m.get('author'))

        def fetch_details(wanted):
            if not wanted:
                return {}
            try:
                client = jm_client_manager.get_public_client()
            except Exception as error:
                _log.warning('批量去重使用已有元数据: %s', type(error).__name__)
                return {}

            def fetch(aid):
                try:
                    return SimilarAlbum.from_album(client.get_album_detail(aid))
                except Exception as error:
                    _log.warning('批量去重无法补全 JM%s 的详情: %s', aid, type(error).__name__)
                    return None

            with ThreadPoolExecutor(max_workers=min(8, len(wanted))) as pool:
                return {book.album_id: book for book in pool.map(fetch, wanted) if book is not None}

        books.update(fetch_details([aid for aid in ids if aid not in books]))
        local_index = EditionIndex()
        if self._db and books:
            for row in self._db.list_albums():
                if row.get('image_count') and row.get('title'):
                    local_index.add(SimilarAlbum(row['album_id'], row['title']))

        # Index candidates by title before asking the network for creators or dates.
        batch_index = EditionIndex()
        enrich = set()
        local_candidates = {}
        local_metadata = set()
        for aid in ids:
            book = books.get(aid)
            if book is None:
                continue
            for other in batch_index.candidates(book):
                if same_edition(book, other, potential=True):
                    enrich.update((aid, other.album_id))
            batch_index.add(book)
            matches = []
            for local in local_index.candidates(book):
                if local.album_id == aid:
                    continue
                if local.album_id not in local_metadata:
                    local.tags = self._db.get_album_tags(local.album_id, 'site')
                    local.authors = [tag.partition('：')[2] for tag in
                                     self._db.get_album_tags(local.album_id, 'meta:authors')]
                    local_metadata.add(local.album_id)
                if same_edition(book, local, potential=True):
                    matches.append(local)
                    if not book.authors:
                        enrich.add(aid)
            if matches:
                local_candidates[aid] = matches

        for aid, detail in fetch_details([aid for aid in ids if aid in enrich and aid in metadata]).items():
            book = books[aid]
            book.pub_date, book.update_date = detail.pub_date, detail.update_date
            book.authors = detail.authors or book.authors
            book.tags = list(dict.fromkeys([*book.tags, *detail.tags]))

        remaining, skipped = [], []
        for aid in ids:
            book = books.get(aid)
            if book is None:
                continue
            local = next((other for other in local_candidates.get(aid, ())
                          if same_edition(book, other, require_creator=True)
                          and (not SimilarAlbumDeduplicator.is_cn_translated(book)
                               or SimilarAlbumDeduplicator.is_cn_translated(other))
                          and self._album_local_exists(other.album_id)), None)
            if local:
                skipped.append({'album_id': aid, 'name': book.name,
                                'reason': f'本地书架已有同作品版本 JM{local.album_id}《{local.name}》'})
            else:
                remaining.append(book)
        skipped.extend(info._asdict() for info in SimilarAlbumDeduplicator.dedup(remaining))
        return skipped

    def _run_download(self, task):
        from jmcomic import download_album, download_photo
        from option_builder import build_option

        try:
            root = Path(task._root)
            stage = staging_path(root, task.task_id)
            if task._manifest is None:
                self._check_task_cancelled(task)
                if not self._remove_stage(task):
                    raise OSError('无法清理上一次下载的暂存目录')
                images = stage / 'images'
                images.mkdir(parents=True)
                settings = {**self._settings(), **task._format_options, 'download_dir': str(root)}
                settings.update({key: bool(task.extras.get(key))
                                 for key in ('export_zip', 'export_pdf', 'export_long_img')})
                option = build_option(settings)
                option.decide_image_save_dir = lambda photo, ensure_exists=True: str(images)
                downloader = _make_progress_downloader(task)
                run = download_album if task.type == 'album' else download_photo
                detail, result = run(task.jm_id, option, downloader=downloader, check_exception=False)
                self._check_task_cancelled(task)
                result.raise_if_has_exception()
                album = detail if task.type == 'album' else detail.from_album
                if album is None:
                    album = result.client.get_album_detail(detail.album_id)
                with self._publish_lock:
                    manifest = prepare_download(
                        stage, root, album, settings, self._db, task.type,
                        photo_id=task.jm_id if task.type == 'photo' else None,
                    )
                    with self._lock:
                        self._check_task_cancelled(task)
                        task._manifest = manifest
                        task._publish_attempts = 1
                        self._journal(task, 'publishing')
                    self._publish(task, stage, root)
            else:
                with self._publish_lock:
                    if task._superseded:
                        raise DownloadCancelledException('已有更新的本地版本')
                    self._publish(task, stage, root)
        except DownloadCancelledException:
            task.status = 'cancelled'
            if not task._superseded:
                self._journal(task)
        except Exception as error:
            task.status = 'failed'
            task.error = f'{type(error).__name__}: {error}'
            _log.error('下载 JM%s 失败 (%s)', task.jm_id, type(error).__name__)
            # A recorded publication may already have replaced one of its files.
            # Leave the journal and staged data available for recovery.
            if task._manifest is None or task._publish_attempts >= 2:
                try:
                    self._journal(task)
                except Exception:
                    _log.exception('无法记录下载任务 %s 的失败状态', task.task_id)
        finally:
            task.end_time = time.time()
            try:
                if task.status != 'failed' or task._manifest is None:
                    self._remove_stage(task)
                with self._lock:
                    if task.task_id in self._tasks:
                        _emit_event(task, 'status')
                self._on_task_done()
            finally:
                if self._db is not None:
                    self._db.close()

    def _publish(self, task, stage, root):
        manifest = task._manifest
        folder, archive, size = publish_download(stage, root, manifest)
        task.save_path = str(archive.parent if manifest['publish_zip'] else folder)
        if self._db is not None:
            with self._db.transaction():
                aid = manifest['album_id']
                prior = self._db.get_album(aid) or {}
                self._db.upsert_album(
                    manifest['album_id'], manifest['title'], str(folder) if folder else '',
                    zip_path=str(archive) if archive else None,
                    cover_cache_path=prior.get('cover_cache_path'),
                    image_count=manifest['image_count'], chapter_count=len(manifest['chapters']),
                    total_size_bytes=size,
                )
                self._db.add_chapters_batch(aid, manifest['chapters'])
                self._db.mark_downloaded(aid, task.task_id)
                previous_paths = [prior.get('album_dir'), prior.get('zip_path')]
                same_root = any(path and Path(path).parent.resolve() in (root, root / 'zip')
                                for path in previous_paths)
                self._db.set_download_coverage(aid, manifest['album_complete'],
                                               manifest.get('prefer_archive', manifest['archive_only']),
                                               keep_complete=same_root,
                                               directory_chapters=manifest.get('directory_priority', ()))
                self._db.set_album_tags(aid, manifest['tags'], 'site')
                self._db.set_album_metadata(aid, manifest)
                self._journal(task, 'completed')
                retired = self.remove_stale_publications(aid, keep=task)
            self.cleanup_superseded_stages(retired)
        with task._progress_lock:
            task.progress.album_title = manifest['title']
            task.progress.percentage = 100.0
            task.status = 'completed'

    def get_task(self, task_id: str) -> Optional[DownloadTask]:
        with self._lock:
            return self._tasks.get(task_id)

    def list_tasks(self) -> list:
        with self._lock:
            return sorted(self._tasks.values(), key=lambda task: task.created_at, reverse=True)

    def _request_cancel(self, task):
        if task.status not in ('pending', 'queued', 'running') or task._manifest is not None:
            return False
        task.cancel_event.set()
        if task.status in ('pending', 'queued'):
            if task.task_id in self._queue:
                self._queue.remove(task.task_id)
            task.status = 'cancelled'
            task.end_time = time.time()
        self._journal(task)
        if task.status == 'cancelled':
            _emit_event(task, 'status')
        return True

    def cancel_task(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or not self._request_cancel(task):
                return False
        self._try_start_next()
        return True

    def cancel_all_tasks(self) -> dict:
        with self._lock:
            cancelled = sum(self._request_cancel(task) for task in self._tasks.values())
        self._try_start_next()
        return {'cancelled': cancelled, 'cleaned_dirs': []}

    @staticmethod
    def _check_task_cancelled(task):
        if task.cancel_event.is_set():
            raise DownloadCancelledException(f'下载 {task.task_id} 已被取消')

    @staticmethod
    def _remove_stage(task):
        if not task._root:
            return True
        try:
            stage = staging_path(task._root, task.task_id)
            if stage.exists():
                rmtree(stage)
        except (OSError, ValueError) as error:
            _log.warning('下载任务 %s 暂存目录清理失败: %s', task.task_id, type(error).__name__)
            return False
        return True

    def clear_history(self) -> int:
        with self._lock:
            to_remove = [
                task_id for task_id, task in self._tasks.items()
                if task.status in ('completed', 'failed', 'cancelled')
            ]
            if self._db is not None:
                self._db.remove_download_tasks([
                    task_id for task_id in to_remove
                    if self._tasks[task_id]._thread is None or not self._tasks[task_id]._thread.is_alive()
                    if self._tasks[task_id].status != 'failed' or self._tasks[task_id]._manifest is None
                ])
            for task_id in to_remove:
                del self._tasks[task_id]
            if to_remove:
                _dispatch_event({'type': 'snapshot', 'tasks': [task.to_dict() for task in self.list_tasks()]})
            return len(to_remove)

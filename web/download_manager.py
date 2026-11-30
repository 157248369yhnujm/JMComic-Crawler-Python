"""后台下载任务管理器 — 通过自定义 JmDownloader 子类追踪进度"""

import json
import uuid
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
        "ts": time.time(),
    }
    if event_type == 'progress':
        payload["progress"] = {
            "current_photo": task.progress.current_photo,
            "total_photos": task.progress.total_photos,
            "current_image": task.progress.current_image,
            "total_images": task.progress.total_images,
            "current_photo_name": task.progress.current_photo_name,
            "album_title": task.progress.album_title,
            "percentage": round(task.progress.percentage, 1),
            "downloaded_mb": round(task.progress.downloaded_mb, 2),
            "total_mb": round(task.progress.total_mb, 2),
            "download_speed": task.progress.download_speed,
        }
    elif event_type == 'status':
        payload["save_path"] = task.save_path
        payload["error"] = task.error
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
    cancel_event: threading.Event = field(default_factory=threading.Event)
    _thread: Optional[threading.Thread] = None
    # 速度计算用
    _last_bytes: int = 0
    _last_time: float = 0.0
    # 实际下载目录（由 after_image 记录，用于 ZIP 打包定位）
    _album_dir: str = ''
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
            "progress": {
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
            },
            "save_path": self.save_path,
            "error": self.error,
            "elapsed": elapsed,
            "extras": self.extras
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
            task.progress.album_title = (getattr(album, 'name', '') or
                                         getattr(album, 'title', '') or '')
            episode_list = getattr(album, 'episode_list', [])
            if isinstance(episode_list, list) and len(episode_list) > 0:
                task.progress.total_photos = len(episode_list)
            elif hasattr(album, '__len__'):
                task.progress.total_photos = len(album)
            # 估算总大小（每张图约 300KB）
            page_count = getattr(album, 'page_count', 0) or 0
            task.progress.total_mb = page_count * 0.3
            # 调用父类（触发插件等）
            super().before_album(album)

        def after_album(self, album):
            task.progress.current_photo = task.progress.total_photos
            _emit_event(task, 'progress')
            super().after_album(album)

        def before_photo(self, photo):
            task.progress.current_photo_name = (getattr(photo, 'name', '') or
                                                 getattr(photo, 'title', '') or '')
            # 从 photo 的所属 album 获取标题（单章下载时 before_album 不会被调用）
            if not task.progress.album_title:
                album = getattr(photo, 'from_album', None)
                if album:
                    task.progress.album_title = (getattr(album, 'name', '') or
                                                  getattr(album, 'title', '') or '')
            page_arr = getattr(photo, 'page_arr', [])
            if isinstance(page_arr, list):
                task.progress.total_images = len(page_arr)
            elif hasattr(photo, '__len__'):
                task.progress.total_images = len(photo)
            task.progress.current_image = 0
            # 单章下载时 total_photos 可能为 0，设为 1 让进度条正常工作
            if task.progress.total_photos == 0:
                task.progress.total_photos = 1
            task._last_bytes = 0
            task._last_time = time.time()
            self._check_cancel()
            super().before_photo(photo)

        def after_photo(self, photo):
            task.progress.current_photo += 1
            self._recalc_percentage()
            _emit_event(task, 'progress')
            super().after_photo(photo)

        def before_image(self, image, img_save_path):
            self._check_cancel()
            super().before_image(image, img_save_path)

        def after_image(self, image, img_save_path):
            task.progress.current_image += 1
            # 记录实际下载目录（用于 ZIP 打包时精确定位）
            if not task._album_dir and img_save_path:
                task._album_dir = os.path.dirname(img_save_path)
            # 计算已下载大小
            try:
                if os.path.exists(img_save_path):
                    file_size = os.path.getsize(img_save_path)
                    task._last_bytes += file_size
            except Exception:
                file_size = 0

            task.progress.downloaded_mb = task._last_bytes / (1024 * 1024)

            # 计算速度
            now = time.time()
            elapsed = now - task._last_time
            if elapsed > 0.5:
                speed = task._last_bytes / elapsed
                if speed > 1024 * 1024:
                    task.progress.download_speed = f'{speed / (1024 * 1024):.1f} MB/s'
                else:
                    task.progress.download_speed = f'{speed / 1024:.0f} KB/s'
                task._last_bytes = 0
                task._last_time = now

            self._recalc_percentage()
            _emit_event(task, 'progress')
            super().after_image(image, img_save_path)

        def _recalc_percentage(self):
            if task.progress.total_photos > 0:
                photo_contrib = (task.progress.current_photo /
                                 task.progress.total_photos) * 100
                if task.progress.total_images > 0:
                    image_contrib = (task.progress.current_image /
                                     task.progress.total_images /
                                     task.progress.total_photos) * 100
                else:
                    image_contrib = 0
                task.progress.percentage = min(photo_contrib + image_contrib, 99.9)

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
            'cancel_requested': task.cancel_event.is_set(),
        })

    def restore_tasks(self):
        if self._db is None:
            return
        with self._lock:
            for task_id, record in self._db.load_download_tasks():
                status = record['status']
                task = DownloadTask(task_id, record['type'], record['jm_id'], extras=record['extras'])
                task._root = record['root']
                task._attempts = record['attempts']
                task._manifest = record['manifest']
                task._publish_attempts = record.get('publish_attempts', 0)
                task._format_options = record['format_options']
                if status in ('completed', 'failed', 'cancelled'):
                    if self._remove_stage(task):
                        self._db.remove_download_tasks([task_id])
                    continue
                self._tasks[task_id] = task
                if record['cancel_requested']:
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
                        task._root = str(Path(settings['download_dir']).resolve())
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
        download_dir = settings.get('download_dir') or ''
        if not download_dir or not os.path.isdir(download_dir):
            return False
        album = self._db.get_album(jm_id) if self._db else None
        if album:
            folder, archive = album.get('album_dir'), album.get('zip_path')
            has_folder = bool(folder and os.path.isdir(folder))
            has_valid_archive = bool(archive and os.path.isfile(archive) and zipfile.is_zipfile(archive))
            if not (has_folder or has_valid_archive):
                return False
            if self._db.download_is_partial(jm_id):
                return False
            return True
        found_zip = self._find_zip_by_prefix(os.path.join(download_dir, 'zip'), jm_id)
        if found_zip and zipfile.is_zipfile(found_zip):
            return True
        prefix = f'[JM{jm_id}]'
        try:
            return any(
                entry.name.startswith(prefix) and entry.is_dir() and any(
                    page.is_file() and page.suffix.lower() in ('.webp', '.jpg', '.png', '.jpeg', '.gif', '.bmp')
                    for page in entry.iterdir()
                )
                for entry in Path(download_dir).iterdir()
            )
        except OSError as error:
            _log.warning('检查 JM%s 下载目录失败: %s', jm_id, type(error).__name__)
            return False

    def _enqueue(self, kind, jm_id, extras, force: bool = False):
        from utils.upstream import parse_id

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

        metadata = {str(m['id']): m for m in meta or []
                    if isinstance(m, dict) and m.get('id') is not None and m.get('name')}
        ids = list(dict.fromkeys(map(str, jm_ids)))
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
                    manifest = prepare_download(stage, root, album, settings, self._db, task.type)
                    with self._lock:
                        self._check_task_cancelled(task)
                        task._manifest = manifest
                        task._publish_attempts = 1
                        self._journal(task, 'publishing')
                    self._publish(task, stage, root)
            else:
                with self._publish_lock:
                    self._publish(task, stage, root)
        except DownloadCancelledException:
            task.status = 'cancelled'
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
                _emit_event(task, 'status')
                self._on_task_done()
            finally:
                if self._db is not None:
                    self._db.close()

    def _publish(self, task, stage, root):
        manifest = task._manifest
        folder, archive, size = publish_download(stage, root, manifest)
        task.save_path = str(archive.parent if manifest['publish_zip'] else folder)
        task.progress.album_title = manifest['title']
        task.progress.downloaded_mb = size / (1024 * 1024)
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
                self._db.set_download_coverage(aid, manifest['album_complete'], manifest['archive_only'])
                self._db.set_album_tags(aid, manifest['tags'], 'site')
                self._db.set_album_metadata(aid, manifest)
                self._journal(task, 'completed')
        task.progress.percentage = 100.0
        task.status = 'completed'

    def get_task(self, task_id: str) -> Optional[DownloadTask]:
        with self._lock:
            return self._tasks.get(task_id)

    def list_tasks(self) -> list:
        with self._lock:
            return list(self._tasks.values())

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
        except OSError as error:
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
            return len(to_remove)

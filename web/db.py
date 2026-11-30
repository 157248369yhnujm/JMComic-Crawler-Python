"""本地漫画数据库封装 — SQLite WAL 模式，跨进程并发安全。"""

from contextlib import contextmanager
import json
import os
import re
import sqlite3
import threading
import time
import logging
import zipfile
from typing import Optional
from tag_manager import TagManagerMixin, validate_tags

_log = logging.getLogger('web.db')

_DB_DIR = os.path.join(os.path.dirname(__file__), 'data')
_DB_PATH = os.path.join(_DB_DIR, 'library.db')

_LOCAL_COVER_CACHE_DIR = os.path.join(os.path.dirname(__file__), 'cover_cache', 'local')


def _ensure_dir():
    os.makedirs(_DB_DIR, exist_ok=True)


class LibraryDB(TagManagerMixin):
    """SQLite 封装，所有方法线程安全。"""

    def __init__(self, db_path: str = _DB_PATH):
        _ensure_dir()
        self._db_path = db_path
        # 每个线程持有一个独立 sqlite3.Connection,SQLite WAL + 文件锁负责跨线程/跨进程互斥。
        # 避免了 Python 层 check_same_thread=True 的人工护栏在不同请求/工作线程间报错。
        self._local = threading.local()
        try:
            self._init()
        except sqlite3.Error:
            self.close()
            raise

    def _get_conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, 'conn', None)
        if conn is None:
            conn = sqlite3.connect(
                self._db_path,
                timeout=30.0,
                isolation_level=None,  # autocommit mode, use explicit transactions
                check_same_thread=False,  # 关掉 Python 护栏;并发安全由 SQLite WAL + 文件锁保证
            )
            try:
                conn.row_factory = sqlite3.Row
                self._setup_conn(conn)
            except sqlite3.Error:
                conn.close()
                raise
            self._local.conn = conn
        return conn

    @staticmethod
    def _setup_conn(conn: sqlite3.Connection):
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")

    def _init(self):
        conn = self._get_conn()
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS albums (
                album_id           TEXT PRIMARY KEY,
                title              TEXT NOT NULL,
                album_dir          TEXT NOT NULL,
                zip_path           TEXT,
                cover_cache_path   TEXT,
                image_count        INTEGER DEFAULT 0,
                chapter_count      INTEGER DEFAULT 1,
                total_size_bytes   INTEGER DEFAULT 0,
                mtime              REAL,
                created_at         REAL,
                updated_at         REAL,
                last_read_at       REAL
            )
        """)
        # 幂等迁移：旧库 albums 表无 last_read_at 列（最近阅读排序用），补加。
        # 存量行为 NULL = 未阅读；resync/upsert 不触碰该列，重扫磁盘不会清掉阅读记录。
        cols = {r[1] for r in conn.execute("PRAGMA table_info(albums)").fetchall()}
        if 'last_read_at' not in cols:
            conn.execute("ALTER TABLE albums ADD COLUMN last_read_at REAL")
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_albums_updated ON albums(updated_at)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chapters (
                album_id           TEXT NOT NULL,
                photo_id           TEXT NOT NULL,
                sort               TEXT NOT NULL,
                local_image_count  INTEGER DEFAULT 0,
                PRIMARY KEY (album_id, photo_id),
                FOREIGN KEY (album_id) REFERENCES albums(album_id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS download_history (
                album_id           TEXT PRIMARY KEY,
                last_downloaded_at REAL,
                task_id            TEXT,
                FOREIGN KEY (album_id) REFERENCES albums(album_id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS web_download_tasks (
                task_id TEXT PRIMARY KEY,
                record TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS web_download_coverage (
                album_id TEXT PRIMARY KEY REFERENCES albums(album_id) ON DELETE CASCADE,
                album_complete INTEGER NOT NULL,
                prefers_archive INTEGER NOT NULL DEFAULT 0
            )
        """)

        coverage_columns = {row[1] for row in conn.execute('PRAGMA table_info(web_download_coverage)')}
        if 'prefers_archive' not in coverage_columns:
            conn.execute('ALTER TABLE web_download_coverage ADD COLUMN prefers_archive INTEGER NOT NULL DEFAULT 0')

        # ── Photo meta cache (for reader numPages) ───────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS photo_cache (
                photo_id     TEXT PRIMARY KEY,
                album_id     TEXT,
                num_pages    INTEGER,
                photo_detail TEXT,
                cached_at    REAL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS album_cache (
                album_id  TEXT PRIMARY KEY,
                data      TEXT,
                cached_at REAL
            )
        """)

        # ── Album tags（标签系统）────────────────────────────────────────────────
        # source: 'site' 站内自动同步 / 'manual' 手动打标。两者互不覆盖：
        # 手动编辑只替换 manual 段，重扫/同步只写 site 段。
        conn.execute("""
            CREATE TABLE IF NOT EXISTS album_tags (
                album_id TEXT NOT NULL,
                tag_name TEXT NOT NULL,
                source   TEXT NOT NULL DEFAULT 'manual',
                PRIMARY KEY (album_id, tag_name, source),
                FOREIGN KEY (album_id) REFERENCES albums(album_id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_album_tags_name ON album_tags(tag_name)
        """)

        self._init_tag_manager(conn)

        # 幂等清理孤儿数据：download_history（老表无真实 FK）/ photo_cache / album_cache
        # 中 album_id 已不存在的行。每次启动执行，成本极低，防止删书后残留死数据。
        for tbl in ('download_history', 'photo_cache', 'album_cache'):
            conn.execute(
                f"DELETE FROM {tbl} WHERE album_id IS NOT NULL"
                " AND album_id NOT IN (SELECT album_id FROM albums)"
            )

    def _now(self) -> float:
        return time.time()

    # ── Album CRUD ──────────────────────────────────────────────────────────────

    def upsert_album(
        self,
        album_id: str,
        title: str,
        album_dir: str,
        zip_path: str | None = None,
        cover_cache_path: str | None = None,
        image_count: int = 0,
        chapter_count: int = 1,
        total_size_bytes: int = 0,
        mtime: float | None = None,
    ):
        now = self._now()
        conn = self._get_conn()
        conn.execute("""
            INSERT INTO albums
                (album_id, title, album_dir, zip_path, cover_cache_path,
                 image_count, chapter_count, total_size_bytes, mtime, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(album_id) DO UPDATE SET
                title              = excluded.title,
                album_dir          = CASE WHEN excluded.album_dir <> ''
                                          THEN excluded.album_dir
                                          ELSE albums.album_dir END,
                zip_path           = excluded.zip_path,
                cover_cache_path   = excluded.cover_cache_path,
                image_count       = excluded.image_count,
                chapter_count      = excluded.chapter_count,
                total_size_bytes  = excluded.total_size_bytes,
                mtime             = excluded.mtime,
                updated_at        = excluded.updated_at
        """, (album_id, title, album_dir, zip_path, cover_cache_path,
              image_count, chapter_count, total_size_bytes, mtime or now, now, now))

    def get_album(self, album_id: str) -> Optional[dict]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM albums WHERE album_id = ?", (album_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_album_by_title(self, title: str) -> Optional[dict]:
        """按标题反查专辑（删除兜底：reader 目录模式可能只传标题）。"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM albums WHERE title = ? LIMIT 1", (title,)
        ).fetchone()
        return dict(row) if row else None

    def get_album_photo_ids(self, album_id: str) -> list:
        """返回某专辑在 photo_cache 中的 photo_id 列表（删除时清理在线图缓存用）。"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT photo_id FROM photo_cache WHERE album_id = ?", (album_id,)
        ).fetchall()
        return [r['photo_id'] for r in rows]

    def album_exists(self, album_id: str) -> bool:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT 1 FROM albums WHERE album_id = ?", (album_id,)
        ).fetchone()
        return row is not None

    def delete_album(self, album_id: str):
        """删除专辑及其全部关联数据。

        显式清理所有关联表，不依赖 FK CASCADE：
        - chapters / album_tags 的 FK 在真实库中生效（新表），但显式删更稳（防旧表/迁移差异）
        - download_history 是老库建的表，无真实 FK（CREATE TABLE IF NOT EXISTS 不会补约束）→ 必须显式删
        - photo_cache / album_cache 设计上无 FK → 必须显式删
        """
        conn = self._get_conn()
        with self.transaction():
            conn.execute("DELETE FROM download_history WHERE album_id = ?", (album_id,))
            conn.execute("DELETE FROM photo_cache      WHERE album_id = ?", (album_id,))
            conn.execute("DELETE FROM album_cache      WHERE album_id = ?", (album_id,))
            conn.execute("DELETE FROM album_tags       WHERE album_id = ?", (album_id,))
            conn.execute("DELETE FROM chapters         WHERE album_id = ?", (album_id,))
            conn.execute("DELETE FROM albums           WHERE album_id = ?", (album_id,))

    def mark_album_read(self, album_id: str, read_at: float | None = None):
        """记录最近阅读时间（阅读器打开并加载成功时由前端上报打点）。

        album 不在库中时静默无操作（可能打开的是未下载的在读漫画），不影响打点流程。
        """
        conn = self._get_conn()
        conn.execute(
            "UPDATE albums SET last_read_at = ? WHERE album_id = ?",
            (read_at if read_at is not None else self._now(), album_id),
        )

    # ── Album tags（标签系统）───────────────────────────────────────────────────

    def set_album_tags(self, album_id: str, tags: list, source: str = 'site'):
        """全量替换某 source 段（'site' 站内自动 / 'manual' 手动）的标签。

        album 不在库中时静默跳过（album_tags 有 FK 约束，防插入报错）。
        """
        clean = validate_tags(tags or []) if source == 'manual' else [t for t in (tags or []) if isinstance(t, str)]
        conn = self._get_conn()
        with self.transaction():
            if self.album_exists(album_id):
                conn.executemany(
                    'INSERT OR IGNORE INTO tag_originals VALUES (?, ?, ?)',
                    [(album_id, t, source) for t in clean])
                conn.execute('DELETE FROM album_tags WHERE album_id=? AND source=?', (album_id, source))
                conn.executemany(
                    'INSERT OR IGNORE INTO album_tags (album_id, tag_name, source) VALUES (?, ?, ?)',
                    [(album_id, t, source) for t in clean])
                if source == 'manual':
                    conn.executemany('DELETE FROM tag_exclusions WHERE album_id=? AND tag_name=?',
                                     [(album_id, t) for t in clean])

    def replace_manual_tags(self, album_id: str, tags: list):
        """详情页/批量打标编辑用：全量替换手动标签，站内标签保留。"""
        self.set_album_tags(album_id, tags, 'manual')

    def add_tag_batch(self, album_ids: list, tags: list):
        validate_tags(tags)
        for aid in album_ids:
            current = self.get_album_tags(aid, 'manual')
            self.set_album_tags(aid, list(dict.fromkeys(current + tags)), 'manual')
            # Explicit additions restore all raw aliases of a previously excluded tag.
            rules = self._tag_rules()
            names = {self._resolve_tag(t, rules)[0] for t in tags}
            conn = self._get_conn()
            rows = conn.execute('SELECT tag_name FROM tag_exclusions WHERE album_id=?', (aid,)).fetchall()
            conn.executemany('DELETE FROM tag_exclusions WHERE album_id=? AND tag_name=?',
                             [(aid, r['tag_name']) for r in rows if self._resolve_tag(r['tag_name'], rules)[0] in names])

    def remove_tag_batch(self, album_ids: list, tags: list):
        """Exclude matching raw aliases without deleting source records."""
        validate_tags(tags)
        conn, rules = self._get_conn(), self._tag_rules()
        names = {self._resolve_tag(t, rules)[0] for t in tags}
        for aid in album_ids:
            rows = conn.execute('SELECT tag_name FROM album_tags WHERE album_id=?', (aid,)).fetchall()
            conn.executemany('INSERT OR IGNORE INTO tag_exclusions VALUES (?, ?)',
                             [(aid, r['tag_name']) for r in rows if self._resolve_tag(r['tag_name'], rules)[0] in names])

    def get_album_tags(self, album_id: str, source: str | None = None) -> list:
        if source is None:
            return self.tag_snapshot(album_id)[0].get(album_id, {}).get('tags', [])
        conn = self._get_conn()
        if source:
            rows = conn.execute(
                "SELECT tag_name FROM album_tags WHERE album_id = ? AND source = ?"
                " AND NOT EXISTS (SELECT 1 FROM tag_exclusions e WHERE e.album_id=album_tags.album_id"
                " AND e.tag_name=album_tags.tag_name) ORDER BY tag_name",
                (album_id, source)).fetchall()
        else:
            rows = conn.execute(
                "SELECT tag_name FROM album_tags WHERE album_id = ? ORDER BY tag_name",
                (album_id,)).fetchall()
        return [r['tag_name'] for r in rows]

    def get_all_album_tags(self) -> dict:
        """一次查询全部标签：{album_id: [tag_name, ...]}，书架列表聚合用。"""
        return {aid: info['tags'] for aid, info in self.tag_snapshot()[0].items()}

    def get_albums_missing_site_tags(self) -> list:
        """返回没有任何站内标签的 album_id 列表（标签同步任务用）。"""
        conn = self._get_conn()
        rows = conn.execute("""
            SELECT album_id FROM albums
            WHERE album_id NOT IN (
                SELECT DISTINCT album_id FROM album_tags WHERE source = 'site')
        """).fetchall()
        return [r['album_id'] for r in rows]

    def list_albums(self, sort_by: str = "updated_at", sort_order: str = "DESC") -> list[dict]:
        allowed_sorts = {"updated_at", "created_at", "title", "image_count", "total_size_bytes", "last_read_at"}
        if sort_by not in allowed_sorts:
            sort_by = "updated_at"
        order = "DESC" if sort_order.upper() == "DESC" else "ASC"
        conn = self._get_conn()
        rows = conn.execute(
            f"SELECT * FROM albums ORDER BY {sort_by} {order}"
        ).fetchall()
        return [dict(r) for r in rows]

    def list_albums_with_chapters(self, sort_by: str = "updated_at", sort_order: str = "DESC") -> list[dict]:
        """返回带章节聚合信息的 album 列表，等效于旧的 _list_local_albums。"""
        albums = self.list_albums(sort_by, sort_order)
        # 标签一次查全表聚合，避免逐本 N+1 查询
        tag_data, _ = self.tag_snapshot()
        archive_first = {row[0] for row in self._get_conn().execute(
            'SELECT album_id FROM web_download_coverage WHERE prefers_archive=1'
        )}
        for album in albums:
            album.update(tag_data.get(album["album_id"], {"tags": [], "tag_details": [], "tag_search": []}))
            chapters = self.list_chapters(album["album_id"])
            album["chapters"] = chapters
            album["chapter_prefixes"] = [c["sort"] for c in chapters]
            album["chapter_counts"] = {c["sort"]: c["local_image_count"] for c in chapters}
            album["chapter_count"] = len(chapters) or 1

            # 字段对齐:旧 _list_local_albums 用了 album_title,DB 用 title
            album["album_title"] = album.get("title") or ""

            # 字节 → MB,前端用 toFixed 不要崩
            size_bytes = album.get("total_size_bytes") or 0
            album["total_size_mb"] = round(size_bytes / (1024 * 1024), 2)

            # 校验 album_dir 物理存在:DISK 上不存在的目录一律视为空。
            # 解决"zip_delete_after=true 后 [JMxxx] 目录被删,DB 里仍残留 ghost path,
            # 导致 zip_only 算成 False,出现 '📦+📁' 假态"的问题。
            raw_dir = album.get("album_dir") or ""
            effective_dir = raw_dir if (raw_dir and os.path.isdir(raw_dir)) else ""
            album["album_dir_effective"] = effective_dir

            # 派生 has_zip / zip_only:全部基于 effective_dir 算,
            # ghost path 不会让"已删除的目录"误显示成"还存在"
            zip_path = album.get("zip_path") or ""
            # has_zip 必须校验文件真实存在：外部删了 zip 后不显示"📦 假态"
            album["has_zip"] = bool(zip_path) and os.path.isfile(zip_path)
            album["zip_only"] = album["has_zip"] and not effective_dir
            album["local_available"] = bool(effective_dir or album["has_zip"])
            album["prefer_zip"] = album["has_zip"] and (album["zip_only"] or album["album_id"] in archive_first)
            if not album["local_available"]:
                album["image_count"] = 0
                album["total_size_bytes"] = 0
                album["total_size_mb"] = 0
                album["chapter_counts"] = dict.fromkeys(album["chapter_prefixes"], 0)
        return albums

    # ── Chapter CRUD ────────────────────────────────────────────────────────────

    def add_chapter(self, album_id: str, photo_id: str, sort: str, local_image_count: int = 0):
        conn = self._get_conn()
        conn.execute("""
            INSERT INTO chapters (album_id, photo_id, sort, local_image_count)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(album_id, photo_id) DO UPDATE SET
                sort = excluded.sort,
                local_image_count = excluded.local_image_count
        """, (album_id, photo_id, sort, local_image_count))

    def add_chapters_batch(self, album_id: str, chapters: list[dict]):
        """批量写入章节，chapters 格式: [{"photo_id": ..., "sort": ..., "local_image_count": ...}]"""
        conn = self._get_conn()
        with self.transaction():
            conn.execute("DELETE FROM chapters WHERE album_id = ?", (album_id,))
            conn.executemany("""
                INSERT INTO chapters (album_id, photo_id, sort, local_image_count)
                VALUES (?, ?, ?, ?)
            """, [(album_id, ch["photo_id"], ch["sort"], ch.get("local_image_count", 0))
                  for ch in chapters])

    def list_chapters(self, album_id: str) -> list[dict]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM chapters WHERE album_id = ? ORDER BY sort",
            (album_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def clear_chapters(self, album_id: str):
        conn = self._get_conn()
        conn.execute("DELETE FROM chapters WHERE album_id = ?", (album_id,))

    @contextmanager
    def transaction(self):
        conn = self._get_conn()
        if conn.in_transaction:
            yield
            return
        conn.execute('BEGIN IMMEDIATE')
        try:
            yield
            conn.execute('COMMIT')
        except BaseException:
            conn.execute('ROLLBACK')
            raise

    def save_download_task(self, task_id, record):
        self._get_conn().execute("""
            INSERT INTO web_download_tasks (task_id, record) VALUES (?, ?)
            ON CONFLICT(task_id) DO UPDATE SET record = excluded.record
        """, (task_id, json.dumps(record, ensure_ascii=False)))

    def load_download_tasks(self):
        rows = self._get_conn().execute('SELECT task_id, record FROM web_download_tasks ORDER BY rowid')
        for task_id, record in rows.fetchall():
            try:
                yield task_id, json.loads(record)
            except (ValueError, TypeError):
                _log.warning('无法读取下载任务 %s 的记录', task_id)

    def remove_download_tasks(self, task_ids):
        self._get_conn().executemany('DELETE FROM web_download_tasks WHERE task_id = ?',
                                   [(task_id,) for task_id in task_ids])

    def set_download_coverage(self, album_id, album_complete, prefers_archive=False):
        self._get_conn().execute("""
            INSERT INTO web_download_coverage (album_id, album_complete, prefers_archive) VALUES (?, ?, ?)
            ON CONFLICT(album_id) DO UPDATE SET
                album_complete = MAX(album_complete, excluded.album_complete),
                prefers_archive = excluded.prefers_archive
        """, (album_id, int(album_complete), int(prefers_archive)))

    def download_is_partial(self, album_id):
        result = self._get_conn().execute(
            'SELECT album_complete FROM web_download_coverage WHERE album_id=?', (album_id,)
        ).fetchone()
        return result is not None and not result[0]

    # ── Download history ───────────────────────────────────────────────────────

    def is_downloaded(self, album_id: str) -> bool:
        return self.album_exists(album_id)

    def mark_downloaded(self, album_id: str, task_id: str | None = None):
        now = self._now()
        conn = self._get_conn()
        conn.execute("""
            INSERT INTO download_history (album_id, last_downloaded_at, task_id)
            VALUES (?, ?, ?)
            ON CONFLICT(album_id) DO UPDATE SET
                last_downloaded_at = excluded.last_downloaded_at,
                task_id            = excluded.task_id
        """, (album_id, now, task_id))

    # ── Resync from filesystem ──────────────────────────────────────────────────

    def resync_from_filesystem(self, download_dir: str, progress_callback=None):
        """扫描 download_dir，将所有漫画同步到 DB。线程安全。"""
        if not download_dir or not os.path.isdir(download_dir):
            _log.warning(f"resync_from_filesystem: 目录不存在 {download_dir}")
            return 0

        zip_dir = os.path.join(download_dir, 'zip')
        scanned_ids = set()
        known_dirs = {
            os.path.realpath(row['album_dir']): row['album_id']
            for row in self.list_albums() if row['album_dir'] and row['album_id']
        }
        try:
            with os.scandir(download_dir) as scan:
                entries = sorted(e.name for e in scan if e.is_dir(follow_symlinks=False)
                                 and e.name not in ('zip', '.jmcomic-staging'))
        except OSError as error:
            _log.warning('书架目录无法读取: %s', type(error).__name__)
            return 0

        for name in entries:
            path = os.path.join(download_dir, name)
            found = self._scan_album_dir(path, name, known_dirs.get(os.path.realpath(path)))
            if found:
                self._save_scanned_album(found)
                scanned_ids.add(found['album_id'])
                if progress_callback:
                    progress_callback(found['album_id'], name)

        try:
            with os.scandir(zip_dir) as scan:
                archives = sorted(e.name for e in scan if e.is_file(follow_symlinks=False)
                                  and e.name.endswith('.zip'))
        except FileNotFoundError:
            archives = []
        except OSError as error:
            _log.warning('书架 ZIP 目录无法读取: %s', type(error).__name__)
            archives = []
        for name in archives:
            match = re.search(r'JM(\d+)', name)
            if not match or match[1] in scanned_ids:
                continue
            aid = match[1]
            found = self._scan_album_zip(os.path.join(zip_dir, name), name, aid)
            if found:
                self._save_scanned_album(found)
                scanned_ids.add(aid)
                if progress_callback:
                    progress_callback(aid, name)
        return len(scanned_ids)

    def _save_scanned_album(self, album):
        aid = album['album_id']
        detected = {chapter['sort']: chapter for chapter in album.pop('chapters', [])}
        with self.transaction():
            previous = self.get_album(aid)
            if previous:
                album['title'] = previous['title']
                for chapter in self.list_chapters(aid):
                    sort = chapter['sort']
                    if sort in detected:
                        chapter['local_image_count'] = detected[sort]['local_image_count']
                    else:
                        chapter['local_image_count'] = 0
                    detected[sort] = chapter
            self.upsert_album(**album)
            if detected:
                self.add_chapters_batch(aid, list(detected.values()))

    def resync_album(self, album_id: str, download_dir: str):
        existing = self.get_album(album_id)
        found = self._find_album_in_fs(album_id, download_dir, existing)
        if found:
            self._save_scanned_album(found)
        return bool(found)

    def _find_album_in_fs(self, album_id: str, download_dir: str, existing: dict | None) -> dict | None:
        """根据 album_id 查找对应目录或 ZIP，返回 album_data dict。"""
        # 先尝试精确目录名
        if existing:
            title = existing.get("title", "")
            safe_title = self._safe_filename(title)
            candidate = os.path.join(download_dir, f"[JM{album_id}] {safe_title}")
            if os.path.isdir(candidate):
                return self._scan_album_dir(candidate, os.path.basename(candidate))
            # 尝试 ZIP
            zip_dir = os.path.join(download_dir, 'zip')
            zip_path = self._find_zip_by_prefix(zip_dir, album_id)
            if zip_path:
                return self._scan_album_zip(zip_path, os.path.basename(zip_path), album_id)

        # 模糊匹配
        zip_dir = os.path.join(download_dir, 'zip')
        zip_path = self._find_zip_by_prefix(zip_dir, album_id)
        if zip_path:
            return self._scan_album_zip(zip_path, os.path.basename(zip_path), album_id)

        # 扫描顶层目录
        try:
            with os.scandir(download_dir) as scan:
                for entry in scan:
                    if not entry.is_dir() or entry.name == 'zip':
                        continue
                    if re.search(rf'JM{album_id}', entry.name):
                        return self._scan_album_dir(entry.path, entry.name)
        except OSError:
            pass

        return None

    def _scan_album_dir(self, entry_path: str, entry_name: str, known_id=None) -> dict | None:
        """扫描一个漫画目录，返回 album_data dict（含 chapters）。"""
        images = []
        total_size = 0
        latest_mtime = 0.0
        chapter_prefixes = set()
        chapter_counts = {}

        try:
            with os.scandir(entry_path) as it:
                for fentry in it:
                    if not fentry.is_file():
                        continue
                    try:
                        st = fentry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    f = fentry.name
                    ext = f.rsplit('.', 1)[-1].lower() if '.' in f else ''
                    if ext not in ('jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp'):
                        continue
                    images.append(f)
                    total_size += st.st_size
                    if st.st_mtime > latest_mtime:
                        latest_mtime = st.st_mtime
                    if '_' in f:
                        prefix = f.split('_')[0]
                        if prefix.isdigit() and len(prefix) == 3:
                            chapter_prefixes.add(prefix)
                            chapter_counts[prefix] = chapter_counts.get(prefix, 0) + 1
        except OSError as e:
            _log.warning(f"扫描 {entry_path} 失败: {e}")
            return None

        if not images:
            return None

        aid_match = re.search(r'JM(\d+)', entry_name)
        album_id = known_id or (aid_match.group(1) if aid_match else None)

        if not album_id:
            for img in images[:5]:
                m = re.search(r'JM(\d+)', img)
                if m:
                    album_id = m.group(1)
                    break

        # 拿不到 album_id 时不入库(避免 SQLite NULL 主键孤儿记录)。
        # 历史现象:dir_rule=Bd/Atitle 生成的目录名不含 [JMxxx] 前缀,
        # 若 entry_name 与图片名都不含 JM 数字,album_id 会是 None,
        # 写入后与同 cover 的合法记录形成两条独立行,书架显示重复。
        if not album_id:
            _log.info(f"_scan_album_dir: 跳过 {entry_name} (无 JM 数字,无法定位 album_id)")
            return None

        title = re.sub(r'^\[JM\d+\]\s*', '', entry_name)
        download_dir = os.path.dirname(entry_path)
        zip_path = None
        if album_id:
            zip_path = self._find_zip_by_prefix(os.path.join(download_dir, 'zip'), album_id)

        cover_cache_path = None
        if album_id:
            cover_cache_path = os.path.join(_LOCAL_COVER_CACHE_DIR, f'{album_id}.png')

        first_image = sorted(images)[0]
        first_image_path = os.path.join(entry_path, first_image)
        # 顺手写封面缓存
        if album_id and not os.path.exists(cover_cache_path):
            ext = first_image.rsplit('.', 1)[-1].lower() if '.' in first_image else ''
            if ext in ('jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp'):
                try:
                    with open(first_image_path, 'rb') as src, open(cover_cache_path, 'wb') as dst:
                        dst.write(src.read())
                except Exception:
                    cover_cache_path = None

        chapters = []
        for prefix in sorted(chapter_prefixes):
            chapters.append({
                "photo_id": prefix,
                "sort": prefix,
                "local_image_count": chapter_counts.get(prefix, 0),
            })

        return {
            "album_id": album_id,
            "title": title,
            "album_dir": entry_path,
            "zip_path": zip_path,
            "cover_cache_path": cover_cache_path,
            "image_count": len(images),
            "chapter_count": len(chapter_prefixes) or 1,
            "total_size_bytes": total_size,
            "mtime": latest_mtime,
            "chapters": chapters,
        }

    def _scan_album_zip(self, zip_path: str, zip_name: str, album_id: str) -> dict | None:
        """扫描一个 ZIP 文件，返回 album_data dict（含 chapters）。"""
        try:
            mtime = os.path.getmtime(zip_path)
            total_size = os.path.getsize(zip_path)
        except OSError:
            return None

        ch_prefixes = []
        ch_counts = {}
        total_images = 0

        try:
            with zipfile.ZipFile(zip_path, 'r') as zf:
                for f in zf.namelist():
                    if '_' not in f:
                        continue
                    prefix = f.split('_')[0]
                    if prefix.isdigit():
                        if prefix not in ch_prefixes:
                            ch_prefixes.append(prefix)
                        ch_prefixes.sort()
                        ch_counts[prefix] = ch_counts.get(prefix, 0) + 1
                        total_images += 1
        except Exception as e:
            _log.warning(f"扫描 ZIP {zip_path} 失败: {e}")
            return None

        title = re.sub(r'^\[JM\d+\]\s*', '', zip_name)
        title = re.sub(r'\.zip$', '', title)

        cover_cache_path = os.path.join(_LOCAL_COVER_CACHE_DIR, f'{album_id}.png')
        # 顺手写封面缓存
        if not os.path.exists(cover_cache_path):
            try:
                with zipfile.ZipFile(zip_path, 'r') as zf:
                    for fname in sorted(zf.namelist()):
                        if '_' in fname:
                            ext = fname.rsplit('.', 1)[-1].lower() if '.' in fname else ''
                            if ext in ('jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp'):
                                img_data = zf.read(fname)
                                with open(cover_cache_path, 'wb') as cf:
                                    cf.write(img_data)
                                break
            except Exception:
                pass

        chapters = []
        for prefix in sorted(ch_prefixes):
            chapters.append({
                "photo_id": prefix,
                "sort": prefix,
                "local_image_count": ch_counts.get(prefix, 0),
            })

        return {
            "album_id": album_id,
            "title": title,
            "album_dir": "",
            "zip_path": zip_path,
            "cover_cache_path": cover_cache_path if os.path.exists(cover_cache_path) else None,
            "image_count": total_images,
            "chapter_count": len(ch_prefixes) or 1,
            "total_size_bytes": total_size,
            "mtime": mtime,
            "chapters": chapters,
        }

    @staticmethod
    def _find_zip_by_prefix(zip_dir: str, album_id: str) -> str | None:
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

    @staticmethod
    def _find_album_dir_in_fs(download_dir: str, album_id: str) -> str | None:
        """扫 download_dir 顶层,匹配 [JM{album_id}] 前缀的目录,返回完整路径,否则 None。"""
        if not download_dir or not os.path.isdir(download_dir):
            return None
        prefix = f'[JM{album_id}]'
        try:
            for entry in os.listdir(download_dir):
                if not entry.startswith(prefix):
                    continue
                full = os.path.join(download_dir, entry)
                if os.path.isdir(full):
                    return full
        except OSError:
            pass
        return None

    @staticmethod
    def _safe_filename(title: str) -> str:
        import re as _re
        return _re.sub(r'[/\\:*?"<>|]', '_', title)

    # ── Integrity ───────────────────────────────────────────────────────────────

    def integrity_check(self) -> bool:
        """启动时检查 DB 完整性，损坏则重建。"""
        try:
            conn = self._get_conn()
            result = conn.execute("PRAGMA integrity_check").fetchone()
            if result and result[0] == 'ok':
                return True
            _log.error('数据库完整性检查失败')
            return False
        except Exception as e:
            _log.error(f"数据库检查异常: {e}")
            return False

    def close(self):
        # 只关闭当前线程持有的 Connection。其它线程持有的 conn 由各自的请求/worker 生命周期管理。
        conn = getattr(self._local, 'conn', None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

    # ── Photo meta cache ────────────────────────────────────────────────────────

    def get_photo_cache(self, photo_id: str) -> Optional[dict]:
        """返回 {'num_pages': int, 'photo_detail': dict} 或 None。"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT num_pages, photo_detail FROM photo_cache WHERE photo_id = ?",
            (photo_id,)
        ).fetchone()
        if not row:
            return None
        import json
        detail = None
        if row['photo_detail']:
            try:
                detail = json.loads(row['photo_detail'])
            except Exception:
                pass
        return {'num_pages': row['num_pages'], 'photo_detail': detail}

    def set_photo_cache(self, photo_id: str, album_id: str | None, num_pages: int,
                       photo_detail: dict | None = None):
        import json
        now = self._now()
        detail_json = json.dumps(photo_detail, ensure_ascii=False) if photo_detail else None
        conn = self._get_conn()
        conn.execute("""
            INSERT INTO photo_cache (photo_id, album_id, num_pages, photo_detail, cached_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(photo_id) DO UPDATE SET
                album_id     = excluded.album_id,
                num_pages    = excluded.num_pages,
                photo_detail = excluded.photo_detail,
                cached_at    = excluded.cached_at
        """, (photo_id, album_id, num_pages, detail_json, now))

    # ── Album detail cache ──────────────────────────────────────────────────────

    def get_album_cache(self, album_id: str) -> Optional[dict]:
        """返回缓存的 album_data dict 或 None。"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT data FROM album_cache WHERE album_id = ?",
            (album_id,)
        ).fetchone()
        if not row or not row['data']:
            return None
        import json
        try:
            return json.loads(row['data'])
        except Exception:
            return None

    def set_album_cache(self, album_id: str, data: dict):
        import json
        now = self._now()
        conn = self._get_conn()
        conn.execute("""
            INSERT INTO album_cache (album_id, data, cached_at)
            VALUES (?, ?, ?)
            ON CONFLICT(album_id) DO UPDATE SET
                data      = excluded.data,
                cached_at = excluded.cached_at
        """, (album_id, json.dumps(data, ensure_ascii=False), now))


# ── 全局单例 ──────────────────────────────────────────────────────────────────

_db_instance: LibraryDB | None = None
_db_lock = threading.Lock()


def get_db() -> LibraryDB:
    global _db_instance
    with _db_lock:
        if _db_instance is None:
            _db_instance = LibraryDB()
        return _db_instance

"""本地漫画管理 API — 扫描下载目录、本地文件优先读取、ZIP 回退"""

import logging
import os
import io
import re
import time
import hashlib
import zipfile
import threading
import traceback
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from flask import Blueprint, request, jsonify, send_file, current_app, make_response

from cache_files import atomic_cache_write, schedule_cache_sweep
from zip_cache import borrow_archive, replace_archive
from utils.local_images import (
    ARCHIVE_READ_ERRORS, IMAGE_SUFFIXES, archive_image_names, group_chapter_images, image_sort_key, is_image_name,
)
from utils.security import normalize_under, safe_join, UnsafePathError
from utils.responses import ok, err
from utils.upstream import parse_id, source_error

_log = logging.getLogger('web.api_local')

local_bp = Blueprint('local', __name__)

# ========== 专辑元数据缓存（减少 JM API 调用） ==========
# 结构: {album_id: {"title": str, "episodes": [{"photo_id":..., "sort":...}, ...], "ts": float}}
_album_meta_cache = OrderedDict()
_cache_lock = threading.Lock()
_CACHE_TTL = 3600  # 缓存1小时

# ========== Photo 详情缓存（在线看图：同章节翻页不再重复打 JM API） ==========
_photo_detail_cache = OrderedDict()
_photo_detail_cache_lock = threading.Lock()
_PHOTO_DETAIL_CACHE_MAX = 128


def _get_cached_photo_detail(photo_id: str):
    """内存 LRU：photo_id → {page_arr, scramble_id, data_original_domain, query_params}"""
    with _photo_detail_cache_lock:
        if photo_id not in _photo_detail_cache:
            return None
        _photo_detail_cache.move_to_end(photo_id)
        return _photo_detail_cache[photo_id]


def _cache_photo_detail(photo_id: str, detail: dict):
    with _photo_detail_cache_lock:
        _photo_detail_cache[photo_id] = detail
        _photo_detail_cache.move_to_end(photo_id)
        while len(_photo_detail_cache) > _PHOTO_DETAIL_CACHE_MAX:
            _photo_detail_cache.popitem(last=False)


# ========== 本地封面缓存（避免每次重新解压 ZIP） ==========
_LOCAL_COVER_CACHE_ROOT = os.path.join(os.path.dirname(__file__), '..', 'cover_cache')
LOCAL_COVER_CACHE_DIR = os.path.join(_LOCAL_COVER_CACHE_ROOT, 'local')

# ========== 在线看图解扰图磁盘缓存（避免重复 下载+解扰；7 天自动清理） ==========
ONLINE_IMG_CACHE_DIR = os.path.join(_LOCAL_COVER_CACHE_ROOT, 'online')


def _get_online_image_cache_path(photo_id: str, page_index: int) -> str:
    # photo_id / page_index 均为数字，文件名安全
    return os.path.join(ONLINE_IMG_CACHE_DIR, f'{photo_id}_{page_index}.png')

# ========== 在线看图并发闸门 ==========
# 解扰是 CPU 密集(PIL)操作。闸门只限制「解扰+写缓存」的并发数量（网络下载保持并发，
# 串行下载反而拖慢首图）；防止多标签突发把 CPU 打满、拖慢 API/缓存等快速请求。
# 磁盘缓存命中路径（缓存已存在）不走此闸门。
# 并发度取 4~8（按 CPU 核数）：固定 2 太紧，多标签冷加载时所有未缓存图片都排长队，
# 浏览器侧持连接的请求全部停滞，放大“图片加载失败”的观感。
_online_img_sem = threading.Semaphore(max(4, min(8, os.cpu_count() or 4)))

# 并发首载去重：同一 album/photo 的缓存未命中段只允许 1 个线程打 JM API，
# 避免同专辑/同章节多标签并发首载时重复请求。
_fetch_locks = {}
_fetch_locks_lock = threading.Lock()


@contextmanager
def _detail_fetch_lock(kind, entity_id):
    key = (kind, str(entity_id))
    with _fetch_locks_lock:
        entry = _fetch_locks.setdefault(key, [threading.Lock(), 0])
        entry[1] += 1
    lock = entry[0]
    acquired = lock.acquire(timeout=30)
    try:
        if not acquired:
            _log.warning('%s %s 元数据请求等待超时', kind, entity_id)
        yield
    finally:
        if acquired:
            lock.release()
        with _fetch_locks_lock:
            entry[1] -= 1
            if not entry[1]:
                del _fetch_locks[key]


# ========== 专辑列表缓存（避免每次刷新页面都全量扫描目录） ==========
# 已迁移至 SQLite DB，代码简化。

# ========== 与 api_cover 共享的封面 exists-map ==========
from routes.api_cover import _cover_exists_from_path, _cover_exists_clear  # noqa: E402


def _get_local_cover_cache_path(album_id):
    # LOCAL_COVER_CACHE_DIR 由 create_app 启动时一次性 mkdir；省掉每次请求的 syscall
    clean_aid = parse_id(album_id)
    return safe_join(LOCAL_COVER_CACHE_DIR, f'{clean_aid}.png')


def invalidate_local_cache():
    """已废弃，保留给旧代码兼容。DB 天然跨进程，无需手动失效。"""
    pass


def _directory_chapters(directory):
    if not directory:
        return {}
    try:
        with os.scandir(directory) as entries:
            return group_chapter_images(entry.name for entry in entries
                                        if is_image_name(entry.name) and entry.is_file(follow_symlinks=False))
    except OSError as error:
        _log.warning('无法读取本地章节: %s', type(error).__name__)
        return {}


def _archive_chapters(path):
    if not path:
        return {}
    with borrow_archive(path) as archive:
        return group_chapter_images(archive_image_names(archive)) if archive else {}


def _archive_preference(album_id):
    library = current_app.config.get('library_db')
    if library and library.download_prefers_archive(album_id):
        return True, library.directory_chapter_overrides(album_id)
    return False, set()


def _choose_chapter_images(directory, archive, sort, archive_first):
    first, second = (archive, directory) if archive_first else (directory, archive)
    return first.get(sort) or second.get(sort, [])


def _zip_page(data, filename, stat, path):
    response = make_response(send_file(io.BytesIO(data), download_name=os.path.basename(filename),
                                       conditional=False))
    response.headers['Cache-Control'] = 'public, max-age=86400, must-revalidate'
    revision = f'{path}|{stat.st_ino}|{stat.st_mtime_ns}|{stat.st_size}'
    response.set_etag(hashlib.md5(f'{revision}|{filename}'.encode()).hexdigest())
    return response.make_conditional(request)


def _get_download_dir():
    from option_builder import load_settings
    from config import DEFAULT_SETTINGS, SETTINGS_FILE
    settings = load_settings(SETTINGS_FILE)
    return settings.get('download_dir') or DEFAULT_SETTINGS['download_dir']


def _find_album_dir(album_title: str, album_id=None) -> str | None:
    """根据 album title 查找本地目录（精确 + 模糊匹配）"""
    download_dir = _get_download_dir()
    if not download_dir or not os.path.isdir(download_dir):
        return None

    library = current_app.config.get('library_db')
    registered = library.get_album(str(album_id)) if library and album_id else None
    if registered:
        saved_dir = registered.get('album_dir')
        if (saved_dir and not os.path.islink(saved_dir) and os.path.isdir(saved_dir)
                and os.path.dirname(os.path.realpath(saved_dir)) == os.path.realpath(download_dir)
                and os.path.basename(saved_dir) not in _RESERVED_DOWNLOAD_DIRS):
            return saved_dir
    candidate = normalize_under(download_dir, album_title) if album_title else None
    if (candidate and os.path.dirname(candidate) == os.path.realpath(download_dir)
            and os.path.basename(candidate) not in _RESERVED_DOWNLOAD_DIRS
            and os.path.isdir(candidate) and not (registered and registered.get('album_dir'))):
        return candidate

    try:
        for entry in os.listdir(download_dir):
            if entry in ('zip', '.jmcomic-staging'):
                continue
            entry_path = normalize_under(download_dir, entry)
            if not entry_path or not os.path.isdir(entry_path):
                continue
            if album_id and entry.startswith(f'[JM{album_id}]'):
                return entry_path
            if not registered and album_title and (album_title in entry or entry in album_title):
                return entry_path
    except OSError as e:
        _log.warning(f'扫描 {download_dir} 失败: {e}')

    return None


# ========== ZIP 查找结果短 TTL 缓存 ==========
# 避免每张图/每章都全量 listdir zip 目录（本地库可上千个 ZIP，多标签阅读器翻页
# 会产生目录扫描风暴）。键 (album_id, zip_dir_mtime)：zip 目录 mtime 变化
# （下载完成新增 ZIP）自动失效。
_zip_find_cache = {}
_zip_find_cache_lock = threading.Lock()
_ZIP_FIND_TTL = 60
_ZIP_FIND_MAX = 4096


def _find_zip_for_album(album_id: str, album_title: str) -> str | None:
    """查找对应 album 的 ZIP 文件（结果短 TTL 缓存）"""
    album_id = str(album_id)
    download_dir = _get_download_dir()
    if not download_dir:
        return None

    zip_dir = os.path.join(download_dir, 'zip')
    if os.path.islink(zip_dir):
        return None
    try:
        zip_dir_mtime = os.stat(zip_dir).st_mtime_ns if os.path.isdir(zip_dir) else 0
    except OSError:
        zip_dir_mtime = 0
    from db import LibraryDB
    library = current_app.config.get('library_db')
    record = library.get_album(album_id) if library else None
    registered = record.get('zip_path') if record else None
    if (registered and not os.path.islink(registered) and os.path.isfile(registered)
            and os.path.dirname(os.path.realpath(registered)) == os.path.realpath(zip_dir)):
        return registered

    cache_key = (os.path.abspath(zip_dir), album_id, zip_dir_mtime)
    with _zip_find_cache_lock:
        hit = _zip_find_cache.get(cache_key)
        if hit is not None and time.time() - hit[1] < _ZIP_FIND_TTL:
            if hit[0] is None or os.path.isfile(hit[0]):
                return hit[0]

    zip_path = LibraryDB._find_zip_by_prefix(zip_dir, album_id)

    with _zip_find_cache_lock:
        _zip_find_cache[cache_key] = (zip_path, time.time())
        if len(_zip_find_cache) > _ZIP_FIND_MAX:
            oldest_key = min(_zip_find_cache.items(), key=lambda kv: kv[1][1])[0]
            _zip_find_cache.pop(oldest_key, None)
    return zip_path


def _get_cached_album_meta(album_id: str):
    with _cache_lock:
        entry = _album_meta_cache.get(album_id)
        if entry is None:
            return None
        if time.monotonic() - entry['ts'] >= _CACHE_TTL:
            _album_meta_cache.pop(album_id)
            return None
        _album_meta_cache.move_to_end(album_id)
        return entry


def _cache_album_meta(album_id: str, album_title: str, episodes: list):
    with _cache_lock:
        _album_meta_cache[album_id] = {'title': album_title, 'episodes': episodes, 'ts': time.monotonic()}
        _album_meta_cache.move_to_end(album_id)
        if len(_album_meta_cache) > 1024:
            _album_meta_cache.popitem(last=False)


def _fetch_album_meta(album_id: str):
    """获取并缓存专辑元数据（album_title + episode list with sort）"""
    cached = _get_cached_album_meta(album_id)
    if cached:
        return cached['title'], cached['episodes']

    # 并发首载去重：同 album 并发请求只打 1 次 JM API（double-check 后加锁）。
    # 锁内是 JM API 网络调用（重试+域名回退可能持续数十秒），等待方最多等 30s，
    # 超时后放弃去重直接请求——多标签场景不会被同 key 的慢请求永久卡死。
    with _detail_fetch_lock('album', album_id):
        cached = _get_cached_album_meta(album_id)
        if cached:
            return cached['title'], cached['episodes']

        # 优先读 SQLite album_cache（详情页访问过则已持久化，毫秒级，免 JM API 与锁等待）
        try:
            library = current_app.config.get('library_db')
            cached_album = library.get_album_cache(str(album_id)) if library else None
            if cached_album:
                c_title = cached_album.get('name') or ''
                c_eps = []
                for ep in (cached_album.get('episode_list') or []):
                    pid = str(ep.get('photo_id') or '')
                    if pid:
                        c_eps.append({
                            'photo_id': pid,
                            'sort': str(ep.get('sort') or '0').zfill(3),
                        })
                if c_title and c_eps:
                    _cache_album_meta(album_id, c_title, c_eps)
                    return c_title, c_eps
        except Exception:
            pass

        from services import jm_client_manager
        client = jm_client_manager.get_public_client()
        album = client.get_album_detail(album_id)
        if not album:
            return '', []

        album_title = getattr(album, 'name', '') or getattr(album, 'title', '') or ''
        raw_episodes = getattr(album, 'episode_list', []) or []
        episodes = []
        for ep in raw_episodes:
            pid = ep[0] if isinstance(ep, (list, tuple)) else ep.get('photo_id', '')
            sort_val = ep[1] if isinstance(ep, (list, tuple)) and len(ep) > 1 else ep.get('sort', '0')
            episodes.append({
                'photo_id': str(pid) if pid else '',
                'sort': str(sort_val or '0').zfill(3),
            })

        _cache_album_meta(album_id, album_title, episodes)
        return album_title, episodes


def _fetch_photo_detail_online(photo_id: str):
    """在线看图路径获取章节详情（page_arr/scramble_id/域名），带内存 LRU；复用共享公共 client。"""
    cached = _get_cached_photo_detail(photo_id)
    if cached is not None:
        return cached

    # 并发首载去重：同 photo 并发请求只打 1 次 JM API（double-check 后加锁）。
    # 锁内是 JM API 网络调用，等待方最多等 30s，超时后放弃去重直接请求。
    with _detail_fetch_lock('photo', photo_id):
        cached = _get_cached_photo_detail(photo_id)
        if cached is not None:
            return cached

        from services import jm_client_manager
        client = jm_client_manager.get_public_client()
        photo = client.get_photo_detail(photo_id, fetch_album=False)
        if not photo:
            return None

        detail = {
            'page_arr': list(getattr(photo, 'page_arr', []) or []),
            'scramble_id': getattr(photo, 'scramble_id', '220980'),
            'data_original_domain': getattr(photo, 'data_original_domain', None),
            'data_original_query_params': getattr(photo, 'data_original_query_params', '') or '',
        }
        _cache_photo_detail(photo_id, detail)
        return detail


def _list_local_albums():
    """扫描下载目录，返回所有本地已有的 album 信息"""
    download_dir = _get_download_dir()
    if not download_dir or not os.path.isdir(download_dir):
        return []

    albums = []
    # 顶层用 scandir：拿到 is_dir 后省去 os.path.isdir 调用
    try:
        with os.scandir(download_dir) as top_it:
            entries = [e.name for e in top_it if e.is_dir() and e.name not in ('zip', '.jmcomic-staging')]
    except OSError as e:
        _log.warning(f'扫描 {download_dir} 失败: {e}')
        return []

    for entry in sorted(entries):
        entry_path = os.path.join(download_dir, entry)

        images = []
        total_size = 0
        chapter_prefixes = set()
        chapter_counts = {}  # 每章节图片数
        latest_mtime = None  # 一次 scandir 同时收集 mtime

        # scandir 一次性拿到 is_file + stat，单次 syscall/文件
        try:
            with os.scandir(entry_path) as fs_it:
                for fentry in fs_it:
                    try:
                        st = fentry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if not fentry.is_file():
                        continue
                    st_mtime = st.st_mtime
                    if latest_mtime is None or st_mtime > latest_mtime:
                        latest_mtime = st_mtime
                    f = fentry.name
                    ext = f.rsplit('.', 1)[-1].lower() if '.' in f else ''
                    if ext in ('jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp'):
                        images.append(f)
                        total_size += st.st_size
                        if '_' in f:
                            prefix = f.split('_')[0]
                            if prefix.isdigit() and len(prefix) == 3:
                                chapter_prefixes.add(prefix)
                                chapter_counts[prefix] = chapter_counts.get(prefix, 0) + 1
        except OSError as e:
            _log.warning(f'扫描 {entry_path} 失败: {e}')

        if not images:
            continue

        # 从目录名/文件名提取 album_id
        aid_match = re.search(r'JM(\d+)', entry)
        album_id = aid_match.group(1) if aid_match else None

        if not album_id:
            for img in images[:5]:
                aid_match2 = re.search(r'JM(\d+)', img)
                if aid_match2:
                    album_id = aid_match2.group(1)
                    break

        # 检查 ZIP
        has_zip = False
        if album_id:
            has_zip = _find_zip_for_album(album_id, entry) is not None

        # latest_mtime 即为该目录 mtime（已覆盖到子文件最大值，无需再 stat 目录）
        first_image = sorted(images)[0] if images else None

        # 顺手预写 cover_cache/local/<aid>.png：与 zip 分支策略一致，避免下次再 listdir 找首图
        if album_id and first_image:
            cache_path = _get_local_cover_cache_path(album_id)
            if not _cover_exists_from_path(cache_path):
                ext = first_image.rsplit('.', 1)[-1].lower() if '.' in first_image else ''
                if ext in ('jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp'):
                    try:
                        src_path = os.path.join(entry_path, first_image)
                        with open(src_path, 'rb') as src:
                            atomic_cache_write(cache_path, src.read())
                    except Exception:
                        pass

        albums.append({
            'album_title': entry,
            'album_id': album_id,
            'image_count': len(images),
            'chapter_count': len(chapter_prefixes) if chapter_prefixes else 1,
            'total_size_bytes': total_size,
            'total_size_mb': round(total_size / (1024 * 1024), 2),
            'chapter_prefixes': sorted(list(chapter_prefixes)),
            'chapter_counts': {k: chapter_counts.get(k, 0) for k in sorted(chapter_prefixes)},
            'has_zip': has_zip,
            'first_image': first_image,
            'mtime': latest_mtime or 0.0,
        })

    # ZIP-only albums（跳过已有对应文件夹的）
    zip_dir = os.path.join(download_dir, 'zip')
    if os.path.isdir(zip_dir):
        # 先收集已有 album 的 title 和 id
        existing_titles = {a['album_title']: a for a in albums}
        existing_ids = {a['album_id'] for a in albums if a['album_id']}

        try:
            with os.scandir(zip_dir) as zip_it:
                for zipentry in zip_it:
                    zname = zipentry.name
                    if not zipentry.is_file() or not zname.endswith('.zip'):
                        continue
                    try:
                        zip_st = zipentry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    aid_match = re.search(r'JM(\d+)', zname)
                    aid = aid_match.group(1) if aid_match else None

                    # 提取 ZIP 标题
                    zip_title = re.sub(r'^\[JM\d+\]\s*', '', zname)
                    zip_title = re.sub(r'\.zip$', '', zip_title)

                    # 已存在对应文件夹？
                    already = False
                    if aid and aid in existing_ids:
                        already = True
                    if not already:
                        # 模糊匹配已有文件夹标题
                        for etitle in existing_titles:
                            if zip_title == etitle or zip_title in etitle or etitle in zip_title:
                                already = True
                                # 补全已有条目的 album_id 和 has_zip
                                if aid and not existing_titles[etitle].get('album_id'):
                                    existing_titles[etitle]['album_id'] = aid
                                existing_titles[etitle]['has_zip'] = True
                                break

                    if already:
                        continue

                    zip_path = os.path.join(zip_dir, zname)
                    zip_size = zip_st.st_size
                    # 读取 ZIP 内文件，提取章节前缀和图片计数
                    ch_prefixes = []
                    ch_counts = {}
                    total_images = 0
                    try:
                        with zipfile.ZipFile(zip_path, 'r') as zf:
                            for f in zf.namelist():
                                if '_' in f:
                                    prefix = f.split('_')[0]
                                    if prefix.isdigit():
                                        if prefix not in ch_prefixes:
                                            ch_prefixes.append(prefix)
                                        ch_counts[prefix] = ch_counts.get(prefix, 0) + 1
                                        total_images += 1
                            ch_prefixes.sort()
                            # 顺便提取并缓存第一张图（避免下次封面请求重复打开 ZIP）
                            if aid:
                                cache_path = _get_local_cover_cache_path(aid)
                                if not _cover_exists_from_path(cache_path):
                                    for fname in sorted(zf.namelist()):
                                        if '_' in fname:
                                            ext = fname.rsplit('.', 1)[-1].lower() if '.' in fname else ''
                                            if ext in ('jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp'):
                                                try:
                                                    img_data = zf.read(fname)
                                                    atomic_cache_write(cache_path, img_data)
                                                except Exception:
                                                    pass
                                                break
                    except Exception:
                        pass
                    albums.append({
                        'album_title': zip_title,
                        'album_id': aid,
                        'image_count': total_images,
                        'chapter_count': len(ch_prefixes),
                        'total_size_bytes': zip_size,
                        'total_size_mb': round(zip_size / (1024 * 1024), 2),
                        'chapter_prefixes': ch_prefixes,
                        'chapter_counts': ch_counts,
                        'has_zip': True,
                        'zip_only': True,
                        'first_image': None,
                        'mtime': zip_st.st_mtime,
                    })
        except OSError as e:
            _log.warning(f'扫描 {zip_dir} 失败: {e}')

    return albums


# ==================== API 路由 ====================

@local_bp.route('/api/local/check/<album_id>', methods=['GET'])
def check_local_by_id(album_id):
    """Find local pages without making any upstream requests."""
    try:
        album_id = parse_id(album_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    library = current_app.config.get('library_db')
    album = library.get_album(album_id) if library else None
    title = album['title'] if album else ''
    archive = _archive_chapters(_find_zip_for_album(album_id, title))
    album_dir = _find_album_dir(title, album_id)
    directory = _directory_chapters(album_dir)
    if not archive and not directory:
        return ok({'has_local': False, 'album_id': album_id})
    archive_first, overrides = _archive_preference(album_id)
    return ok({
        'has_local': True,
        'album_id': album_id,
        'mode': 'zip' if archive else 'dir',
        'chapters': sorted(archive or directory, key=int),
        'directory_chapters': sorted(directory, key=int),
        'prefer_zip': bool(archive and (not directory or archive_first)),
        'zip_preferred_chapters': sorted(
            (sort for sort in archive if sort not in directory or (archive_first and sort not in overrides)),
            key=int,
        ),
        'album_dir': os.path.basename(album_dir) if directory else None,
    })


@local_bp.route('/api/local/albums', methods=['GET'])
def get_local_albums():
    """获取所有本地漫画列表，直接从 DB 查询，毫秒级响应。"""
    try:
        db = current_app.config.get('library_db')
        if not db:
            return err("书架数据库不可用，请检查本地数据库", 503, "LIBRARY_UNAVAILABLE")

        download_dir = _get_download_dir()
        if download_dir and request.args.get('force', '0') == '1':
            manager = current_app.config.get('download_manager')
            with manager.publication_guard() if manager else nullcontext():
                db.resync_from_filesystem(download_dir)

        sort_by = request.args.get('sort_by', 'updated_at')
        sort_order = request.args.get('sort_order', 'DESC')
        albums = db.list_albums_with_chapters(sort_by=sort_by, sort_order=sort_order, download_dir=download_dir)

        return jsonify({"success": True, "data": {"albums": albums}})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@local_bp.route('/api/local/albums/<album_id>/read', methods=['POST'])
def mark_album_read(album_id):
    """阅读器打开成功后上报打点：更新 albums.last_read_at（本地书架「最近阅读」排序数据源）。

    album 不在库中时静默成功（可能是在线漫画/未下载的收藏），不影响书架排序。
    """
    try:
        album_id = parse_id(album_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    try:
        db = current_app.config.get('library_db')
        if not db:
            return err('书架数据库不可用', 503, 'LIBRARY_UNAVAILABLE')
        db.mark_album_read(album_id)
        return ok()
    except Exception as e:
        return err(str(e), 500)


# ========== 标签系统 ==========

@local_bp.route('/api/local/albums/<album_id>/tags', methods=['GET'])
def get_album_tags_api(album_id):
    """返回某本书的标签 + 全站标签列表（带计数），供编辑 modal 使用。"""
    try:
        album_id = parse_id(album_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    try:
        db = current_app.config.get('library_db')
        if not db:
            return err('书架数据库不可用', 503, 'LIBRARY_UNAVAILABLE')
        return ok(db.album_tag_info(album_id))
    except Exception as e:
        return err(str(e), 500)


@local_bp.route('/api/local/albums/<album_id>/tags', methods=['POST'])
def set_album_tags_api(album_id):
    """详情页编辑：全量替换手动标签（站内标签保留）。"""
    try:
        album_id = parse_id(album_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    try:
        db = current_app.config.get('library_db')
        if not db:
            return err('书架数据库不可用', 503, 'LIBRARY_UNAVAILABLE')
        body = request.get_json(silent=True)
        from tag_manager import validate_tags
        if not isinstance(body, dict):
            raise ValueError('需要 JSON 对象')
        tags = validate_tags(body.get('tags'))
        exclude = validate_tags(body.get('exclude', []), 'exclude')
        with db.transaction():
            db.replace_manual_tags(album_id, tags)
            if exclude:
                db.remove_tag_batch([album_id], exclude)
        return ok()
    except ValueError as e:
        return err(str(e), 400)
    except Exception as e:
        return err(str(e), 500)


@local_bp.route('/api/local/tags/batch', methods=['POST'])
def batch_album_tags():
    """批量打标/移除：body {album_ids: [], add: [], remove: []}"""
    try:
        db = current_app.config.get('library_db')
        if not db:
            return err('书架数据库不可用', 503, 'LIBRARY_UNAVAILABLE')
        body = request.get_json(silent=True) or {}
        from tag_manager import validate_tags
        if not isinstance(body, dict):
            raise ValueError('需要 JSON 对象')
        album_ids = list(dict.fromkeys(parse_id(aid) for aid in
                                      validate_tags(body.get('album_ids', []), 'album_ids')))
        add = validate_tags(body.get('add', []), 'add')
        remove = validate_tags(body.get('remove', []), 'remove')
        if not album_ids or (not add and not remove):
            return err('参数不完整: 需要 album_ids 且 add/remove 至少一个')
        with db.transaction():
            if add:
                db.add_tag_batch(album_ids, add)
            if remove:
                db.remove_tag_batch(album_ids, remove)
        return ok({'updated': len(album_ids)})
    except ValueError as e:
        return err(str(e), 400)
    except Exception as e:
        return err(str(e), 500)


@local_bp.route('/api/local/tags', methods=['GET', 'POST'])
def manage_local_tags():
    db = current_app.config.get('library_db')
    if not db:
        return err('书架数据库不可用', 503, 'LIBRARY_UNAVAILABLE')
    try:
        if request.method == 'POST':
            return ok(db.update_tag_rule(request.get_json(silent=True)))
        return ok(db.tag_catalog())
    except ValueError as e:
        return err(str(e), 400)
    except Exception as e:
        return err(str(e), 500)


# ========== 标签后台同步（存量书籍回填站内标签） ==========
# 全量同步 2000+ 本耗时较长，放 daemon 线程限速跑，不阻塞书架；
# 进度由 /api/local/tags/sync/status 轮询。线程模型仿现有 _zip_cache 模块级模式。

_tag_sync_lock = threading.Lock()
_tag_sync_state = {'running': False, 'total': 0, 'done': 0, 'failed': 0, 'current': '', 'error': ''}


def _tag_sync_worker(album_ids: list, db):
    try:
        from services import jm_client_manager
        client = jm_client_manager.get_public_client()
        for index, aid in enumerate(album_ids):
            with _tag_sync_lock:
                _tag_sync_state['current'] = aid
            failed = False
            try:
                album = client.get_album_detail(aid)
                if album is None:
                    raise ValueError('作品不存在')
                with db.transaction():
                    db.set_album_tags(aid, getattr(album, 'tags', []) or [], 'site')
                    db.set_album_metadata(aid, album)
            except Exception as error:
                _log.warning('同步 JM%s 标签失败: %s', aid, type(error).__name__)
                failed = True
            with _tag_sync_lock:
                _tag_sync_state['failed'] += int(failed)
                _tag_sync_state['done'] += 1
            if index + 1 < len(album_ids):
                time.sleep(0.5)
    except Exception as error:
        _log.warning('无法同步标签: %s', type(error).__name__)
        with _tag_sync_lock:
            _tag_sync_state['error'] = '无法同步标签，请重试'
    finally:
        try:
            if db is not None:
                db.close()
        finally:
            with _tag_sync_lock:
                _tag_sync_state['running'] = False
                _tag_sync_state['current'] = ''


@local_bp.route('/api/local/tags/sync', methods=['POST'])
def sync_album_tags():
    """Start a background update of missing, selected, or all site tags."""
    global _tag_sync_state
    db = current_app.config.get('library_db')
    if not db:
        return err('书架数据库不可用', 503, 'LIBRARY_UNAVAILABLE')
    body = request.get_json(silent=True) if request.is_json else {}
    if not isinstance(body, dict) or not isinstance(body.get('album_ids', []), list):
        return err('需要 JSON 对象与 album_ids 数组', 400)
    try:
        album_ids = list(dict.fromkeys(parse_id(aid) for aid in body.get('album_ids', [])))
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    with _tag_sync_lock:
        if _tag_sync_state['running']:
            return err('标签同步正在进行中', 409)
        if not album_ids:
            if body.get('force'):
                album_ids = [album['album_id'] for album in db.list_albums()]
            else:
                album_ids = db.get_albums_missing_site_tags()
        _tag_sync_state = {'running': bool(album_ids), 'total': len(album_ids),
                           'done': 0, 'failed': 0, 'current': '', 'error': ''}
    if album_ids:
        try:
            threading.Thread(target=_tag_sync_worker, args=(album_ids, db), daemon=True).start()
        except RuntimeError:
            with _tag_sync_lock:
                _tag_sync_state['running'] = False
                _tag_sync_state['error'] = '无法启动标签同步，请重试'
            return err(_tag_sync_state['error'], 503)
    return ok({'total': len(album_ids)})


@local_bp.route('/api/local/tags/sync/status', methods=['GET'])
def tag_sync_status():
    """查询标签同步进度：{running, total, done, failed, current}"""
    with _tag_sync_lock:
        return ok(dict(_tag_sync_state))


def _local_album_metadata(album_id):
    library = current_app.config.get('library_db')
    album = library.get_album(album_id) if library else None
    if album:
        return album['title'], library.list_chapters(album_id)
    return _fetch_album_meta(album_id)


def _photo_chapter(episodes, photo_id):
    for episode in episodes:
        sort = str(episode['sort']).zfill(3)
        pid = str(episode['photo_id'])
        if pid == photo_id or (pid == sort and pid.lstrip('0') == photo_id):
            return sort
    return None


@local_bp.route('/api/local/album/<album_id>', methods=['GET'])
def get_local_album_info(album_id):
    try:
        album_id = parse_id(album_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    try:
        title, episodes = _local_album_metadata(album_id)
        if not title:
            return err('本子不存在', 404, 'NOT_FOUND')

        album_dir = _find_album_dir(title, album_id)
        archive = _archive_chapters(_find_zip_for_album(album_id, title))
        directory = _directory_chapters(album_dir)
        archive_first, overrides = _archive_preference(album_id)
        chapters = []
        for episode in episodes:
            pid, sort = episode['photo_id'], str(episode['sort']).zfill(3)
            if pid:
                images = _choose_chapter_images(directory, archive, sort, archive_first and sort not in overrides)
                chapters.append({'photo_id': pid, 'sort': sort, 'local_image_count': len(images),
                                 'is_local': bool(images)})

        return ok({
            'album_id': album_id, 'album_title': title, 'album_dir': album_dir,
            'has_zip': bool(archive),
            'total_local_images': sum(chapter['local_image_count'] for chapter in chapters),
            'total_local_chapters': sum(chapter['is_local'] for chapter in chapters),
            'total_chapters': len(chapters), 'chapters': chapters,
        })
    except Exception as error:
        return source_error(_log, '本地作品详情', album_id, error)


@local_bp.route('/api/local/photo/<album_id>/<photo_id>', methods=['GET'])
def check_local_photo(album_id, photo_id):
    try:
        album_id, photo_id = parse_id(album_id), parse_id(photo_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    try:
        title, episodes = _local_album_metadata(album_id)
        sort = _photo_chapter(episodes, photo_id)
        if sort is None:
            title, episodes = _fetch_album_meta(album_id)
            sort = _photo_chapter(episodes, photo_id) or '000'
        if not title:
            return err('本子不存在', 404, 'NOT_FOUND')

        album_dir = _find_album_dir(title, album_id)
        zip_path = _find_zip_for_album(album_id, title)
        archive_first, overrides = _archive_preference(album_id)
        images = _choose_chapter_images(_directory_chapters(album_dir), _archive_chapters(zip_path),
                                        sort, archive_first and sort not in overrides)
        return ok({
            'album_id': album_id, 'photo_id': photo_id, 'ep_sort': sort, 'album_dir': album_dir,
            'has_zip': bool(zip_path), 'local_images': images, 'has_local_files': bool(images),
            'local_image_count': len(images),
        })
    except Exception as error:
        return source_error(_log, '本地章节详情', album_id, error)


@local_bp.route('/api/local/image/<album_id>/<photo_id>/<int:page_index>', methods=['GET'])
def serve_local_image(album_id, photo_id, page_index):
    """
    本地优先图片服务：本地文件 → ZIP提取 → CDN在线
    使用元数据缓存避免重复 JM API 调用。
    """
    try:
        album_id, photo_id = parse_id(album_id), parse_id(photo_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    try:
        def local_image(title, sort):
            if sort is None:
                return None
            album_dir = _find_album_dir(title, album_id)
            zip_path = _find_zip_for_album(album_id, title)
            archive_first, overrides = _archive_preference(album_id)
            directory = _directory_chapters(album_dir).get(sort, [])
            if directory and (not archive_first or sort in overrides):
                if page_index < len(directory):
                    return send_file(os.path.join(album_dir, directory[page_index]))
                return None
            if zip_path:
                try:
                    with borrow_archive(zip_path) as archive:
                        if archive:
                            candidates = group_chapter_images(archive_image_names(archive)).get(sort, [])
                            if candidates:
                                if page_index >= len(candidates):
                                    return None
                                name = candidates[page_index]
                                return _zip_page(archive.read(name), name, os.fstat(archive.fp.fileno()), zip_path)
                except ARCHIVE_READ_ERRORS as error:
                    _log.warning('JM%s ZIP 图片无法读取: %s', album_id, type(error).__name__)
            if page_index < len(directory):
                return send_file(os.path.join(album_dir, directory[page_index]))
            return None

        library = current_app.config.get('library_db')
        record = library.get_album(album_id) if library else None
        sort = _photo_chapter(library.list_chapters(album_id), photo_id) if record else None
        if sort is not None:
            try:
                response = local_image(record['title'], sort)
                if response is not None:
                    return response
            except OSError as error:
                _log.info('JM%s 本地图片读取失败: %s', album_id, type(error).__name__)

        # ---- 在线图磁盘缓存快速路径 ----
        # 不依赖 album/photo 元数据即可命中，缓存命中即毫秒级返回（多标签/重启后同样快速）
        online_cache_path = _get_online_image_cache_path(photo_id, page_index)
        try:
            st_hit = os.stat(online_cache_path)
            if st_hit.st_size > 0:
                os.utime(online_cache_path, ns=(time.time_ns(), st_hit.st_mtime_ns))
                resp = make_response(send_file(online_cache_path, mimetype='image/png'))
                resp.headers['Cache-Control'] = 'public, max-age=86400, immutable'
                resp.headers['ETag'] = hashlib.md5(
                    f'online_{photo_id}_{page_index}|{st_hit.st_mtime}'.encode()).hexdigest()
                return resp
        except OSError:
            pass

        if sort is None:
            try:
                title, episodes = _fetch_album_meta(album_id)
                response = local_image(title, _photo_chapter(episodes, photo_id))
                if response is not None:
                    return response
            except Exception as error:
                _log.info('JM%s 本地图片元数据不可用: %s', album_id, type(error).__name__)

        # ---- 回退：CDN 在线获取（复用共享 client + photo 详情 LRU，跳过重复建 client / JM API） ----
        photo_detail = _fetch_photo_detail_online(photo_id)
        if not photo_detail:
            return jsonify({"success": False, "error": "章节不存在"}), 404

        page_arr = photo_detail['page_arr']
        if not page_arr or page_index >= len(page_arr):
            return jsonify({"success": False, "error": "页码超出范围"}), 404

        img_name = page_arr[page_index]
        img_name_no_ext = img_name.rsplit('.', 1)[0] if '.' in img_name else img_name
        scramble_id = photo_detail['scramble_id']
        cdn_domain = (photo_detail['data_original_domain']
                      or current_app.config.get('cdn_domain')
                      or 'cdn-msp.jmapiproxy2.cc')
        query_params = photo_detail['data_original_query_params']

        img_url = f"https://{cdn_domain}/media/photos/{photo_id}/{img_name}{query_params}"

        from routes.api_cover import _download_image, _descramble_image
        # 下载保持并发（网络 I/O 不占 GIL，串行反而拖慢首图）；
        # 仅对 CPU 密集的解扰+写缓存做并发闸门，防止多标签突发把 CPU 打满
        img_data = _download_image(img_url)
        if not img_data:
            return err("下载图片失败", 502, "UPSTREAM_RESPONSE")

        with _online_img_sem:
            descrambled = _descramble_image(img_data, scramble_id, photo_id, img_name_no_ext)
            try:
                os.makedirs(ONLINE_IMG_CACHE_DIR, exist_ok=True)
                atomic_cache_write(online_cache_path, descrambled)
                schedule_cache_sweep(os.path.dirname(ONLINE_IMG_CACHE_DIR))
                cache_mtime = os.path.getmtime(online_cache_path)
            except OSError:
                cache_mtime = time.time()
        resp = make_response(send_file(io.BytesIO(descrambled), mimetype='image/png'))
        resp.headers['Cache-Control'] = 'public, max-age=86400, immutable'
        resp.headers['ETag'] = hashlib.md5(
            f'online_{photo_id}_{page_index}|{cache_mtime}'.encode()).hexdigest()
        return resp

    except Exception as e:
        return source_error(_log, '线上图片', photo_id, e)


@local_bp.route('/api/local/cover/<album_id>', methods=['GET'])
def serve_local_cover(album_id):
    try:
        album_id = parse_id(album_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    cache_path = _get_local_cover_cache_path(album_id)

    def send_cached():
        stat = os.stat(cache_path)
        if stat.st_size <= 0:
            raise OSError('Empty cover')
        try:
            os.utime(cache_path, ns=(time.time_ns(), stat.st_mtime_ns))
        except OSError:
            pass
        response = send_file(cache_path, mimetype='image/png')
        response.headers['Cache-Control'] = 'public, max-age=86400, must-revalidate'
        return response

    try:
        return send_cached()
    except OSError:
        pass

    library = current_app.config.get('library_db')
    album = library.get_album(album_id) if library else None
    cached = _get_cached_album_meta(album_id) or {}
    title = album['title'] if album else cached.get('title', '')
    zip_path = _find_zip_for_album(album_id, title)
    data = None
    if zip_path:
        try:
            with borrow_archive(zip_path) as archive:
                names = archive_image_names(archive) if archive else set()
                if names:
                    data = archive.read(min(names, key=image_sort_key))
        except ARCHIVE_READ_ERRORS as error:
            _log.warning('JM%s ZIP 封面读取失败: %s', album_id, type(error).__name__)

    if not data:
        folder = _find_album_dir(title, album_id)
        chapters = _directory_chapters(folder)
        if chapters:
            try:
                with open(os.path.join(folder, chapters[min(chapters, key=int)][0]), 'rb') as image:
                    data = image.read()
            except OSError as error:
                _log.info('JM%s 本地封面读取失败: %s', album_id, type(error).__name__)

    if data:
        try:
            atomic_cache_write(cache_path, data)
            schedule_cache_sweep(os.path.dirname(LOCAL_COVER_CACHE_DIR))
            return send_cached()
        except OSError:
            return send_file(io.BytesIO(data), mimetype='image/png',
                             etag=hashlib.sha256(data).hexdigest())

    from routes.api_cover import get_cover_image
    return get_cover_image(album_id)


_RESERVED_DOWNLOAD_DIRS = {'zip', '.jmcomic-staging'}
_ALLOWED_IMAGE_EXTS = {suffix[1:] for suffix in IMAGE_SUFFIXES}


def _resolve_album_subdir(download_dir: str, dir_name: str) -> str:
    if not dir_name or dir_name in _RESERVED_DOWNLOAD_DIRS:
        raise UnsafePathError('非法目录名')
    target = normalize_under(download_dir, dir_name)
    if not target:
        raise UnsafePathError('非法路径')
    return target


@local_bp.route('/api/local/covers-batch', methods=['POST'])
def batch_local_covers():
    """批量返回本地封面缓存状态。
    输入: {"ids": [album_id, ...]}  最多 50 个
    返回: {"covers": {album_id: cached_path_or_none, ...}}
    前端据此决定走缓存 URL 还是触发 /api/local/cover/{id} 请求。"""
    try:
        body = request.get_json(silent=True)
        if body is None:
            body = {}
        if not isinstance(body, dict):
            return err('请求体必须是 JSON 对象', 400, 'INVALID_QUERY')
        raw_ids = body.get('ids')
        if raw_ids is None:
            raw_ids = []
        if not isinstance(raw_ids, list):
            return err('ids 必须是数组', 400, 'INVALID_QUERY')

        result = {}
        for raw in raw_ids[:50]:
            try:
                aid = parse_id(raw)
                cache_path = _get_local_cover_cache_path(aid)
            except (ValueError, UnsafePathError):
                continue
            if _cover_exists_from_path(cache_path):
                result[aid] = f"/api/local/cover/{aid}"
            else:
                result[aid] = None
        return jsonify({"success": True, "data": {"covers": result}})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@local_bp.route('/api/local/dir-cover', methods=['GET'])
def serve_dir_cover():
    """
    根据下载目录名直接服务封面图（无需 album_id）。
    用第一个匹配的图片作为封面。
    ?name=<url_encoded_dir_name>
    """
    try:
        dir_name = request.args.get('name', '')
        if not dir_name:
            return jsonify({"success": False, "error": "缺少 name 参数"}), 400

        download_dir = _get_download_dir()
        if not download_dir:
            return jsonify({"success": False, "error": "下载目录不存在"}), 404

        try:
            target_dir = _resolve_album_subdir(download_dir, dir_name)
        except UnsafePathError:
            return err("非法路径", status=403)

        if not os.path.isdir(target_dir):
            return err("目录不存在", status=404)

        # 找第一个图片文件
        for f in sorted(os.listdir(target_dir)):
            fpath = os.path.join(target_dir, f)
            if os.path.isfile(fpath):
                ext = f.rsplit('.', 1)[-1].lower() if '.' in f else ''
                if ext in _ALLOWED_IMAGE_EXTS:
                    mime_map = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
                                'png': 'image/png', 'webp': 'image/webp',
                                'gif': 'image/gif', 'bmp': 'image/bmp'}
                    resp = make_response(send_file(fpath, mimetype=mime_map.get(ext, 'image/png')))
                    resp.headers['Cache-Control'] = 'public, max-age=86400, immutable'
                    resp.headers['ETag'] = hashlib.md5(f'{fpath}|{os.path.getmtime(fpath)}'.encode()).hexdigest()
                    return resp

        return jsonify({"success": False, "error": "目录中没有图片"}), 404

    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@local_bp.route('/api/local/dir-images', methods=['GET'])
def list_dir_images():
    """
    列出下载目录中某章节的所有图片文件名。
    ?name=<url_encoded_dir_name>&chapter=<chapter_prefix, e.g. 001>
    """
    try:
        dir_name = request.args.get('name', '')
        chapter = request.args.get('chapter', '001')

        if not dir_name:
            return jsonify({"success": False, "error": "缺少 name 参数"}), 400

        download_dir = _get_download_dir()
        if not download_dir:
            return jsonify({"success": False, "error": "下载目录不存在"}), 404

        try:
            target_dir = _resolve_album_subdir(download_dir, dir_name)
        except UnsafePathError:
            return err("非法路径", status=403)

        if not os.path.isdir(target_dir):
            return err("目录不存在", status=404)

        images = _directory_chapters(target_dir).get(chapter, [])
        return jsonify({"success": True, "data": {"images": images, "count": len(images)}})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@local_bp.route('/api/local/dir-image', methods=['GET'])
def serve_dir_image():
    """
    直接服务下载目录中的图片文件。
    ?name=<url_encoded_dir_name>&file=<filename>
    """
    try:
        dir_name = request.args.get('name', '')
        filename = request.args.get('file', '')

        if not dir_name or not filename:
            return jsonify({"success": False, "error": "缺少参数"}), 400

        download_dir = _get_download_dir()
        if not download_dir:
            return jsonify({"success": False, "error": "下载目录不存在"}), 404

        try:
            target_dir = _resolve_album_subdir(download_dir, dir_name)
        except UnsafePathError:
            return err("非法路径", status=403)

        file_path = normalize_under(target_dir, filename)
        if not file_path:
            return err("非法路径", status=403)

        ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
        if ext not in _ALLOWED_IMAGE_EXTS:
            return err("仅允许读取图片文件", status=403)

        if not os.path.isfile(file_path):
            return err("文件不存在", status=404)

        mime_map = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
                    'png': 'image/png', 'webp': 'image/webp',
                    'gif': 'image/gif', 'bmp': 'image/bmp'}
        resp = make_response(send_file(file_path, mimetype=mime_map.get(ext, 'image/png')))
        resp.headers['Cache-Control'] = 'public, max-age=86400, immutable'
        resp.headers['ETag'] = hashlib.md5(f'{file_path}|{os.path.getmtime(file_path)}'.encode()).hexdigest()
        return resp

    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@local_bp.route('/api/local/zip-images', methods=['GET'])
def list_zip_images():
    try:
        album_id = parse_id(request.args.get('album_id', ''))
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    zip_path = _find_zip_for_album(album_id, '')
    if not zip_path:
        return err('ZIP 文件不存在', 404)
    try:
        with borrow_archive(zip_path) as archive:
            if archive is None:
                return err('ZIP 不存在或损坏', 404)
            names = archive_image_names(archive)
            chapters = group_chapter_images(names)
            stat = os.fstat(archive.fp.fileno())
    except ARCHIVE_READ_ERRORS:
        return err('ZIP 无法读取', 404)

    title = re.sub(r'^\[JM\d+\]\s*', '', os.path.basename(zip_path))[:-4]
    response = make_response(ok({
        'album_title': title, 'total_images': len(names),
        'chapters': {chapter: {'files': images, 'count': len(images)} for chapter, images in chapters.items()},
    }))
    response.headers['Cache-Control'] = 'public, max-age=86400, must-revalidate'
    revision = f'{zip_path}|{stat.st_ino}|{stat.st_mtime_ns}|{stat.st_size}'
    response.set_etag(hashlib.md5(revision.encode()).hexdigest())
    return response.make_conditional(request)


@local_bp.route('/api/local/zip-image', methods=['GET'])
def serve_zip_image():
    try:
        album_id = parse_id(request.args.get('album_id', ''))
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    filename = request.args.get('file', '')
    if not is_image_name(filename):
        return err('需要图片文件名', 400)
    zip_path = _find_zip_for_album(album_id, '')
    if not zip_path:
        return err('ZIP 文件不存在', 404)
    try:
        with borrow_archive(zip_path) as archive:
            if archive is None:
                return err('ZIP 不存在或损坏', 404)
            entry = archive.getinfo(filename)
            if entry.is_dir():
                return err('图片不存在', 404)
            return _zip_page(archive.read(entry), filename, os.fstat(archive.fp.fileno()), zip_path)
    except (KeyError, *ARCHIVE_READ_ERRORS):
        return err('ZIP 图片不存在或无法读取', 404)


@local_bp.route('/api/local/delete', methods=['POST'])
def delete_local_albums():
    """
    删除本地漫画（支持批量删除）
    接收 JSON: {"albums": [{"album_title": "...", "album_id": "..."}, ...]}

    删除覆盖面（以 DB 记录为准，title 仅兜底反查）：
    - 专辑目录 {download_dir}/{album_title}/
    - 该 album_id 的全部 ZIP（zip/ 下 [JM<id>]*.zip，不残留）
    - DB 记录及全部关联表（chapters/album_tags/download_history/photo_cache/album_cache，
      由 db.delete_album 显式清理，不依赖 FK）
    - 封面/在线图缓存：cover_cache/local/<id>.png、cover_cache/_resolve/<id>.json、
      cover_cache/online/<photo_id>_*.png、顶层 md5 在线封面

    一致性保证：磁盘删除失败则保留 DB 行（防止 force 刷新后幽灵复活），失败计入 failed_items。
    """
    try:
        import shutil
        db = current_app.config.get('library_db')
        if not db or current_app.config.get('library_unavailable'):
            return err('书架数据库不可用', 503, 'LIBRARY_UNAVAILABLE')
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or 'albums' not in data:
            return jsonify({"success": False, "error": "缺少参数"}), 400

        albums = data['albums']
        if not isinstance(albums, list):
            return jsonify({"success": False, "error": "albums 必须是数组"}), 400

        download_dir = _get_download_dir()
        if not download_dir or not os.path.isdir(download_dir):
            return jsonify({"success": False, "error": "下载目录不存在"}), 404

        manager = current_app.config.get('download_manager')
        deleted_count = 0
        deleted_items = []
        failed_items = []
        zip_dir = os.path.join(download_dir, 'zip')
        download_dir_real = os.path.realpath(download_dir)

        for album in albums:
            if not isinstance(album, dict):
                failed_items.append({'item': '', 'reason': '无效的漫画记录'})
                continue
            album_title = str(album.get('album_title') or '').strip()
            album_id = str(album.get('album_id') or '').strip()
            if album_id:
                try:
                    album_id = parse_id(album_id)
                except ValueError:
                    failed_items.append({'item': album_title, 'reason': '作品编号无效'})
                    continue
            if not album_id and not album_title:
                failed_items.append({'item': '', 'reason': '缺少要删除的作品'})
                continue

            with manager.publication_guard() if manager else nullcontext():
                db_row = db.get_album(album_id) if db and album_id else None
                if db and db_row is None and album_title and not album_id:
                    db_row = db.get_album_by_title(album_title)
                if db_row:
                    album_id = album_id or db_row['album_id']
                    dir_path = db_row.get('album_dir')
                elif album_id:
                    dir_path = _find_album_dir('', album_id)
                else:
                    dir_path = os.path.join(download_dir, album_title) if album_title else None

                removed = False

                dir_ok = True
                if dir_path:
                    candidate = os.path.abspath(dir_path)
                    normalized = normalize_under(download_dir, os.path.basename(candidate))
                    if (os.path.realpath(os.path.dirname(candidate)) != download_dir_real
                        or not normalized or normalized == download_dir_real or os.path.islink(candidate)
                        or os.path.basename(candidate) in ('zip', '.jmcomic-staging')):
                        failed_items.append({'item': album_title, 'reason': '路径超出作品目录范围'})
                        continue
                    if os.path.isdir(candidate):
                        try:
                            shutil.rmtree(candidate)
                            removed = True
                        except OSError as error:
                            dir_ok = False
                            failed_items.append({'item': album_title, 'reason': f'文件夹删除失败: {error}'})

                # 删除该 album_id 的全部 ZIP（同 id 多文件不残留）
                zip_ok = True
                if album_id and os.path.islink(zip_dir):
                    zip_ok = False
                    failed_items.append({'item': album_title, 'reason': 'ZIP 目录已被替换'})
                if album_id and zip_ok and os.path.isdir(zip_dir):
                    try:
                        for entry in os.listdir(zip_dir):
                            if entry.startswith(f'[JM{album_id}]') and entry.endswith('.zip'):
                                path = os.path.join(zip_dir, entry)
                                with replace_archive(path):
                                    os.remove(path)
                                removed = True
                    except Exception as e:
                        zip_ok = False
                        failed_items.append({'item': f'{album_title}.zip', 'reason': f'ZIP删除失败: {str(e)}'})

                # 磁盘删除失败则保留 DB 行（避免 force 刷新后幽灵复活），失败已计入 failed_items
                if not (dir_ok and zip_ok):
                    continue

                # 清理封面/在线图缓存（尽力而为，失败不影响主流程；需在删 DB 行前查 photo_id）
                if album_id:
                    photo_ids = db.get_album_photo_ids(album_id)
                    photo_ids.extend(row['photo_id'] for row in db.list_chapters(album_id))
                    with db.transaction():
                        db.delete_album(album_id)
                        superseded = manager.remove_stale_publications(album_id) if manager else []
                    if manager:
                        manager.cleanup_superseded_stages(superseded)
                    _delete_album_caches(album_id, photo_ids)
                if removed or db_row is not None:
                    deleted_count += 1
                    deleted_items.append({
                        'album_id': album_id or None,
                        'album_title': db_row['title'] if db_row else album_title,
                        'directory': os.path.basename(dir_path) if dir_path else None,
                    })

        return jsonify({
            "success": True,
            "data": {
                "deleted_count": deleted_count,
                "deleted_items": deleted_items,
                "failed_count": len(failed_items),
                "failed_items": failed_items
            }
        })

    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


def _delete_album_caches(album_id: str, photo_ids):
    """删除某专辑的封面/在线图缓存文件（尽力而为，失败静默，不影响删除主流程）。

    覆盖：cover_cache/local/<id>.png、cover_cache/_resolve/<id>.json、
    cover_cache/online/<photo_id>_*.png、顶层 md5 在线封面。
    """
    # 本地封面 cover_cache/local/<id>.png
    try:
        local_cover = _get_local_cover_cache_path(album_id)
        if os.path.isfile(local_cover):
            os.remove(local_cover)
    except OSError:
        pass
    from routes.api_cover import _cover_exists_clear, _resolve_cache_drop
    _resolve_cache_drop(album_id)
    _cover_exists_clear()
    with _cache_lock:
        meta = _album_meta_cache.pop(album_id, None)
        if meta:
            photo_ids.extend(episode['photo_id'] for episode in meta['episodes'])
    with _photo_detail_cache_lock:
        for pid in set(photo_ids):
            _photo_detail_cache.pop(pid, None)

    # 在线解扰图缓存 cover_cache/online/<photo_id>_*.png
    try:
        for pid in set(photo_ids):
            prefix = f'{pid}_'
            if os.path.isdir(ONLINE_IMG_CACHE_DIR):
                for entry in os.listdir(ONLINE_IMG_CACHE_DIR):
                    if entry.startswith(prefix) and entry.endswith('.png'):
                        os.remove(os.path.join(ONLINE_IMG_CACHE_DIR, entry))
    except OSError:
        pass
    # 顶层 md5 在线封面
    try:
        from routes.api_cover import _online_cover_cache_path
        cover_path = _online_cover_cache_path(album_id)
        if os.path.isfile(cover_path):
            os.remove(cover_path)
    except OSError:
        pass

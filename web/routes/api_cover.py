"""封面图 API — CDN 域名缓存 + 封面解扰代理"""

import os
import logging
import io
import time
import tempfile
import hashlib
import json
import threading
from collections import OrderedDict
from contextlib import contextmanager
import atexit
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlsplit
from flask import Blueprint, request, jsonify, send_file, make_response, current_app

from cache_files import atomic_cache_write, schedule_cache_sweep
from jmcomic.jm_client_impl import retry_after_seconds
from utils.responses import err
from utils.security import normalize_under, safe_join, UnsafePathError
from utils.upstream import parse_id, source_error
from zip_cache import borrow_archive

cover_bp = Blueprint('cover', __name__)
_log = logging.getLogger('web.api_cover')

COVER_CACHE_DIR = os.path.join(os.path.dirname(__file__), '..', 'cover_cache')

# 批量封面并发池
_BATCH_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix='cover-batch')

# --------- 解析结果 LRU：避免每 aid 重复走 2 次 JM API ---------
_RESOLVE_CACHE_MAX = 4096
_resolve_cache_lock = threading.Lock()
_resolve_cache: "OrderedDict[str, tuple[str, str | None] | None]" = OrderedDict()
_RESOLVE_MISS = object()


def _resolve_cache_put(aid: str, result) -> None:
    with _resolve_cache_lock:
        _resolve_cache[aid] = result
        _resolve_cache.move_to_end(aid)
        while len(_resolve_cache) > _RESOLVE_CACHE_MAX:
            _resolve_cache.popitem(last=False)


def _resolve_cache_get(aid: str):
    """兼容查询接口：命中值或 None（若需区分未命中与负缓存，用 _resolve_cache_lookup）。"""
    val = _resolve_cache_lookup(aid)
    return None if val is _RESOLVE_MISS else val


def _resolve_cache_lookup(aid: str):
    with _resolve_cache_lock:
        if aid not in _resolve_cache:
            return _RESOLVE_MISS
        _resolve_cache.move_to_end(aid)
        return _resolve_cache[aid]


def _resolve_cache_clear() -> None:
    with _resolve_cache_lock:
        _resolve_cache.clear()


# --------- 解析结果磁盘层：跨进程持久化,重启后不再走 JM API ---------
_RESOLVE_DISK_DIR = os.path.join(COVER_CACHE_DIR, '_resolve')
# 解析结果 TTL：超过该时长视为 miss 重新解析。
# 禁漫 CDN 域名可能变更/失效，且 data_original_domain 是随机选取的，
# 若永久缓存带失效域名的 URL，封面会一直打到坏域名上。
_RESOLVE_DISK_TTL_SECONDS = 24 * 3600


def _resolve_disk_path(aid: str) -> str:
    clean_aid = parse_id(aid)
    return safe_join(_RESOLVE_DISK_DIR, f'{clean_aid}.json')


def _resolve_disk_get(aid: str):
    """返回 ('hit', (img_url, scramble_id)) / ('hit', None) / ('miss', None)。
    命中失败也返回,避免反复打 JM API 试探一个不存在的 aid。
    缓存超过 TTL 视为 miss，让域名变化后自然重新解析。"""
    try:
        with open(_resolve_disk_path(aid), 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return ('miss', None)
        cached_at = data.get('cached_at', 0) or 0
        if cached_at and time.time() - cached_at > _RESOLVE_DISK_TTL_SECONDS:
            return ('miss', None)
        if data.get('null') is True:
            return ('hit', None)
        if data.get('img_url'):
            return ('hit', (data['img_url'], data.get('scramble_id', '')))
        return ('miss', None)
    except (OSError, ValueError, json.JSONDecodeError):
        return ('miss', None)


def _resolve_disk_put(aid: str, result) -> None:
    """原子写: tmp + os.replace。失败也落盘(None),避免反复打 API。
    落盘时记录 cached_at，供 TTL 过期后重新解析。"""
    try:
        path = _resolve_disk_path(aid)
        os.makedirs(_RESOLVE_DISK_DIR, exist_ok=True)
        if result is None:
            payload = {'null': True}
        else:
            img_url, scramble_id = result
            payload = {'img_url': img_url, 'scramble_id': scramble_id}
        payload['cached_at'] = int(time.time())
        atomic_cache_write(path, json.dumps(payload).encode('utf-8'))
    except (OSError, ValueError):
        pass  # 磁盘写失败不影响主流程


def _resolve_cache_drop(aid: str) -> None:
    """删除某 aid 的解析缓存（内存 LRU + 磁盘 JSON）。
    用于封面下载失败时让下次请求重新解析，避免坏 URL 被永久缓存。"""
    try:
        clean_aid = parse_id(aid)
    except ValueError:
        clean_aid = str(aid)
    with _resolve_cache_lock:
        _resolve_cache.pop(clean_aid, None)
        _resolve_cache.pop(str(aid), None)
    try:
        os.remove(_resolve_disk_path(clean_aid))
    except (OSError, ValueError):
        pass


def _resolve_cached(aid: str):
    """查询解析缓存：内存 LRU → 磁盘 JSON（回填 LRU）。
    返回 ('hit', val_or_None) 或 ('miss', None)，可区分负缓存与未命中。"""
    cached = _resolve_cache_lookup(aid)
    if cached is not _RESOLVE_MISS:
        return ('hit', cached)
    status, val = _resolve_disk_get(aid)
    if status == 'hit':
        _resolve_cache_put(aid, val)  # 回填内存 LRU
        return ('hit', val)
    return ('miss', None)


# --------- 本地封面 exist 短 TTL 内存映射：避免每请求 stat 风暴 ---------
_COVER_EXISTS_CACHE_MAX = 8192
_COVER_EXISTS_TTL = 5.0
_cover_exists_lock = threading.Lock()
_cover_exists_cache: "dict[str, tuple[bool, float]]" = {}


def _cover_exists_clear(cache_path: str | None = None) -> None:
    with _cover_exists_lock:
        if cache_path is None:
            _cover_exists_cache.clear()
        else:
            _cover_exists_cache.pop(cache_path, None)


def _cover_exists_from_path(cache_path: str) -> bool:
    """带短 TTL 的文件存在性探测，减少批量封面查询的 stat 次数。"""
    now = time.monotonic()
    with _cover_exists_lock:
        hit = _cover_exists_cache.get(cache_path)
        if hit is not None and now - hit[1] < _COVER_EXISTS_TTL:
            return hit[0]

    try:
        st = os.stat(cache_path)
        exists = st.st_size > 0
    except OSError:
        exists = False

    with _cover_exists_lock:
        _cover_exists_cache[cache_path] = (exists, now)
        if len(_cover_exists_cache) > _COVER_EXISTS_CACHE_MAX:
            excess = len(_cover_exists_cache) - _COVER_EXISTS_CACHE_MAX
            for _ in range(excess):
                _cover_exists_cache.pop(next(iter(_cover_exists_cache)), None)
    return exists


def _online_cover_cache_path(album_id: str) -> str:
    """在线封面 PNG 缓存路径，与 get_cover_image 的 cache_key 保持一致。"""
    cache_key = hashlib.md5(f"cover_{album_id}".encode()).hexdigest()
    return os.path.join(COVER_CACHE_DIR, f"{cache_key}.png")


def _get_cdn_domain():
    return current_app.config.get('cdn_domain')


def _get_client():
    """委托统一管理器。"""
    from services import jm_client_manager
    return jm_client_manager.get_public_client()


@cover_bp.route('/api/cdn-domain', methods=['GET'])
def get_cdn_domain_api():
    domain = _get_cdn_domain()
    if domain:
        return jsonify({"success": True, "data": {"domain": domain}})
    return jsonify({"success": False, "error": "CDN 域名尚未就绪"})


@cover_bp.route('/api/cover/<album_id>', methods=['GET'])
def get_cover_url(album_id):
    """返回封面直链 URL（官方封面 /media/albums/{aid}.jpg，无需解扰）。

    仅供调试/外部使用；页面加载走 /api/batch-covers + /api/cover-img。
    """
    try:
        aid = parse_id(album_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    try:
        from jmcomic.jm_toolkit import JmcomicText
        cover_url = JmcomicText.get_album_cover_url(aid)
        return jsonify({
            "success": True,
            "data": {
                "cover_url": cover_url,
                "album_id": aid,
                "is_scrambled": False,  # 官方封面直链，非混淆图，无需解扰
            }
        })
    except Exception as e:
        return err(f'无法生成封面链接: {e}', 500)


def _resolve_one_cover(album_id):
    """单张封面解析（在线程池里跑）。

    优先使用网页版封面直链 /media/albums/{aid}.jpg：按 album_id 直接生成，
    无需调 JM API、无需解扰（jmcomic 下载器 download_album_cover 即用此路径，
    scramble_id=None）。搜索等场景几十本封面解析从「每本 2~3 次 JM API ≈6s」
    降到毫秒级。
    解析缓存两层：进程内 LRU（快）+ 磁盘 JSON（重启后不丢，24h TTL）。
    返回 (aid, img_url, scramble_id)；scramble_id 为 None 表示无需解扰。
    """
    aid = parse_id(album_id)
    status, val = _resolve_cached(aid)
    if status == 'hit':
        if val is None:
            return aid, None, None
        return aid, val[0], val[1]

    # 直链模式：零 JM API、零解扰
    from jmcomic.jm_toolkit import JmcomicText
    img_url = JmcomicText.get_album_cover_url(aid)
    result = (img_url, None)  # scramble_id=None → cover-img 无需解扰
    _resolve_cache_put(aid, result)
    _resolve_disk_put(aid, result)
    return aid, img_url, None


def _resolve_one_cover_legacy(album_id):
    """回退路径：通过 JM API 解析第一个章节第一页的混淆图 URL + scramble_id。

    直链下载失败时兜底（photos 路径偶发比直链更可用）。解析结果同样写缓存，
    24h TTL 过期后重新解析。
    """
    aid = parse_id(album_id)
    status, val = _resolve_cached(aid)
    if status == 'hit':
        if val is None:
            return aid, None, None
        return aid, val[0], val[1]

    client = _get_client()
    album = client.get_album_detail(aid)
    if not album or not getattr(album, 'episode_list', None):
        _resolve_cache_put(aid, None)
        _resolve_disk_put(aid, None)  # 失败也落盘,避免反复打 JM API
        return aid, None, None
    first_ep = album.episode_list[0]
    photo_id = first_ep[0] if isinstance(first_ep, (list, tuple)) else first_ep.get('photo_id', '')
    if not photo_id:
        _resolve_cache_put(aid, None)
        _resolve_disk_put(aid, None)
        return aid, None, None
    photo = client.get_photo_detail(photo_id, fetch_album=False)
    if not photo:
        _resolve_cache_put(aid, None)
        _resolve_disk_put(aid, None)
        return aid, None, None
    scramble_id = getattr(photo, 'scramble_id', '220980')
    cdn_domain = (
        getattr(photo, 'data_original_domain', None)
        or _get_cdn_domain()
        or 'cdn-msp.jmapiproxy2.cc'
    )
    page_arr = getattr(photo, 'page_arr', None) or []
    first_img = page_arr[0] if page_arr else '00001.webp'
    img_url = f"https://{cdn_domain}/media/photos/{photo_id}/{first_img}"
    qp = getattr(photo, 'data_original_query_params', None)
    if qp:
        img_url += qp
    result = (img_url, scramble_id)
    _resolve_cache_put(aid, result)
    _resolve_disk_put(aid, result)  # 持久化:重启后不再走 JM API
    return aid, img_url, scramble_id


def _extract_photo_descramble_target(img_url: str, fallback_aid: str) -> tuple[str, str]:
    """从 /media/photos/{photo_id}/{img_name} URL 提取真实解扰用的 (photo_id, img_name_no_ext)。"""
    try:
        path = urlsplit(img_url).path.strip('/')
        parts = path.split('/')
        if len(parts) >= 2 and parts[-3:-2] == ['photos']:
            pid = parse_id(parts[-2])
            fname = parts[-1]
            fname_no_ext = fname.rsplit('.', 1)[0] if '.' in fname else fname
            if fname_no_ext:
                return pid, fname_no_ext
    except ValueError:
        pass
    return fallback_aid, '00001'


@cover_bp.route('/api/batch-covers', methods=['POST'])
def batch_cover_urls():
    """批量获取封面 URL（不解扰，快速）。

    行为：
      - 输入：{"ids": ["123", "456", ...]}（最多 100）
      - 输出：{"data": {"covers": {id: "/api/cover-img/<id>", ...}}}
      - 并发上限 8
    """
    t0 = time.time()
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

    album_ids = []
    seen = set()
    for raw in raw_ids[:100]:
        try:
            clean = parse_id(raw)
        except ValueError:
            continue
        if clean not in seen:
            seen.add(clean)
            album_ids.append(clean)

    if not album_ids:
        return jsonify({"success": True, "data": {"covers": {}}})

    # 1) 封面缓存优先：
    #    a) 本地封面缓存 cover_cache/local/<aid>.png 命中 → /api/local/cover/<aid>
    #    b) 在线封面 PNG 缓存 cover_cache/<md5>.png 命中 → /api/cover-img/<aid>
    #    两种命中都不再走 _resolve 解析（零网络零 API），书架刷新已缓存封面秒出。
    covers = {}
    pending = []
    try:
        from routes.api_local import _get_local_cover_cache_path
        for aid in album_ids:
            cache_path = _get_local_cover_cache_path(aid)
            if _cover_exists_from_path(cache_path):
                covers[aid] = f"/api/local/cover/{aid}"
                continue
            if _cover_exists_from_path(_online_cover_cache_path(aid)):
                covers[aid] = f"/api/cover-img/{aid}"
                continue
            covers[aid] = None
            pending.append(aid)
    except Exception:
        # helper 不可用（极端情况）→ 全部走在线解析
        pending = list(album_ids)
        covers = {aid: None for aid in album_ids}

    # 2) 剩余的 id 并发解析（只解析 URL，不解扰）
    if pending:
        futures = {
            _BATCH_EXECUTOR.submit(_resolve_one_cover, aid): aid for aid in pending
        }
        for fut in as_completed(futures):
            try:
                aid, _img_url, _scramble = fut.result(timeout=20)
            except Exception:
                aid = futures[fut]
            covers[aid] = f"/api/cover-img/{aid}"

    elapsed_ms = int((time.time() - t0) * 1000)
    local_hits = sum(1 for v in covers.values() if v and v.startswith('/api/local/'))
    proxy_hits = sum(1 for v in covers.values() if v and v.startswith('/api/cover-img/'))
    logging.getLogger('web.api_cover').debug(
        f'[batch-covers] ids={len(album_ids)} '
        f'local_cache={local_hits} pending_resolved={proxy_hits} '
        f'elapsed={elapsed_ms}ms'
    )

    return jsonify({"success": True, "data": {"covers": covers}})


@cover_bp.route('/api/cover-img/<album_id>', methods=['GET'])
def get_cover_image(album_id):
    """获取解扰后的封面图片，结果会被缓存到 cover_cache 目录。

    解析结果走 _resolve_cache LRU（同进程内 batch-covers 已解析过的 aid 不再走 JM API）。"""
    try:
        album_id = parse_id(album_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    try:
        # COVER_CACHE_DIR 在 create_app 启动时已 mkdir；这里节省每次请求的 syscall
        cache_path = _online_cover_cache_path(album_id)

        # 单次 stat 替代 exists + getsize 双重 syscall
        try:
            st_hit = os.stat(cache_path)
            if st_hit.st_size > 0:
                os.utime(cache_path, ns=(time.time_ns(), st_hit.st_mtime_ns))
                resp = make_response(send_file(cache_path, mimetype='image/png'))
                resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
                resp.headers['ETag'] = hashlib.md5(f'cover_{album_id}|{st_hit.st_mtime}'.encode()).hexdigest()
                return resp
        except OSError:
            pass

        _aid, img_url, scramble_id = _resolve_one_cover(album_id)
        if not img_url:
            return jsonify({"success": False, "error": "封面解析失败"}), 502

        img_data = _download_image(img_url)
        if not img_data and scramble_id is None:
            # 直链下载失败：清除直链缓存并回退 API 解析路径（photos URL + 解扰）
            _resolve_cache_drop(album_id)
            _aid, img_url, scramble_id = _resolve_one_cover_legacy(album_id)
            if img_url:
                img_data = _download_image(img_url)
        if not img_data:
            # 下载失败：清除该 aid 的解析缓存，避免随机/失效 CDN 域名被永久钉死，
            # 下次请求会重新解析（可能换到可用域名）
            _resolve_cache_drop(album_id)
            return jsonify({"success": False, "error": "下载封面失败"}), 502

        if scramble_id:
            entity_id, img_name_no_ext = _extract_photo_descramble_target(img_url, album_id)
            descrambled = _descramble_image(img_data, scramble_id, entity_id, img_name_no_ext)
        else:
            # 直链封面无需解扰，转码为 PNG 与既有缓存格式保持一致
            descrambled = _to_png_bytes(img_data)

        try:
            atomic_cache_write(cache_path, descrambled)
            _cover_exists_clear(cache_path)
            schedule_cache_sweep(COVER_CACHE_DIR)
            mtime = os.path.getmtime(cache_path)
        except OSError as error:
            _log.warning('封面缓存写入失败 JM%s: %s', album_id, type(error).__name__)
            mtime = time.time()

        resp = make_response(send_file(io.BytesIO(descrambled), mimetype='image/png'))
        resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        resp.headers['ETag'] = hashlib.md5(f'cover_{album_id}|{mtime}'.encode()).hexdigest()
        return resp
    except Exception as e:
        return source_error(_log, '封面', album_id, e)


# 共享图片下载 postman：curl_cffi session（TLS 指纹伪装），按代理配置复用
_img_postman_lock = threading.Lock()
_idle_img_postmen = []
_MAX_IDLE_IMAGE_SESSIONS = 8


def _get_img_postman(proxy: str):
    from jmcomic import JmModuleConfig

    proxies = {'http': proxy, 'https': proxy} if proxy else None
    return JmModuleConfig.new_postman(
        session=True, use_thread_local_curl=False,
        headers={**JmModuleConfig.APP_HEADERS_TEMPLATE, **JmModuleConfig.APP_HEADERS_IMAGE},
        proxies=proxies,
    )


@contextmanager
def _borrow_img_postman(proxy):
    key = proxy if proxy and proxy not in ('null', 'None') else ''
    with _img_postman_lock:
        postman = None
        for i in range(len(_idle_img_postmen) - 1, -1, -1):
            if _idle_img_postmen[i][0] == key:
                _, postman = _idle_img_postmen.pop(i)
                break
    if postman is None:
        postman = _get_img_postman(key)
    try:
        yield postman
    finally:
        with _img_postman_lock:
            _idle_img_postmen.append((key, postman))
            evicted = _idle_img_postmen.pop(0)[1] if len(_idle_img_postmen) > _MAX_IDLE_IMAGE_SESSIONS else None
        if evicted is not None:
            evicted.session.close()


@atexit.register
def _close_idle_image_sessions():
    with _img_postman_lock:
        sessions = [postman for _, postman in _idle_img_postmen]
        _idle_img_postmen.clear()
    for postman in sessions:
        postman.session.close()


def _download_image(url: str, retries: int = 1):
    """Read a CDN image with bounded retries for temporary errors."""
    from config import SETTINGS_FILE
    from option_builder import load_settings

    deadline = time.monotonic() + 24
    reason = '没有数据'
    try:
        settings = load_settings(SETTINGS_FILE)
        with _borrow_img_postman(settings.get('proxy', '')) as postman:
            for attempt in range(retries + 1):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                delay = .5 * (attempt + 1)
                try:
                    response = postman.get(url, timeout=min(10, remaining))
                    if response.status_code == 200 and response.content:
                        return response.content
                    reason = f'HTTP {response.status_code}'
                    if response.status_code == 429:
                        delay = retry_after_seconds(response.headers.get('Retry-After'))
                        delay = .5 if delay is None else delay
                    elif response.status_code not in (200, 408, 500, 502, 503, 504):
                        break
                except Exception as error:
                    reason = type(error).__name__
                if attempt >= retries or time.monotonic() + delay >= deadline:
                    break
                time.sleep(delay)
    except Exception as error:
        reason = type(error).__name__
    _log.warning('CDN 图片读取失败 (%s): %s', urlsplit(url).hostname, reason)
    return None


def _to_png_bytes(img_data: bytes) -> bytes:
    """将直链封面（jpg/webp 等）转码为 PNG 字节，与既有缓存格式保持一致。"""
    from PIL import Image
    with Image.open(io.BytesIO(img_data)) as image, io.BytesIO() as buffer:
        with image.convert('RGB') as converted:
            converted.save(buffer, format='PNG')
        return buffer.getvalue()


def _descramble_image(img_data: bytes, scramble_id: str, entity_id: str, img_name: str = '00001'):
    """用 jmcomic 的 JmImageTool 解扰图片并返回 PNG 字节"""
    from jmcomic import JmImageTool
    from PIL import Image

    num = JmImageTool.get_num(str(scramble_id), str(entity_id), img_name)

    tmp_out = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
    tmp_out_path = tmp_out.name
    tmp_out.close()

    try:
        with Image.open(io.BytesIO(img_data)) as image:
            JmImageTool.decode_and_save(num, image, tmp_out_path)
        with open(tmp_out_path, 'rb') as f:
            return f.read()
    finally:
        try:
            os.unlink(tmp_out_path)
        except Exception:
            pass


@cover_bp.route('/api/view-image/<photo_id>/<int:page_index>', methods=['GET'])
def get_view_image(photo_id, page_index):
    """在线观看用：获取解扰后的单页图片。优先本地/ZIP，否则 CDN 下载+解扰。"""
    try:
        photo_id = parse_id(photo_id)
    except ValueError:
        return jsonify({"success": False, "error": "无效的章节编号"}), 400
    try:
        client = _get_client()
        photo = client.get_photo_detail(photo_id, fetch_album=True)
        if not photo:
            return jsonify({"success": False, "error": "章节不存在"}), 404

        page_arr = getattr(photo, 'page_arr', [])
        if not page_arr or page_index >= len(page_arr):
            return jsonify({"success": False, "error": "页码超出范围"}), 404

        img_name = page_arr[page_index]
        img_name_no_ext = img_name.rsplit('.', 1)[0] if '.' in img_name else img_name

        album = getattr(photo, 'from_album', None)
        if album is not None:
            local_result = _try_serve_local_image(album, photo, photo_id, img_name, page_index)
            if local_result is not None:
                return local_result

        scramble_id = getattr(photo, 'scramble_id', '220980')
        cdn_domain = (
            getattr(photo, 'data_original_domain', None)
            or _get_cdn_domain()
            or 'cdn-msp.jmapiproxy2.cc'
        )
        query_params = getattr(photo, 'data_original_query_params', '') or ''

        img_url = f"https://{cdn_domain}/media/photos/{photo_id}/{img_name}{query_params}"

        img_data = _download_image(img_url)
        if not img_data:
            return jsonify({"success": False, "error": "下载图片失败"}), 502

        descrambled = _descramble_image(img_data, scramble_id, photo_id, img_name_no_ext)
        return send_file(io.BytesIO(descrambled), mimetype='image/png')
    except Exception as e:
        return source_error(_log, '在线图片', photo_id, e)


def _try_serve_local_image(album, photo, photo_id, img_name, page_index):
    """尝试从本地文件或 ZIP 提供图片。成功返回 Flask response，失败返回 None。"""
    from routes.api_local import _find_album_dir, _find_zip_for_album

    album_title = (getattr(album, 'name', '') or getattr(album, 'title', '') or '').strip()
    album_id = str(getattr(album, 'album_id', '') or '').strip()
    if not album_title and not album_id:
        return None

    ep_sort = '000'
    episodes = getattr(album, 'episode_list', []) or []
    for ep in episodes:
        pid = ep[0] if isinstance(ep, (list, tuple)) else ep.get('photo_id', '')
        if str(pid) == str(photo_id):
            ep_sort = str(ep[1] if isinstance(ep, (list, tuple)) and len(ep) > 1
                          else ep.get('sort', '0') or '0').zfill(3)
            break

    ext = img_name.rsplit('.', 1)[-1].lower() if '.' in img_name else 'webp'
    mime_map = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
                'png': 'image/png', 'webp': 'image/webp',
                'gif': 'image/gif', 'bmp': 'image/bmp'}

    album_dir = _find_album_dir(album_title, album_id or None)
    if album_dir:
        local_filename = f'{ep_sort}_{img_name}'
        local_path = normalize_under(album_dir, local_filename)
        if local_path and os.path.isfile(local_path):
            return send_file(local_path, mimetype=mime_map.get(ext, 'image/png'))

    if album_id:
        zip_path = _find_zip_for_album(album_id, album_title)
        if zip_path and os.path.isfile(zip_path):
            with borrow_archive(zip_path) as zf:
                if zf is not None:
                    try:
                        zip_filename = f'{ep_sort}_{img_name}'
                        if zip_filename in zf.namelist():
                            data = zf.read(zip_filename)
                            return send_file(io.BytesIO(data),
                                             mimetype=mime_map.get(ext, 'image/png'))
                    except Exception:
                        pass

    return None
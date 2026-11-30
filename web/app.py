"""
JMComic Web UI — Flask 应用主入口
启动方法: python app.py
"""

import os
import sys
import threading
import logging
import socket
import sqlite3

# 配置日志（确保后台线程的日志能输出到控制台）
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(name)s: %(message)s',
    datefmt='%H:%M:%S',
)

# 路径初始化
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from flask import Flask
from cache_files import expire_cache, schedule_cache_sweep
from config import SERVER_HOST, SERVER_PORT, SETTINGS_FILE
from option_builder import load_settings
from db import get_db
from utils.upstream import parse_id, source_error

_log = logging.getLogger('web')


def _prefetch_cdn_domain(app):
    """后台线程：预加载 CDN 域名。仅做一次轻量探测，不写入任何旧缓存。"""
    try:
        from services import jm_client_manager
        client = jm_client_manager.get_public_client()

        for test_id in ('123456', '1', '100'):
            try:
                album = client.get_album_detail(test_id)
                if album and getattr(album, 'episode_list', None):
                    first_ep = album.episode_list[0]
                    photo_id = first_ep[0] if isinstance(first_ep, (list, tuple)) else first_ep.get('photo_id', '')
                    if photo_id:
                        photo = client.get_photo_detail(photo_id, fetch_album=False)
                        if photo:
                            domain = getattr(photo, 'data_original_domain', None)
                            if domain:
                                app.config['cdn_domain'] = domain
                                _log.info(f'CDN 域名已获取: {domain}')
                                return
            except Exception:
                continue
    except Exception as e:
        _log.warning(f'CDN 域名预加载失败: {e}')


def _auto_login(revision):
    """启动时自动登录（如果配置了账号密码）"""
    try:
        from services import jm_client_manager
        settings = load_settings(SETTINGS_FILE)
        username = (settings.get('jm_username') or '').strip()
        password = (settings.get('jm_password') or '').strip()
        if not username or not password:
            return

        client = jm_client_manager.new_auth_client()
        jm_client_manager.authenticate(client, username, password)
        if jm_client_manager.set_auth_client(client, username, expected=revision):
            _log.info('启动时已恢复收藏登录')
    except Exception as e:
        _log.warning('自动登录失败: %s', type(e).__name__)


def _cleanup_cover_cache(max_age_days=7):
    """Keep the established seven-day disk cache retention."""
    root = os.path.join(os.path.dirname(__file__), 'cover_cache')
    count = expire_cache(root, max_age_days)
    if count:
        _log.info('清理 cover_cache 过期文件 %s 个', count)


def create_app():
    """Flask 应用工厂"""
    settings = load_settings(SETTINGS_FILE)
    cover_cache_root = os.path.join(os.path.dirname(__file__), 'cover_cache')
    for d in (settings.get('download_dir', ''), cover_cache_root):
        if d:
            os.makedirs(d, exist_ok=True)
    # 封面解析结果持久化目录：aid → (img_url, scramble_id) JSON,跨进程持久
    os.makedirs(os.path.join(cover_cache_root, '_resolve'), exist_ok=True)
    # 本地封面子目录（避免每次请求 makedirs）
    from routes.api_local import LOCAL_COVER_CACHE_DIR, ONLINE_IMG_CACHE_DIR
    os.makedirs(LOCAL_COVER_CACHE_DIR, exist_ok=True)
    os.makedirs(ONLINE_IMG_CACHE_DIR, exist_ok=True)

    if '--skip-cleanup' not in sys.argv:
        schedule_cache_sweep(cover_cache_root)

    app = Flask(
        __name__,
        template_folder=os.path.join(os.path.dirname(__file__), 'templates'),
        static_folder=os.path.join(os.path.dirname(__file__), 'static')
    )

    from download_manager import DownloadManager

    def get_current_settings():
        return load_settings(SETTINGS_FILE)

    app.config['download_manager'] = DownloadManager(get_current_settings)
    app.config['cdn_domain'] = None

    library = None
    try:
        library = get_db()
        if not library.integrity_check():
            library.close()
            library = None
            import db as _db_mod
            _db_mod._db_instance = None
    except sqlite3.Error as error:
        _log.error('书架数据库无法打开: %s', type(error).__name__)
        import db as _db_mod
        _db_mod._db_instance = None
    app.config['library_db'] = library
    app.config['library_unavailable'] = library is None

    @app.teardown_appcontext
    def close_library_connection(_error):
        if library is not None:
            library.close()

    manager = app.config['download_manager']
    manager.set_db(library)
    if library is not None:
        manager.restore_tasks()

    from routes.api_search import search_bp
    from routes.api_album import album_bp
    from routes.api_download import download_bp
    from routes.api_ranking import ranking_bp
    from routes.api_favorites import favorites_bp
    from routes.api_settings import settings_bp
    from routes.api_cover import cover_bp
    from routes.api_local import local_bp
    from routes.api_stream import stream_bp

    app.register_blueprint(search_bp)
    app.register_blueprint(album_bp)
    app.register_blueprint(download_bp)
    app.register_blueprint(ranking_bp)
    app.register_blueprint(favorites_bp)
    app.register_blueprint(settings_bp)
    app.register_blueprint(cover_bp)
    app.register_blueprint(local_bp)
    app.register_blueprint(stream_bp)

    @app.route('/')
    def index():
        return app.send_static_file('index.html')

    @app.route('/api/okuma/config.json')
    def okuma_library_config():
        from flask import jsonify, request
        title = request.args.get('title', '')
        titles = [title] if title else []
        return jsonify({"titles": titles})

    @app.route('/reader')
    def reader_page():
        return app.send_static_file('reader.html')

    @app.route('/api/okuma/<album_id>/config.json')
    def okuma_title_config(album_id):
        from flask import jsonify
        try:
            album_id = parse_id(album_id)
        except ValueError:
            return jsonify({"error": "Invalid album ID"}), 400
        try:
            from services import jm_client_manager
            client = jm_client_manager.get_public_client()
            album = client.get_album_detail(album_id)
            if not album:
                return jsonify({"error": "Album not found"}), 404

            episodes = getattr(album, 'episode_list', []) or []
            if not episodes:
                return jsonify({"error": "No episodes"}), 404

            volumes = []
            for ep in episodes:
                pid = ep[0] if isinstance(ep, (list, tuple)) else ep.get('photo_id', '')
                if pid:
                    volumes.append(str(pid))

            return jsonify({"fileExtension": ".webp", "volumes": volumes})
        except Exception as e:
            return source_error(_log, '线上目录', album_id, e)

    @app.route('/api/okuma/<album_id>/<photo_id>/config.json')
    def okuma_volume_config(album_id, photo_id):
        from flask import jsonify
        try:
            album_id, photo_id = parse_id(album_id), parse_id(photo_id)
        except ValueError:
            return jsonify({"error": "Invalid album or chapter ID"}), 400
        try:
            cached = None
            if library is not None:
                try:
                    cached = library.get_photo_cache(photo_id)
                except Exception as cache_err:
                    _log.warning('章节 %s 缓存读取失败: %s', photo_id, type(cache_err).__name__)
            if cached and cached.get('num_pages', 0) > 0:
                return jsonify({"numPages": cached['num_pages'], "bookmarks": []})

            # 缓存未命中：走 api_local 的去重+LRU 路径（同一章节多标签并发首载时
            # 只打 1 次 JM API，且带 30s 去重锁等待超时兜底，不会互相阻塞）
            from routes.api_local import _fetch_photo_detail_online
            detail = _fetch_photo_detail_online(photo_id)
            if not detail:
                return jsonify({"error": "Photo not found"}), 404

            num_pages = len(detail.get('page_arr') or [])

            if not num_pages:
                return jsonify({'error': '章节没有可用页面'}), 404
            if library is not None:
                try:
                    library.set_photo_cache(photo_id, album_id, num_pages)
                except Exception as cache_err:
                    _log.warning('章节 %s 缓存写入失败: %s', photo_id, type(cache_err).__name__)
            return jsonify({"numPages": num_pages, "bookmarks": []})
        except Exception as e:
            return source_error(_log, '线上章节', photo_id, e)

    threading.Thread(target=_prefetch_cdn_domain, args=(app,), daemon=True).start()
    from services import jm_client_manager
    revision = jm_client_manager.begin_auth_change()
    threading.Thread(target=_auto_login, args=(revision,), daemon=True).start()

    return app


def _print_lan_info(port):
    """打印 LAN IP，便于局域网访问。"""
    try:
        hostname = socket.gethostname()
        ips = []
        seen = set()
        for info in socket.getaddrinfo(hostname, None):
            ip = info[4][0]
            if ':' not in ip and not ip.startswith('127.') and ip not in seen:
                seen.add(ip)
                ips.append(ip)
        if ips:
            return ', '.join(ips[:3])
    except Exception:
        pass
    return '未知'


if __name__ == '__main__':
    print("=" * 50)
    print("  JMComic Downloader Web UI")
    print(f"  本机访问: http://{SERVER_HOST}:{SERVER_PORT}")
    print(f"  局域网:   http://{_print_lan_info(SERVER_PORT)}:{SERVER_PORT}")
    print("  按 Ctrl+C 停止")
    print("=" * 50)

    app = create_app()
    # 用 waitress 代替 Werkzeug 开发服务器：有界线程池（threads=32），
    # 避免多标签/多连接下线程无上限增长（此前 threaded=True 每个连接一个线程）。
    from waitress import serve
    serve(app, host=SERVER_HOST, port=SERVER_PORT, threads=32)
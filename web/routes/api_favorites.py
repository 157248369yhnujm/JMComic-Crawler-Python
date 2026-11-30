"""收藏夹 API — 登录、查看收藏、添加收藏（支持 Token 过期自动刷新重试）"""

import logging
import time
from threading import Lock

from flask import Blueprint, request, jsonify

from jmcomic.jm_exception import RequestRetryAllFailException, ResponseUnexpectedException
from services import jm_client_manager
from utils.upstream import parse_id
from utils.serialize import serialize_favorites_page

favorites_bp = Blueprint('favorites', __name__)
_log = logging.getLogger('web.favorites')
_favorite_locks = tuple(Lock() for _ in range(64))


def get_auth_client():
    """委托给统一管理器；Token 即将过期时会自动刷新。"""
    return jm_client_manager.get_auth_client()


def get_client():
    return jm_client_manager.get_public_client()


def _upstream_status(error):
    context = getattr(error, 'context', {})
    response = context.get('resp')
    if response is None:
        return None
    raw = getattr(response, 'resp', response)
    status = getattr(raw, 'status_code', None)
    if status not in (None, 200):
        return status
    try:
        code = response.json().get('code')
        return int(code) if isinstance(code, (int, str)) else status
    except (AttributeError, TypeError, ValueError, ResponseUnexpectedException):
        return status


def _auth_rejected(error):
    status = _upstream_status(error)
    if status == 401:
        return True
    if status not in (None, 200) or not isinstance(error, ResponseUnexpectedException):
        return False
    message = str(error).lower()
    return any(text in message for text in ('not logged in', 'please log in', '請先登入', '请先登录',
                                           '沒有登入', '没有登录', '請先登錄'))


def _read_with_auth_retry(read):
    for delay in (.15, .35):
        try:
            return read()
        except Exception as error:
            if not _auth_rejected(error):
                raise
            _log.info('上游暂时拒绝认证读取，使用当前会话复查')
        time.sleep(delay)
    return read()


@favorites_bp.route('/api/login', methods=['POST'])
def login():
    body = request.get_json(silent=True)
    username = body.get('username') if isinstance(body, dict) else None
    password = body.get('password') if isinstance(body, dict) else None
    if not isinstance(username, str) or not username.strip() or not isinstance(password, str) or not password.strip():
        return jsonify({"success": False, "error": "请输入用户名和密码"})

    username, password = username.strip(), password.strip()
    revision = jm_client_manager.begin_auth_change()
    phase = '初始化'
    started = time.monotonic()
    try:
        client = jm_client_manager.new_auth_client()
        phase = '认证'
        jm_client_manager.authenticate(client, username, password)
        if not jm_client_manager.set_auth_client(client, username, expected=revision):
            return jsonify({"success": False, "error": "登录状态已变化，请重试"})
    except Exception as error:
        status = _upstream_status(error)
        _log.warning('登录%s失败: exception=%s upstream_status=%s elapsed=%.1fs',
                     phase, type(error).__name__, status, time.monotonic() - started)
        if isinstance(error, TimeoutError) or getattr(error, 'code', None) == 28:
            code, message = 'LOGIN_TIMEOUT', f'登录{phase}超时，请稍后重试'
        elif status == 429:
            code, message = 'LOGIN_RATE_LIMIT', '登录请求过于频繁，请稍后重试'
        elif phase == '认证' and _auth_rejected(error):
            code, message = 'LOGIN_REJECTED', '上游拒绝登录，请核对账号和密码'
        elif isinstance(error, (OSError, RequestRetryAllFailException)) or status is not None and status >= 500:
            code, message = 'LOGIN_UPSTREAM_UNAVAILABLE', f'登录{phase}时上游暂时不可用，请稍后重试'
        else:
            code, message = 'LOGIN_RESPONSE', f'登录{phase}未收到有效响应，请稍后重试'
        return jsonify({"success": False, "code": code, "error": message})

    return jsonify({"success": True, "data": {"username": username, "message": "登录成功"}})


@favorites_bp.route('/api/login/status', methods=['GET'])
def login_status():
    username = jm_client_manager.get_auth_username()
    return jsonify({
        "success": True,
        "data": {"logged_in": bool(username), "username": username}
    })


@favorites_bp.route('/api/logout', methods=['POST'])
def logout():
    jm_client_manager.clear_auth_client()
    return jsonify({"success": True, "data": {"message": "已退出登录"}})


@favorites_bp.route('/api/favorites', methods=['GET'])
def get_favorites():
    try:
        page_num = int(request.args.get('page', '1'))
        if page_num < 1:
            raise ValueError
    except ValueError:
        return jsonify({"success": False, "code": "INVALID_QUERY", "error": "收藏夹页码无效"}), 400
    try:
        client, username = get_auth_client()
        if client is None:
            return jsonify({"success": False, "error": "请先登录"})

        order_by = request.args.get('order_by', 'mr')
        folder_id = request.args.get('folder_id', '0')

        options = {'page': page_num, 'order_by': order_by, 'folder_id': folder_id}
        try:
            page = _read_with_auth_retry(lambda: client.favorite_folder(**options))
        except Exception as error:
            if not _auth_rejected(error):
                raise
            refreshed = jm_client_manager.refresh_auth_client(client, username)
            if refreshed is None:
                return jsonify({"success": False, "code": "AUTH_REJECTED",
                                "error": "上游暂时未接受当前会话，请重试。持续失败时可退出后重新登录。"})
            page = _read_with_auth_retry(lambda: refreshed.favorite_folder(**options))

        data = serialize_favorites_page(page, requested_page=page_num)
        data['current_page'] = page_num
        return jsonify({"success": True, "data": data})

    except Exception as error:
        _log.warning('读取收藏夹失败: exception=%s upstream_status=%s',
                     type(error).__name__, _upstream_status(error))
        return jsonify({"success": False, "code": "FAVORITES_READ_FAILED",
                        "error": "收藏夹暂时无法读取，请稍后重试"})


def _favorite_result(album_id, wanted=None):
    try:
        aid = parse_id(album_id)
    except ValueError:
        return jsonify({"success": False, "code": "INVALID_ID", "error": "无效的作品编号"}), 400
    try:
        client, username = get_auth_client()
        if client is None:
            if wanted is None:
                return jsonify({"success": True, "data": {"logged_in": False, "favorited": None}})
            return jsonify({"success": False, "error": "请先登录"})
        lock = _favorite_locks[hash((username, aid)) % len(_favorite_locks)]
        with lock:
            if jm_client_manager.get_auth_username() != username:
                return jsonify({"success": False, "error": "登录状态已变化，请重试"})
            body = request.get_json(silent=True)
            folder = body.get('folder_id', '0') if isinstance(body, dict) else '0'

            def apply_desired_state(active_client):
                current = _read_with_auth_retry(lambda: active_client.is_album_favorited(aid))
                if wanted is None or current == wanted:
                    return current
                try:
                    if hasattr(active_client, 'set_album_favorited'):
                        active_client.set_album_favorited(aid, wanted)
                    else:
                        write = active_client.add_favorite_album if wanted else active_client.delete_favorite_album
                        write(aid, folder_id=folder)
                except Exception as error:
                    if _auth_rejected(error):
                        raise
                    _log.warning('收藏更新 JM%s 返回不明确: %s', aid, type(error).__name__)
                    if _read_with_auth_retry(lambda: active_client.is_album_favorited(aid)) != wanted:
                        raise error
                return wanted

            try:
                current = apply_desired_state(client)
            except Exception as error:
                if not _auth_rejected(error):
                    raise
                refreshed = jm_client_manager.refresh_auth_client(client, username)
                if refreshed is None:
                    return jsonify({"success": False, "code": "AUTH_REJECTED",
                                    "error": "上游暂时未接受当前会话，请重试。持续失败时可退出后重新登录。"})
                current = apply_desired_state(refreshed)
    except Exception as error:
        _log.warning('收藏操作 JM%s 失败: %s', aid, type(error).__name__)
        return jsonify({"success": False, "error": "无法确认收藏状态，请刷新后重试"})

    data = {"logged_in": True, "album_id": aid, "favorited": current}
    if wanted is not None:
        data["message"] = "已添加到收藏夹" if wanted else "已取消收藏"
    return jsonify({"success": True, "data": data})


@favorites_bp.get('/api/favorites/status/<album_id>')
def favorite_status(album_id):
    return _favorite_result(album_id)


@favorites_bp.post('/api/favorites/add/<album_id>')
def add_favorite(album_id):
    return _favorite_result(album_id, True)


@favorites_bp.delete('/api/favorites/<album_id>')
def remove_favorite(album_id):
    return _favorite_result(album_id, False)

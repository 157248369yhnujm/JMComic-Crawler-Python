"""集中化 JMClient 管理。

- ``get_public_client()``  用于无需登录的接口（搜索、详情、封面等）
- ``get_auth_client()``    用于收藏夹等需登录的接口
- ``invalidate()``         设置变更或手动失效，强制重建

该模块替换了过去散落在多个 Blueprint 里的本地缓存，
避免同一进程内出现多份不一致的 client 对象。
"""

import logging
import threading
import time
from urllib.parse import urlsplit

from services.auth_session import AuthSessionPostman
from typing import Optional, Tuple

_log = logging.getLogger('web.client')

_lock = threading.Lock()
_public_build_lock = threading.Lock()
_auth_refresh_lock = threading.Lock()
_public_client = None
_public_client_born: float = 0.0
_public_generation = 0
_auth_client = None
_auth_username: Optional[str] = None
_auth_login_time: float = 0.0
_auth_generation = 0
_public_signature: Optional[Tuple] = None
_auth_signature: Optional[Tuple] = None
_settings_signature: Optional[Tuple] = None

# Token 有效期约 4 小时，提前 30 分钟刷新
TOKEN_TTL = 4 * 3600
TOKEN_REFRESH_BEFORE = 1800

_PUBLIC_SIG_KEYS = ('download_dir', 'proxy', 'client_impl', 'retry_times')
_AUTH_SIG_KEYS = ('proxy', 'client_impl', 'jm_username', 'jm_password')


def _compute_settings_signature(keys=None) -> Tuple:
    """根据 user_settings.json 内容生成签名，用于检测设置变更。"""
    from config import SETTINGS_FILE
    from option_builder import load_settings
    settings = load_settings(SETTINGS_FILE)
    if keys is None:
        keys = ('download_dir', 'proxy', 'client_impl', 'retry_times',
                'jm_username', 'jm_password')
    return tuple(settings.get(k, '') for k in keys)


def _signature_changed() -> bool:
    global _settings_signature
    sig = _compute_settings_signature()
    if _settings_signature is None:
        _settings_signature = sig
        return False
    return sig != _settings_signature


def _mark_signature():
    global _settings_signature, _public_signature, _auth_signature
    _settings_signature = _compute_settings_signature()
    _public_signature = _compute_settings_signature(_PUBLIC_SIG_KEYS)
    _auth_signature = _compute_settings_signature(_AUTH_SIG_KEYS)


def _build_client(postman_factory=None):
    """构建一个新客户端（始终用最新设置）。"""
    from config import SETTINGS_FILE
    from option_builder import load_settings, build_option
    # token/ts 单例缓存跨 client 共享，手动构建前 del，避免首 token 过老导致 401
    try:
        from jmcomic.jm_config import JmModuleConfig
        delattr(JmModuleConfig, '__cache_get_fix_ts_token_tokenparam__')
    except (AttributeError, ImportError):
        pass
    # 用完整用户设置构建（proxy/retry_times 等），与 _compute_settings_signature
    # 的变更检测键保持一致——共享 client 也能继承代理等配置。
    option = build_option(load_settings(SETTINGS_FILE))
    return option.new_jm_client(postman_factory=postman_factory)


def _close_auth_client(client):
    postman = getattr(client, "postman", None)
    if isinstance(postman, AuthSessionPostman):
        postman.close()


def invalidate(reason: str = 'manual', *, keep_auth: bool = False):
    """清空客户端缓存。keep_auth=True 时仅重建公共客户端，保留已登录会话。"""
    global _public_client, _public_client_born, _public_generation
    global _auth_client, _auth_username, _auth_login_time, _auth_generation
    previous_auth = None
    with _lock:
        _log.info(f'[ClientMgr] invalidate: {reason} (keep_auth={keep_auth})')
        _public_client = None
        _public_client_born = 0.0
        _public_generation += 1
        if not keep_auth:
            previous_auth = _auth_client
            _auth_client = None
            _auth_username = None
            _auth_login_time = 0.0
            _auth_generation += 1
        _mark_signature()
    _close_auth_client(previous_auth)


def get_public_client():
    """Refresh the public client without holding the lock used by login and logout."""
    global _public_client, _public_client_born, _public_generation, _public_signature
    freshness = TOKEN_TTL - TOKEN_REFRESH_BEFORE
    while True:
        pub_sig = _compute_settings_signature(_PUBLIC_SIG_KEYS)
        with _lock:
            sig_changed = _public_signature is not None and pub_sig != _public_signature
            if sig_changed:
                _public_client = None
                _public_client_born = 0.0
                _public_generation += 1
                _public_signature = pub_sig
            elif _public_signature is None:
                _public_signature = pub_sig
            current = _public_client
            if current is not None and time.time() - _public_client_born <= freshness:
                return current

        if not _public_build_lock.acquire(blocking=current is None):
            return current
        try:
            pub_sig = _compute_settings_signature(_PUBLIC_SIG_KEYS)
            with _lock:
                if _public_signature is not None and pub_sig != _public_signature:
                    _public_client = None
                    _public_client_born = 0.0
                    _public_generation += 1
                    _public_signature = pub_sig
                current = _public_client
                if current is not None and time.time() - _public_client_born <= freshness:
                    return current
                generation = _public_generation

            try:
                client = _build_client()
            except Exception as error:
                with _lock:
                    if generation != _public_generation:
                        continue
                if current is None:
                    raise
                _log.warning('公共客户端刷新失败: %s', type(error).__name__)
                return current

            with _lock:
                if generation != _public_generation:
                    continue
                _public_client = client
                _public_client_born = time.time()
                _public_signature = pub_sig
                return client
        finally:
            _public_build_lock.release()


def get_auth_client() -> Tuple[Optional[object], Optional[str]]:
    """Take an auth snapshot, then refresh it outside the shared client lock."""
    global _auth_client, _auth_username, _auth_login_time, _auth_generation, _auth_signature
    previous_auth = None
    auth_sig = _compute_settings_signature(_AUTH_SIG_KEYS)
    with _lock:
        if _auth_signature is not None and auth_sig != _auth_signature:
            previous_auth = _auth_client
            _auth_client = None
            _auth_username = None
            _auth_login_time = 0.0
            _auth_generation += 1
            _auth_signature = auth_sig
        elif _auth_signature is None:
            _auth_signature = auth_sig
        client, username = _auth_client, _auth_username
        expires_soon = time.time() - _auth_login_time > TOKEN_TTL - TOKEN_REFRESH_BEFORE
    _close_auth_client(previous_auth)

    if client and username and expires_soon:
        try:
            refresh_auth_client(client, username)
        except Exception as error:
            _log.warning('收藏登录状态刷新失败: %s', type(error).__name__)
        with _lock:
            return _auth_client, _auth_username
    return client, username


def new_auth_client():
    return _build_client(postman_factory=AuthSessionPostman)


def authenticate(client, username, password):
    try:
        response = client.login(username, password)
        if not isinstance(getattr(client, 'postman', None), AuthSessionPostman):
            return
        # The authenticated cookie can be rejected by the other mirrors.
        origin = urlsplit(response.url).netloc
        for domain in client.get_domain_list():
            if urlsplit(client.of_api_url('/', domain)).netloc == origin:
                client.domain_list = [domain]
                return
    except BaseException:
        _close_auth_client(client)
        raise


def begin_auth_change():
    """Reserve a revision so an older sign-in cannot outlive a logout or newer sign-in."""
    global _auth_generation
    with _lock:
        _auth_generation += 1
        return _auth_generation


def refresh_auth_client(client, username):
    with _auth_refresh_lock:
        with _lock:
            if not _auth_client or _auth_username != username:
                return None
            if _auth_client is not client:
                return _auth_client
            generation = _auth_generation

        stored_user, password = _stored_credentials()
        if stored_user != username or not password:
            return None
        renewed = new_auth_client()
        authenticate(renewed, username, password)
        if set_auth_client(renewed, username, expected=generation):
            return renewed
        return None


def set_auth_client(client, username: str, expected=None):
    """Publish an authenticated client if the login intent is still current."""
    global _auth_client, _auth_username, _auth_login_time, _auth_generation, _auth_signature
    auth_sig = _compute_settings_signature(_AUTH_SIG_KEYS)
    with _lock:
        accepted = expected is None or _auth_generation == expected
        if accepted:
            discarded = _auth_client if _auth_client is not client else None
            _auth_client = client
            _auth_username = username
            _auth_login_time = time.time()
            _auth_generation += 1
            _auth_signature = auth_sig
        else:
            discarded = client if client is not _auth_client else None
    _close_auth_client(discarded)
    return accepted


def clear_auth_client(expected=None):
    global _auth_client, _auth_username, _auth_login_time, _auth_generation
    with _lock:
        if expected is not None and _auth_generation != expected:
            return
        previous_auth = _auth_client
        _auth_client = None
        _auth_username = None
        _auth_login_time = 0.0
        _auth_generation += 1
    _close_auth_client(previous_auth)


def get_auth_username() -> Optional[str]:
    return _auth_username


def _stored_credentials() -> Tuple[Optional[str], Optional[str]]:
    from option_builder import load_settings
    from config import SETTINGS_FILE
    settings = load_settings(SETTINGS_FILE)
    u = (settings.get('jm_username') or '').strip()
    p = (settings.get('jm_password') or '').strip()
    return (u, p) if u and p else (None, None)


def get_cdn_domain() -> Optional[str]:
    """从已加载的 client 推断域名（不触发网络请求）。"""
    with _lock:
        client = _public_client
    if client is None:
        return None
    domain = getattr(client, 'domain', None)
    if domain:
        return domain
    domains = getattr(client, 'domain_list', None)
    return domains[0] if domains else None

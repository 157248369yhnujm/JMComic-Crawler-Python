"""将用户设置（JSON）转换为 jmcomic 的 JmOption 对象"""

from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
import json
import logging
import stat
import threading
import os
import types


_log = logging.getLogger('web.settings')
_settings_lock = threading.RLock()


def load_settings(settings_file: str) -> dict:
    from config import DEFAULT_SETTINGS

    try:
        with open(settings_file, 'r', encoding='utf-8') as file:
            saved = json.load(file)
        if isinstance(saved, dict):
            return {**DEFAULT_SETTINGS, **saved}
        _log.warning('设置文件的内容必须是 JSON 对象')
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as error:
        _log.warning('读取设置失败: %s', type(error).__name__)
    return DEFAULT_SETTINGS.copy()


@contextmanager
def _settings_writer(settings_file):
    path = Path(settings_file).resolve()
    with _settings_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != 'posix':
            yield path
            return
        import fcntl
        with path.with_name(path.name + '.lock').open('a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield path


def _write_settings(path, settings):
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                prefix='.settings-', suffix='.tmp', delete=False) as file:
            temporary = Path(file.name)
            if path.exists():
                temporary.chmod(stat.S_IMODE(path.stat().st_mode))
            json.dump(settings, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_settings(settings_file: str, settings: dict):
    with _settings_writer(settings_file) as path:
        _write_settings(path, settings)


def update_settings(settings_file: str, updates: dict) -> dict:
    with _settings_writer(settings_file) as path:
        current = load_settings(path)
        current.update(updates)
        _write_settings(path, current)
    return current


ALLOWED_CLIENT_IMPLS = {'api', 'html'}
ALLOWED_IMAGE_SUFFIXES = {'', '.jpg', '.jpeg', '.png', '.webp', '.gif'}
PROXY_SCHEMES = ('http://', 'https://', 'socks4://', 'socks5://', 'socks5h://')


def parse_proxy_url(value: str) -> str:
    from urllib.parse import urlsplit

    proxy = value.strip()
    if not proxy.lower().startswith(PROXY_SCHEMES) or any(char.isspace() for char in proxy):
        raise ValueError('请输入包含主机名的 HTTP、HTTPS 或 SOCKS 代理地址')
    try:
        address = urlsplit(proxy)
        port = address.port
    except ValueError as error:
        raise ValueError('代理地址的主机名或端口无效') from error
    if (not address.hostname or port == 0 or address.path not in ('', '/')
            or address.query or address.fragment):
        raise ValueError('代理地址的主机名或端口无效')
    return proxy


def validate_settings_updates(updates: dict) -> dict:
    """校验并规范化设置更新字典，拒绝非法键、错误类型或越界值。"""
    from config import DEFAULT_SETTINGS

    if not isinstance(updates, dict) or not updates:
        raise ValueError('请提供要更新的设置')

    unknown = [k for k in updates if k not in DEFAULT_SETTINGS]
    if unknown:
        raise ValueError(f'包含未知的设置项: {", ".join(map(str, unknown[:5]))}')

    clean: dict = {}
    int_bounds = {
        'thread_count_image': (1, 100),
        'thread_count_photo': (1, 50),
        'retry_times': (0, 20),
        'max_parallel_downloads': (1, 20),
    }
    bool_keys = {'zip_enabled', 'zip_delete_after', 'dedup_similar'}
    str_keys = {'download_dir', 'proxy', 'jm_username', 'jm_password'}

    for key, val in updates.items():
        if key in int_bounds:
            lo, hi = int_bounds[key]
            if isinstance(val, bool) or not isinstance(val, int):
                if isinstance(val, str) and val.strip().isdigit():
                    val = int(val.strip())
                else:
                    raise ValueError(f'{key} 必须是整数')
            if val < lo or val > hi:
                raise ValueError(f'{key} 必须在 {lo}~{hi} 之间')
            clean[key] = val
        elif key in bool_keys:
            if not isinstance(val, bool):
                raise ValueError(f'{key} 必须是布尔值')
            clean[key] = val
        elif key == 'client_impl':
            if not isinstance(val, str) or val not in ALLOWED_CLIENT_IMPLS:
                raise ValueError('client_impl 仅支持 api 或 html')
            clean[key] = val
        elif key == 'image_suffix':
            if val is None or val in ('', 'null', 'None'):
                clean[key] = None
            elif isinstance(val, str):
                s = val.strip().lower()
                if s and not s.startswith('.'):
                    s = '.' + s
                if s not in ALLOWED_IMAGE_SUFFIXES:
                    raise ValueError('不支持的图片转换格式')
                clean[key] = s or None
            else:
                raise ValueError('image_suffix 格式无效')
        elif key in str_keys:
            if val is None:
                val = ''
            if not isinstance(val, str) or '\x00' in val or '\n' in val or '\r' in val:
                raise ValueError(f'{key} 格式无效')
            if key == 'proxy':
                p = val.strip()
                if p and p not in ('null', 'None'):
                    clean[key] = parse_proxy_url(p)
                else:
                    clean[key] = ''
            else:
                clean[key] = val.strip() if key == 'download_dir' else val

    return clean


def _coerce_int(val, default: int, lo: int, hi: int) -> int:
    try:
        if isinstance(val, bool) or val is None or val == '':
            return default
        n = int(val)
        return max(lo, min(hi, n))
    except (TypeError, ValueError):
        return default


def build_option_yaml(settings: dict) -> str:
    # 默认指向项目根 downloads/JMComic（与 config.DEFAULT_SETTINGS 一致），
    # 避免缺省时回退到 Windows 风格盘符路径而在 Linux 上生成字面名为 D: 的目录
    default_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'downloads', 'JMComic')
    raw_dir = settings.get('download_dir') or default_dir
    download_dir = os.path.normpath(str(raw_dir))
    proxy = settings.get('proxy', '')
    thread_image = _coerce_int(settings.get('thread_count_image', 20), 20, 1, 100)
    thread_photo = _coerce_int(settings.get('thread_count_photo', 3), 3, 1, 50)
    image_suffix = settings.get('image_suffix', None)
    client_impl = settings.get('client_impl', 'api')
    if client_impl not in ALLOWED_CLIENT_IMPLS:
        client_impl = 'api'
    # web 场景默认 2 次重试：配合下面 postman timeout=10，单次 API 失败最多 ~1 分钟，
    # 避免 JM 端抖动时重试链（retry×域名轮换）拖垮多标签并发请求
    retry_times = _coerce_int(settings.get('retry_times', 2), 2, 0, 20)
    dedup_similar = 'true' if bool(settings.get('dedup_similar', False)) else 'false'

    # 代理
    if isinstance(proxy, str) and proxy.strip() and proxy.strip() not in ('null', 'None'):
        proxy_line = f"      proxies: {json.dumps(proxy.strip(), ensure_ascii=False)}"
    else:
        proxy_line = "      proxies: null"

    # 后缀
    if not image_suffix or image_suffix in ('null', 'None', ''):
        suffix_line = "    suffix: null"
    else:
        suffix_line = f"    suffix: {json.dumps(str(image_suffix), ensure_ascii=False)}"

    # ZIP 由 download_manager 自己处理（更可靠），这里不再配置 jmcomic 插件

    # dir_rule: Bd/Atitle → 每个漫画有自己的文件夹，图片和压缩包都在里面
    yaml_str = f"""log: true
dir_rule:
  rule: Bd / Atitle
  base_dir: {json.dumps(download_dir, ensure_ascii=False)}
  normalize_zh: null
download:
  cache: false
  deduplicate: {dedup_similar}
  image:
    decode: true
{suffix_line}
  threading:
    image: {thread_image}
    photo: {thread_photo}
client:
  impl: {json.dumps(client_impl, ensure_ascii=False)}
  async_impl: async_api
  retry_times: {retry_times}
  request_retry_budget: 25
  # 异步 client 的会话级请求超时（同步 client 由 postman meta_data.timeout 控制）
  timeout: 10
  domain: []
  postman:
    type: curl_cffi
    meta_data:
      impersonate: chrome
      headers: null
      # 全局请求超时：作用于 client 全部 API 调用（含域名探测、cookie 获取），
      # 限制 JM 端无响应时单次请求最多挂 10s，防止多标签并发时线程/连接被无限占住
      timeout: 10
{proxy_line}
plugins:
  after_init: []
  before_album: []
  after_album: []
  before_photo: []
  after_photo: []
  before_image: []
  after_image: []
"""
    return yaml_str


def _attach_custom_image_filename(option):
    # 保存原始方法引用
    _original_decide_image_filename = option.decide_image_filename

    def custom_image_filename(self, image):
        """文件名加章节序号前缀：001_00001.jpg，确保同目录下不冲突"""
        photo = getattr(image, 'from_photo', None)
        if photo:
            raw_idx = getattr(photo, 'album_index', None)
            if raw_idx is None:
                raw_idx = getattr(photo, 'sort', '0') or '0'
            pidx = str(raw_idx).zfill(3)
            return f'{pidx}_{_original_decide_image_filename(image)}'
        return _original_decide_image_filename(image)

    option.decide_image_filename = types.MethodType(custom_image_filename, option)
    return option


def build_option(settings: dict):
    """创建 JmOption，自定义图片文件名确保扁平目录下不冲突"""
    from jmcomic import create_option_by_str

    yaml_str = build_option_yaml(settings)
    option = create_option_by_str(yaml_str)
    return _attach_custom_image_filename(option)


def build_option_with_extras(settings: dict, extras: dict = None):
    """支持 extras: export_zip, export_pdf, export_long_img"""
    merged = dict(settings)
    if extras:
        if extras.get('export_pdf') or extras.get('export_long_img'):
            merged['zip_enabled'] = False

    if extras and extras.get('export_pdf'):
        yaml_str = build_option_yaml(merged)
        yaml_str = yaml_str.replace(
            '  after_album: []',
            """  after_album:
    - plugin: img2pdf
      kwargs:
        dir_rule: Bd / Atitle
        filename_rule: '[JM{Aid}] {Atitle}.pdf'"""
        )
        from jmcomic import create_option_by_str
        return _attach_custom_image_filename(create_option_by_str(yaml_str))

    if extras and extras.get('export_long_img'):
        yaml_str = build_option_yaml(merged)
        yaml_str = yaml_str.replace(
            '  after_album: []',
            """  after_album:
    - plugin: long_img
      kwargs:
        dir_rule: Bd / Atitle
        filename_rule: '[JM{Aid}] {Atitle}.png'"""
        )
        from jmcomic import create_option_by_str
        return _attach_custom_image_filename(create_option_by_str(yaml_str))

    return build_option(merged)

"""设置 API — 读取和保存用户设置"""

import os
from flask import Blueprint, request, jsonify
from utils.responses import err

settings_bp = Blueprint('settings', __name__)
_AUTH_AFFECTING_KEYS = ('proxy', 'client_impl', 'jm_username', 'jm_password')


@settings_bp.route('/api/settings', methods=['GET'])
def get_settings():
    """获取当前用户设置"""
    try:
        from option_builder import load_settings
        from config import SETTINGS_FILE
        settings = load_settings(SETTINGS_FILE)
        return jsonify({"success": True, "data": settings})
    except Exception as e:
        return err(f"获取设置失败: {str(e)}", 500)


@settings_bp.route('/api/settings', methods=['PUT'])
def update_settings():
    """更新用户设置"""
    try:
        from option_builder import (
            load_settings,
            update_settings as write_settings,
            validate_settings_updates,
            build_option,
        )
        from config import SETTINGS_FILE

        body = request.get_json(silent=True)
        try:
            validated = validate_settings_updates(body)
        except ValueError as e:
            return err(str(e), 400, 'INVALID_SETTINGS')

        previous = load_settings(SETTINGS_FILE)
        candidate = {**previous, **validated}
        try:
            build_option(candidate)
        except Exception as e:
            return err(f"设置参数无法生效: {e}", 400, 'INVALID_SETTINGS')

        auth_changed = any(previous.get(k) != candidate.get(k) for k in _AUTH_AFFECTING_KEYS)
        dir_changed = previous.get('download_dir') != candidate.get('download_dir')

        new_dir = candidate.get('download_dir', '')
        if dir_changed and new_dir:
            try:
                os.makedirs(new_dir, exist_ok=True)
            except OSError as e:
                return err(f"无法创建下载目录: {e}", 400, 'INVALID_SETTINGS')

        current = write_settings(SETTINGS_FILE, validated)

        # 单一入口：让集中化的 JMClient 管理器失效缓存；无关偏好变更保留已登录会话
        from services import jm_client_manager
        if auth_changed:
            jm_client_manager.invalidate('settings_updated')
        else:
            jm_client_manager.invalidate('settings_updated', keep_auth=True)

        # 仅在网络/客户端设置变更时重置域名与时间戳缓存
        if auth_changed or previous.get('retry_times') != candidate.get('retry_times'):
            from jmcomic.jm_config import JmModuleConfig
            JmModuleConfig.DOMAIN_API_UPDATED_LIST = None
            JmModuleConfig.DOMAIN_API_RETRY_AT = 0.0
            try:
                delattr(JmModuleConfig, '__cache_get_fix_ts_token_tokenparam__')
            except AttributeError:
                pass

        return jsonify({"success": True, "data": current, "message": "设置已保存"})
    except Exception as e:
        return err(f"保存设置失败: {str(e)}", 500)


@settings_bp.route('/api/settings/clear-credentials', methods=['POST'])
def clear_credentials():
    """清除账号密码 — 让用户在不重启服务的情况下彻底登出"""
    try:
        from option_builder import update_settings as write_settings
        from config import SETTINGS_FILE
        from services import jm_client_manager

        write_settings(SETTINGS_FILE, {'jm_username': '', 'jm_password': ''})

        jm_client_manager.clear_auth_client()
        jm_client_manager.invalidate('credentials_cleared')

        return jsonify({"success": True, "data": {"message": "凭据已清除"}})
    except Exception as e:
        return err(f"清除凭据失败: {str(e)}", 500)


@settings_bp.route('/api/settings/test-proxy', methods=['POST'])
def test_proxy():
    """测试代理连通性"""
    try:
        from option_builder import parse_proxy_url
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return err('请求体必须是 JSON 对象', 400, 'INVALID_QUERY')

        raw_proxy = body.get('proxy')
        if raw_proxy is None or not isinstance(raw_proxy, str) or not raw_proxy.strip():
            return err('请先填写有效的代理地址（例如 http://127.0.0.1:7890）', 400, 'INVALID_PROXY')

        try:
            proxy = parse_proxy_url(raw_proxy)
        except ValueError as error:
            return err(str(error), 400, 'INVALID_PROXY')

        import requests as req
        proxies = {"http": proxy, "https": proxy}
        try:
            resp = req.get("https://www.google.com", timeout=5, proxies=proxies)
            google_ok = resp.status_code == 200
        except Exception:
            google_ok = False

        jm_ok = False
        from jmcomic import JmCryptoTool, JmModuleConfig
        from jmcomic.common import time_stamp

        domains = list(JmModuleConfig.DOMAIN_API_UPDATED_LIST or JmModuleConfig.DOMAIN_API_LIST)
        if JmModuleConfig.FLAG_USE_FIX_TIMESTAMP:
            _, token, tokenparam = JmModuleConfig.get_fix_ts_token_tokenparam()
        else:
            token, tokenparam = JmCryptoTool.token_and_tokenparam(time_stamp())
        headers = {**JmModuleConfig.APP_HEADERS_TEMPLATE, 'token': token, 'tokenparam': tokenparam}
        for domain in domains[:3]:
            try:
                resp = req.get(
                    f"https://{domain}/setting",
                    timeout=8,
                    proxies=proxies,
                    headers=headers,
                )
                if resp.status_code == 200:
                    jm_ok = True
                    break
            except Exception:
                continue

        return jsonify({
            "success": True,
            "data": {
                "proxy": proxy,
                "google_accessible": google_ok,
                "jm_accessible": jm_ok,
                "message": "代理可用" if (google_ok or jm_ok) else "代理无法连通"
            }
        })
    except Exception as e:
        return err(f"测试失败: {str(e)}", 500)
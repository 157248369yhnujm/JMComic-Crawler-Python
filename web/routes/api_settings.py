"""设置 API — 读取和保存用户设置"""

from flask import Blueprint, request, jsonify

settings_bp = Blueprint('settings', __name__)


@settings_bp.route('/api/settings', methods=['GET'])
def get_settings():
    """获取当前用户设置"""
    try:
        from option_builder import load_settings
        from config import SETTINGS_FILE
        settings = load_settings(SETTINGS_FILE)
        return jsonify({"success": True, "data": settings})
    except Exception as e:
        return jsonify({"success": False, "error": f"获取设置失败: {str(e)}"})


@settings_bp.route('/api/settings', methods=['PUT'])
def update_settings():
    """更新用户设置"""
    try:
        from option_builder import update_settings as write_settings
        from config import SETTINGS_FILE

        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict) or not body:
            return jsonify({"success": False, "error": "请提供要更新的设置"})

        current = write_settings(SETTINGS_FILE, body)

        # 单一入口：让集中化的 JMClient 管理器统一失效所有缓存
        from services import jm_client_manager
        jm_client_manager.invalidate('settings_updated')

        # 重置域名与时间戳缓存（确保代理/账号等变更立即生效）
        from jmcomic.jm_config import JmModuleConfig
        JmModuleConfig.DOMAIN_API_UPDATED_LIST = None
        JmModuleConfig.DOMAIN_API_RETRY_AT = 0.0
        try:
            delattr(JmModuleConfig, '__cache_get_fix_ts_token_tokenparam__')
        except AttributeError:
            pass

        return jsonify({"success": True, "data": current, "message": "设置已保存"})
    except Exception as e:
        return jsonify({"success": False, "error": f"保存设置失败: {str(e)}"})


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
        return jsonify({"success": False, "error": f"清除凭据失败: {str(e)}"})


@settings_bp.route('/api/settings/test-proxy', methods=['POST'])
def test_proxy():
    """测试代理连通性"""
    try:
        body = request.get_json(silent=True) or {}
        proxy = body.get('proxy', 'http://127.0.0.1:7890')

        import requests as req
        try:
            proxies = {"http": proxy, "https": proxy} if proxy else None
            resp = req.get("https://www.google.com", timeout=5, proxies=proxies)
            google_ok = resp.status_code == 200
        except Exception:
            google_ok = False

        try:
            resp = req.get("https://www.cdnhjk.net/setting", timeout=10, proxies=proxies)
            jm_ok = resp.status_code == 200
        except Exception:
            jm_ok = False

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
        return jsonify({"success": False, "error": f"测试失败: {str(e)}"})
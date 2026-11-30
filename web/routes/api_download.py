"""下载 API — 启动、状态查询、取消、历史管理"""

import logging

from flask import Blueprint, current_app, request, jsonify
from utils.responses import err

download_bp = Blueprint('download', __name__)
_log = logging.getLogger(__name__)


def _download_body():
    body = request.get_json(silent=True) if request.is_json else {}
    if not isinstance(body, dict):
        raise ValueError('需要 JSON 对象')
    extras = {key: body.get(key, False) for key in ('export_zip', 'export_pdf', 'export_long_img')}
    if any(not isinstance(value, bool) for value in extras.values()):
        raise ValueError('导出选项必须为布尔值')
    return body, extras


@download_bp.before_request
def require_download_storage():
    if request.method != 'GET' and current_app.config.get('library_unavailable'):
        return err('书架数据库不可用，暂时无法修改下载任务', 503, 'LIBRARY_UNAVAILABLE')


def get_manager():
    return current_app.config['download_manager']


@download_bp.route('/api/download/album/<jm_id>', methods=['POST'])
def start_album_download(jm_id):
    """启动本子下载"""
    try:
        body, extras = _download_body()
        force = body.get('force', False)
        if not isinstance(force, bool):
            raise ValueError('force 必须为布尔值')
        manager = get_manager()
        task_id = manager.start_album_download(jm_id, extras, force=force)
        if task_id is None:
            return jsonify({
                "success": True,
                "data": {"task_id": None, "skipped": True, "message": "本本已在本地存在"}
            })
        return jsonify({"success": True, "data": {"task_id": task_id, "skipped": False}})
    except ValueError as error:
        return err(str(error), 400)
    except Exception:
        _log.exception('无法提交作品下载任务')
        return err('启动下载失败', 500)


@download_bp.route('/api/download/photo/<jm_id>', methods=['POST'])
def start_photo_download(jm_id):
    """启动章节下载"""
    try:
        _, extras = _download_body()
        manager = get_manager()
        task_id = manager.start_photo_download(jm_id, extras)
        return jsonify({"success": True, "data": {"task_id": task_id}})
    except ValueError as error:
        return err(str(error), 400)
    except Exception:
        _log.exception('无法提交章节下载任务')
        return err('启动下载失败', 500)


@download_bp.route('/api/download/batch', methods=['POST'])
def start_batch_download():
    """批量下载"""
    try:
        body, extras = _download_body()
        jm_ids = body.get('ids', [])
        dtype = body.get('type', 'album')
        if not isinstance(jm_ids, list) or not jm_ids:
            raise ValueError('请提供要下载的 ID 数组')
        if dtype not in ('album', 'photo'):
            raise ValueError('下载类型必须为 album 或 photo')
        if body.get('dedup') is not None and not isinstance(body['dedup'], bool):
            raise ValueError('dedup 必须为布尔值')
        if body.get('meta') is not None and not isinstance(body['meta'], list):
            raise ValueError('meta 必须为数组')

        manager = get_manager()
        task_ids, skipped, skipped_similar, failed = manager.start_batch_download(
            jm_ids, dtype, extras, dedup=body.get('dedup'), meta=body.get('meta'))
        return jsonify({
            "success": True,
            "data": {
                "task_ids": task_ids,
                "skipped": [{"album_id": aid, "reason": "already downloaded"} for aid in skipped],
                "skipped_similar": skipped_similar,
                "failed": failed,
                "count": len(task_ids),
                "skipped_count": len(skipped),
                "skipped_similar_count": len(skipped_similar),
                "failed_count": len(failed),
            }
        })
    except ValueError as error:
        return err(str(error), 400)
    except Exception:
        _log.exception('无法提交批量下载任务')
        return err('批量下载失败', 500)


@download_bp.route('/api/download/status/<task_id>', methods=['GET'])
def get_download_status(task_id):
    """查询下载任务状态"""
    try:
        manager = get_manager()
        task = manager.get_task(task_id)
        if task is None:
            return err('任务不存在', 404)
        return jsonify({"success": True, "data": task.to_dict()})
    except Exception:
        _log.exception('无法读取下载任务')
        return err('无法读取下载任务', 500)


@download_bp.route('/api/download/list', methods=['GET'])
def list_downloads():
    """列出所有下载任务"""
    try:
        manager = get_manager()
        tasks = manager.list_tasks()
        return jsonify({
            "success": True,
            "data": {
                "tasks": [t.to_dict() for t in tasks],
                "active_count": sum(1 for t in tasks if t.status in ('pending', 'queued', 'running'))
            }
        })
    except Exception:
        _log.exception('无法读取下载列表')
        return err('无法读取下载列表', 500)


@download_bp.route('/api/download/cancel/<task_id>', methods=['POST'])
def cancel_download(task_id):
    """取消下载任务"""
    try:
        manager = get_manager()
        success = manager.cancel_task(task_id)
        if success:
            return jsonify({"success": True, "data": {"message": "已发送取消信号"}})
        if manager.get_task(task_id) is None:
            return err('任务不存在', 404)
        return err('任务当前无法取消', 409)
    except Exception:
        _log.exception('取消下载失败')
        return err('取消下载失败', 500)


@download_bp.route('/api/download/cancel-all', methods=['POST'])
def cancel_all_downloads():
    """取消全部下载任务，并删除未下载完成的临时文件"""
    try:
        manager = get_manager()
        result = manager.cancel_all_tasks()
        return jsonify({"success": True, "data": result})
    except Exception:
        _log.exception('取消全部下载失败')
        return err('取消全部下载失败', 500)


@download_bp.route('/api/download/history', methods=['DELETE'])
def clear_history():
    """清除下载历史"""
    try:
        manager = get_manager()
        count = manager.clear_history()
        return jsonify({"success": True, "data": {"cleared": count}})
    except Exception:
        _log.exception('清理下载历史失败')
        return err('清理下载历史失败', 500)

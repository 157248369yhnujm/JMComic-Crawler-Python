"""统一的 JSON 响应封装。"""

from typing import Any, Optional

from flask import jsonify


def ok(data: Any = None, message: Optional[str] = None, status: int = 200):
    """成功响应: {"success": True, "data": ..., "message": ...}"""
    payload = {"success": True}
    if data is not None:
        payload["data"] = data
    if message:
        payload["message"] = message
    response = jsonify(payload)
    response.status_code = status
    return response


def err(message: str, status: int = 400, code: Optional[str] = None):
    """失败响应: {"success": False, "error": "...", "code": "..."}"""
    payload = {"success": False, "error": message}
    if code:
        payload["code"] = code
    response = jsonify(payload)
    response.status_code = status
    return response

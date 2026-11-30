"""路径拼接与安全校验工具。"""

import os
from typing import Optional, Union


class UnsafePathError(ValueError):
    """当用户提供的路径片段会导致越界时抛出。"""


def safe_join(base: str, *parts: Union[str, os.PathLike]) -> str:
    """在 base 之下安全地拼接路径。

    - 禁止 ``..``、绝对路径前缀
    - 用 ``os.path.realpath`` 解析符号链接
    - 确保最终路径仍在 ``base`` 的真实路径之下
    """
    if not base:
        raise UnsafePathError("base 路径为空")

    str_parts = [os.fspath(p) for p in parts]
    if any(not isinstance(p, str) or "\x00" in p for p in str_parts) or "\x00" in str(base):
        raise UnsafePathError("路径包含非法空字节")

    try:
        base_real = os.path.realpath(base)
        candidate = os.path.realpath(os.path.join(base_real, *str_parts))
        common = os.path.commonpath([base_real, candidate])
    except (ValueError, TypeError, OSError) as e:
        raise UnsafePathError(f"路径解析失败: {e}") from e

    if common != base_real or (str_parts and candidate == base_real):
        raise UnsafePathError("路径超出允许范围")
    return candidate


def is_safe_segment(segment: str) -> bool:
    """判断单个文件名/目录名片段是否安全（不包含 ..、分隔符、绝对前缀）。"""
    if not segment:
        return False
    if segment in (".", ".."):
        return False
    if os.path.isabs(segment):
        return False
    # Windows 分隔符也拒绝，避免跨平台兼容问题
    if "/" in segment or "\\" in segment:
        return False
    if "\x00" in segment:
        return False
    return True


def normalize_under(base: str, *parts: str) -> Optional[str]:
    """若 parts 都合法，则返回拼接后的真实路径；否则返回 None。"""
    for p in parts:
        if not is_safe_segment(p):
            return None
    try:
        return safe_join(base, *parts)
    except UnsafePathError:
        return None

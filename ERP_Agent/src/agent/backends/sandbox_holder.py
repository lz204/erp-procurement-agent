"""
沙箱持有器（P0：按用户隔离）

原实现是全局单例 `_active_sandbox`，多租户下会串用户：
用户 A 的 Agent 创建沙箱后覆盖全局，用户 B 的工具就会操作 A 的沙箱。

现在改为：user_id → sandbox 的映射表。
工具层通过 get_sandbox() 获取【当前请求用户】的沙箱
（用户来自 request_context，即服务端认证身份）。

兼容旧调用：set_sandbox(sandbox) 不传 user_id 时仍写入 "default" 键；
但 get_sandbox() 对没有身份的用户不会回退到 "default"，避免匿名请求
串用到别人的沙箱。
"""
from __future__ import annotations

import hashlib
import re
import threading
from typing import Optional

# user_id → sandbox
_sandboxes: dict[str, object] = {}
_lock = threading.Lock()


def sandbox_name_for_user(user_id: str) -> str:
    """按用户生成唯一容器名（净化前缀 + user_id 哈希，避免净化碰撞）。"""
    if not user_id or not isinstance(user_id, str):
        raise ValueError("user_id is required for a per-user sandbox")
    prefix = re.sub(r"[^A-Za-z0-9_-]", "_", user_id).strip("_")[:20] or "user"
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:12]
    return f"erp-sandbox-{prefix}-{digest}"


def sandbox_labels_for_user(user_id: str) -> dict[str, str]:
    """沙箱归属标签：下载工具在连接容器前会再次核对这些标签。"""
    if not user_id or not isinstance(user_id, str):
        raise ValueError("user_id is required for sandbox labels")
    return {
        "erp.managed": "true",
        "erp.sandbox.user_hash": hashlib.sha256(
            user_id.encode("utf-8")).hexdigest(),
    }


def set_sandbox(sandbox, user_id: str | None = None) -> None:
    """注册某用户的沙箱。

    Args:
        sandbox: 沙箱后端实例
        user_id: 所属用户；不传时从 request_context 取，再没有则 "default"
    """
    if user_id is None:
        try:
            from ..request_context import get_user_id
            user_id = get_user_id() or "default"
        except Exception:
            user_id = "default"
    with _lock:
        _sandboxes[user_id] = sandbox


def clear_sandbox(user_id: str | None = None) -> None:
    """清空某用户的沙箱（沙箱不可用/销毁时调用）。

    不传 user_id 时清空当前请求用户的；再没有则清空 "default"。
    """
    if user_id is None:
        try:
            from ..request_context import get_user_id
            user_id = get_user_id() or "default"
        except Exception:
            user_id = "default"
    with _lock:
        _sandboxes.pop(user_id, None)


def clear_all_sandboxes() -> None:
    with _lock:
        _sandboxes.clear()


def get_sandbox(user_id: str | None = None):
    """获取沙箱实例。

    只返回显式 user_id 或当前请求用户对应的沙箱；
    没有身份或未注册时返回 None，绝不回退到其他用户/默认键。
    """
    if user_id is None:
        try:
            from ..request_context import get_user_id
            user_id = get_user_id() or ""
        except Exception:
            user_id = ""
    with _lock:
        if not user_id:
            return None
        return _sandboxes.get(user_id)


def has_sandbox(user_id: str | None = None) -> bool:
    """检查沙箱是否可用"""
    sb = get_sandbox(user_id)
    if sb is None:
        return False
    try:
        return sb.ping()
    except Exception:
        return False

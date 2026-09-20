"""请求级上下文（contextvars）

为什么用 contextvars 而不是全局变量：
    一个进程同时服务多个用户/多个会话。全局变量会串用户；
    contextvars 在 asyncio 任务间自动隔离，且随任务传播到工具调用。

存放：
- current_user_id  当前登录用户（来自认证，不信任请求体）
- current_thread_id 当前会话线程
- current_approval  当前 HITL 审批（tool_name → approval_id），
                    由审批通过后的 resume 流程设置
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Optional

_current_user_id: ContextVar[str] = ContextVar("current_user_id", default="")
_current_username: ContextVar[str] = ContextVar("current_username", default="")
_current_thread_id: ContextVar[str] = ContextVar("current_thread_id", default="")
# 当前已批准的写操作：{tool_name: approval_id}
_current_approvals: ContextVar[dict] = ContextVar("current_approvals",
                                                  default={})


def set_request_context(user_id: str, username: str = "",
                        thread_id: str = "") -> None:
    _current_user_id.set(user_id or "")
    _current_username.set(username or "")
    _current_thread_id.set(thread_id or "")


def set_thread_id(thread_id: str) -> None:
    _current_thread_id.set(thread_id or "")


def set_approvals(approvals: dict) -> None:
    """设置本次恢复流程中已批准的写操作。"""
    _current_approvals.set(dict(approvals or {}))


def get_user_id() -> str:
    return _current_user_id.get() or ""


def get_username() -> str:
    return _current_username.get() or ""


def get_thread_id() -> str:
    return _current_thread_id.get() or ""


def get_approval_id(tool_name: str) -> Optional[str]:
    """获取某写工具当前的审批令牌（无则 None）。"""
    return (_current_approvals.get() or {}).get(tool_name)


def clear_request_context() -> None:
    _current_user_id.set("")
    _current_username.set("")
    _current_thread_id.set("")
    _current_approvals.set({})

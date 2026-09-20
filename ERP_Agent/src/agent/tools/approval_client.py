"""MCP 客户端侧：审批令牌的获取与请求头注入

写操作工具（order_create 等）在真正调用 MCP 工具前，必须：
1. 从请求上下文取出当前用户的审批令牌（approval_id）
2. 在调用 mock-erp 写接口时通过 X-Approval-Id 头传过去

审批令牌的来源：
- 用户在 HITL 审批卡片点击"批准"
- chat.py 的 resume 流程把 {tool_name: approval_id} 写入请求上下文
- 工具层在调用时读取

如果拿不到令牌（例如直接调用 MCP 工具绕过 Agent），
mock-erp 会返回 403 —— 这就是"服务端强制审批"的落点。
"""
from __future__ import annotations

import json
import os

import httpx

from ..config import SERVICE_TOKEN
from ..log_utils import agent_logger
from ..request_context import get_approval_id, get_user_id

ERP_BASE_URL = os.getenv("ERP_BASE_URL", "http://127.0.0.1:8081")

# 写操作 → 对应的 MCP 工具名（用于审批登记）
_WRITE_TOOL_NAMES = {
    "order_create", "order_update", "order_update_status",
    "alt_save", "inventory_inbound", "inventory_outbound",
    "supplier_create", "supplier_update_status", "part_create",
}


def issue_approval(tool_name: str, approver: str,
                   decision: str = "approved",
                   thread_id: str = "") -> str | None:
    """向 mock-erp 登记一次审批，返回 approval_id。

    调用方是 agent 后端（持有 SERVICE_TOKEN）。
    """
    try:
        resp = httpx.post(
            f"{ERP_BASE_URL}/api/approvals/issue",
            json={
                "tool_name": tool_name,
                "approver": approver,
                "decision": decision,
                "thread_id": thread_id,
            },
            headers={"X-Service-Token": SERVICE_TOKEN},
            timeout=10,
        )
        data = resp.json()
        if data.get("code") == 200:
            return data["data"]["approval_id"]
        agent_logger.warning(
            f"issue_approval failed for {tool_name}: {data.get('message')}")
    except Exception as e:
        agent_logger.warning(f"issue_approval error for {tool_name}: {e}")
    return None


def approval_headers(tool_name: str) -> dict:
    """为写操作工具构造带审批令牌的请求头。

    拿不到令牌时返回空 dict —— 请求仍会发出，
    但 mock-erp 会拒绝（403），这是预期的强制行为。
    """
    headers: dict[str, str] = {}
    if tool_name in _WRITE_TOOL_NAMES:
        approval_id = get_approval_id(tool_name)
        if approval_id:
            headers["X-Approval-Id"] = approval_id
    user_id = get_user_id()
    if user_id:
        headers["X-User-Id"] = user_id
    return headers


def is_write_tool(tool_name: str) -> bool:
    return tool_name in _WRITE_TOOL_NAMES

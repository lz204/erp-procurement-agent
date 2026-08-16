"""审批校验（mock-erp 侧）

所有写接口都必须携带 approval_id，且该审批必须：
- 由 agent 后端在用户 HITL 批准后登记（需 service token）
- tool_name 与当前写操作一致
- decision == "approved"
- 未被使用过（一次性）
- 未过期（默认 10 分钟）

这样直接调 REST / MCP 都无法绕过审批 —— 没有审批令牌的写请求一律 403。
"""
from __future__ import annotations

import os
import secrets
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .resp import err

# 本机运行时从 mock-erp/.env 读取 SERVICE_TOKEN（与 ERP_Agent/.env 保持一致）。
# 已存在的环境变量优先；容器部署直接使用 Compose 注入的环境变量。
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:
    pass

# 服务间共享密钥（agent 后端登记审批时携带）
DEFAULT_SERVICE_TOKEN = "dev-service-token"
SERVICE_TOKEN = os.getenv("SERVICE_TOKEN") or DEFAULT_SERVICE_TOKEN

# 允许登记的写工具白名单（防止任意 tool_name 被登记）
WRITE_TOOL_NAMES = {
    "order_create", "order_update", "order_update_status",
    "alt_save", "inventory_inbound", "inventory_outbound",
    "supplier_create", "supplier_update_status", "part_create",
}

APPROVAL_TTL_MINUTES = int(os.getenv("APPROVAL_TTL_MINUTES", "10"))


def verify_service_token(token: str | None) -> bool:
    return bool(token) and secrets.compare_digest(token, SERVICE_TOKEN)


def using_default_service_token() -> bool:
    """是否仍在使用源码中公开的默认服务令牌（仅允许本机开发）。"""
    return SERVICE_TOKEN == DEFAULT_SERVICE_TOKEN


def require_approval(conn: sqlite3.Connection, approval_id: str | None,
                     tool_name: str, approver_hint: str = "") -> dict | None:
    """校验并消费一个审批。成功返回审批记录，失败返回错误响应 dict。"""
    if not approval_id:
        return err(
            f"写操作 {tool_name} 需要人工审批：缺少 approval_id。"
            f"请通过 Agent 的 HITL 审批流程发起，不能直接调用写接口。",
            code=403,
        )

    row = conn.execute(
        "SELECT * FROM approvals WHERE approval_id=?", (approval_id,)
    ).fetchone()
    if row is None:
        return err(f"审批记录不存在: {approval_id}", code=403)

    rec = dict(row)
    if rec["tool_name"] != tool_name:
        return err(
            f"审批与操作不匹配：审批用于 {rec['tool_name']}，当前是 {tool_name}",
            code=403,
        )
    if rec["decision"] != "approved":
        return err(f"审批未通过（decision={rec['decision']}）", code=403)
    if rec["used"]:
        return err("该审批已被使用（一次性令牌）", code=403)
    if rec["expires_at"] < datetime.now().strftime("%Y-%m-%d %H:%M:%S"):
        return err("审批已过期", code=403)

    # 一次性消费：立即提交，并且带 used=0 条件，防止并发/校验失败回滚后
    # 同一个审批令牌被再次使用（例如第一次因订单号重复被拒，改个参数重放）。
    cur = conn.execute(
        "UPDATE approvals SET used=1, used_at=? "
        "WHERE approval_id=? AND used=0",
        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), approval_id),
    )
    conn.commit()
    if cur.rowcount != 1:
        return err("该审批已被使用（一次性令牌）", code=403)
    return rec


def create_approval(conn: sqlite3.Connection, tool_name: str, approver: str,
                    decision: str, thread_id: str = "",
                    args_digest: str = "") -> dict:
    """登记一次审批（由 agent 后端在用户批准后调用）。"""
    approval_id = "apr_" + secrets.token_urlsafe(18)
    now = datetime.now()
    conn.execute(
        """INSERT INTO approvals
           (approval_id,tool_name,approver,decision,thread_id,args_digest,
            used,created_at,expires_at)
           VALUES (?,?,?,?,?,?,0,?,?)""",
        (
            approval_id, tool_name, approver, decision, thread_id,
            args_digest,
            now.strftime("%Y-%m-%d %H:%M:%S"),
            (now + timedelta(minutes=APPROVAL_TTL_MINUTES)).strftime(
                "%Y-%m-%d %H:%M:%S"),
        ),
    )
    conn.commit()
    return {
        "approval_id": approval_id,
        "tool_name": tool_name,
        "approver": approver,
        "decision": decision,
        "expires_at": (now + timedelta(minutes=APPROVAL_TTL_MINUTES)).strftime(
            "%Y-%m-%d %H:%M:%S"),
    }

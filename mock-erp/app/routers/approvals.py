"""审批管理接口（服务间调用）

由 agent 后端在用户完成 HITL 审批后调用，登记一次审批令牌。
需要 SERVICE_TOKEN 认证 —— 外部直接调用会被拒绝。
"""
from __future__ import annotations

from fastapi import APIRouter, Header, Request

from ..approvals import (
    WRITE_TOOL_NAMES,
    create_approval,
    using_default_service_token,
    verify_service_token,
)
from ..db import get_conn
from ..resp import err, ok

router = APIRouter(prefix="/api/approvals", tags=["approvals"])


def _is_loopback(host: str | None) -> bool:
    return (host or "") in {"127.0.0.1", "::1", "localhost", "testclient"}


def _require_service(request: Request,
                     x_service_token: str | None) -> dict | None:
    if not verify_service_token(x_service_token):
        return err("服务间认证失败", code=401)
    # 默认令牌写在源码里，只能用于本机回环开发；一旦通过公网/容器网络
    # 调用，必须显式配置随机 SERVICE_TOKEN，否则任何人都能伪造审批。
    client_host = request.client.host if request.client else None
    if using_default_service_token() and not _is_loopback(client_host):
        return err(
            "默认 SERVICE_TOKEN 仅允许本机回环访问；请配置随机 SERVICE_TOKEN",
            code=401,
        )
    return None


@router.post("/issue")
def issue(request: Request, payload: dict,
          x_service_token: str | None = Header(default=None,
                                                alias="X-Service-Token")):
    """登记一次审批，返回一次性 approval_id。"""
    bad = _require_service(request, x_service_token)
    if bad:
        return bad

    tool_name = (payload.get("tool_name") or "").strip()
    approver = (payload.get("approver") or "").strip()
    decision = (payload.get("decision") or "").strip().lower()
    if not tool_name or not approver:
        return err("tool_name 与 approver 为必填", code=400)
    if tool_name not in WRITE_TOOL_NAMES:
        return err(f"不支持登记的写工具: {tool_name}", code=400)
    if decision not in ("approved", "rejected"):
        return err("decision 只能是 approved 或 rejected", code=400)

    conn = get_conn()
    try:
        rec = create_approval(
            conn, tool_name, approver, decision,
            thread_id=payload.get("thread_id", ""),
            args_digest=payload.get("args_digest", ""),
        )
        return ok(rec, "审批已登记")
    finally:
        conn.close()


@router.get("/list")
def list_approvals(request: Request,
                   x_service_token: str | None = Header(default=None,
                                                        alias="X-Service-Token")):
    bad = _require_service(request, x_service_token)
    if bad:
        return bad
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM approvals ORDER BY created_at DESC LIMIT 100"
        ).fetchall()
        return ok([dict(r) for r in rows])
    finally:
        conn.close()

"""供应商域 —— 对齐 supplier_query / supplier_page / supplier_get /
supplier_create / supplier_update_status 五个 MCP 工具。
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Header, Query

from ..approvals import require_approval
from ..db import get_conn, paginate, row_to_dict
from ..resp import err, not_found, ok

router = APIRouter(prefix="/api/suppliers", tags=["suppliers"])

_JSON_FIELDS = ("authorizedBrands",)


@router.get("/search")
def search(name: str = Query("", description="供应商名称关键字")):
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM suppliers WHERE deleted=0 AND name LIKE ? ORDER BY id",
            (f"%{name}%",),
        ).fetchall()
        return ok([row_to_dict(r, _JSON_FIELDS) for r in rows])
    finally:
        conn.close()


@router.get("/page")
def page(
    current: int = 1,
    size: int = 10,
    name: str | None = None,
    status: int | None = None,
    creditRating: str | None = None,
):
    sql = "SELECT * FROM suppliers WHERE deleted=0"
    args: list = []
    if name:
        sql += " AND name LIKE ?"
        args.append(f"%{name}%")
    if status is not None:
        sql += " AND status = ?"
        args.append(status)
    if creditRating:
        sql += " AND creditRating = ?"
        args.append(creditRating)
    sql += " ORDER BY id"

    conn = get_conn()
    try:
        rows = [row_to_dict(r, _JSON_FIELDS) for r in conn.execute(sql, args).fetchall()]
        return ok(paginate(rows, current, size))
    finally:
        conn.close()


@router.get("/get/{supplier_id}")
def get_one(supplier_id: int):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM suppliers WHERE id=? AND deleted=0", (supplier_id,)
        ).fetchone()
        if row is None:
            return not_found("供应商", supplier_id)
        return ok(row_to_dict(row, _JSON_FIELDS))
    finally:
        conn.close()


@router.post("/create")
def create(payload: dict,
           x_approval_id: str | None = Header(default=None, alias="X-Approval-Id")):
    code = payload.get("supplierCode")
    name = payload.get("name")
    if not code or not name:
        return err("supplierCode 与 name 为必填", code=400)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        approval = require_approval(conn, x_approval_id, "supplier_create")
        if "code" in approval:
            return approval

        exists = conn.execute(
            "SELECT id FROM suppliers WHERE supplierCode=?", (code,)
        ).fetchone()
        if exists:
            return err(f"供应商编码已存在: {code}", code=400)

        cur = conn.execute(
            """INSERT INTO suppliers
               (supplierCode,name,tier,authorizedBrands,authCertExpiry,contactPerson,
                phone,email,address,creditRating,paymentTerms,leadTimeDays,
                minOrderAmount,status,deleted,createTime,updateTime)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?)""",
            (
                code, name,
                payload.get("tier"),
                payload.get("authorizedBrands"),
                payload.get("authCertExpiry"),
                payload.get("contactPerson"),
                payload.get("phone"),
                payload.get("email"),
                payload.get("address"),
                payload.get("creditRating"),
                payload.get("paymentTerms"),
                payload.get("leadTimeDays"),
                payload.get("minOrderAmount"),
                payload.get("status", 1),
                now, now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM suppliers WHERE id=?", (cur.lastrowid,)).fetchone()
        return ok(row_to_dict(row, _JSON_FIELDS), "创建成功")
    finally:
        conn.close()


@router.patch("/update-status/{supplier_id}")
def update_status(supplier_id: int, status: int,
                  x_approval_id: str | None = Header(default=None, alias="X-Approval-Id")):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        approval = require_approval(conn, x_approval_id, "supplier_update_status")
        if "code" in approval:
            return approval

        cur = conn.execute(
            "UPDATE suppliers SET status=?, updateTime=? WHERE id=? AND deleted=0",
            (status, now, supplier_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            return not_found("供应商", supplier_id)
        return ok({"id": supplier_id, "status": status}, "状态更新成功")
    finally:
        conn.close()

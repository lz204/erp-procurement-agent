"""物料域 —— 对齐 part_query / part_search / part_by_supplier /
part_page / part_create 五个 MCP 工具。
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Header

from ..approvals import require_approval
from ..db import get_conn, paginate, row_to_dict
from ..resp import err, not_found, ok

router = APIRouter(prefix="/api/parts", tags=["parts"])

_JSON_FIELDS = ("spec",)


@router.get("/search")
def search(name: str = ""):
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM parts WHERE deleted=0 AND name LIKE ? ORDER BY id",
            (f"%{name}%",),
        ).fetchall()
        return ok([row_to_dict(r, _JSON_FIELDS) for r in rows])
    finally:
        conn.close()


@router.get("/supplier/{supplier_id}")
def by_supplier(supplier_id: int):
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM parts WHERE deleted=0 AND supplierId=? ORDER BY id",
            (supplier_id,),
        ).fetchall()
        return ok([row_to_dict(r, _JSON_FIELDS) for r in rows])
    finally:
        conn.close()


@router.get("/page")
def page(
    current: int = 1,
    size: int = 10,
    name: str | None = None,
    category: str | None = None,
    supplierId: int | None = None,
    subCategory: str | None = None,
    lifecycle: str | None = None,
    package: str | None = None,
):
    sql = "SELECT * FROM parts WHERE deleted=0"
    args: list = []
    if name:
        sql += " AND name LIKE ?"
        args.append(f"%{name}%")
    if category:
        sql += " AND category = ?"
        args.append(category)
    if subCategory:
        sql += " AND subCategory = ?"
        args.append(subCategory)
    if supplierId is not None:
        sql += " AND supplierId = ?"
        args.append(supplierId)
    if lifecycle:
        sql += " AND lifecycle = ?"
        args.append(lifecycle)
    if package:
        sql += " AND package = ?"
        args.append(package)
    sql += " ORDER BY id"

    conn = get_conn()
    try:
        rows = [row_to_dict(r, _JSON_FIELDS) for r in conn.execute(sql, args).fetchall()]
        return ok(paginate(rows, current, size))
    finally:
        conn.close()


@router.get("/get/{part_id}")
def get_one(part_id: int):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM parts WHERE id=? AND deleted=0", (part_id,)
        ).fetchone()
        if row is None:
            return not_found("零部件", part_id)
        return ok(row_to_dict(row, _JSON_FIELDS))
    finally:
        conn.close()


@router.post("/create")
def create(payload: dict,
           x_approval_id: str | None = Header(default=None, alias="X-Approval-Id")):
    code = payload.get("partCode")
    name = payload.get("name")
    price = payload.get("purchasePrice")
    if not code or not name or price is None:
        return err("partCode / name / purchasePrice 为必填", code=400)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        approval = require_approval(conn, x_approval_id, "part_create")
        if "code" in approval:
            return approval

        if conn.execute("SELECT id FROM parts WHERE partCode=?", (code,)).fetchone():
            return err(f"物料编码已存在: {code}", code=400)

        import json
        cur = conn.execute(
            """INSERT INTO parts
               (partCode,name,category,subCategory,manufacturer,model,specification,
                package,spec,unit,purchasePrice,suggestedRetailPrice,stockWarningValue,
                supplierId,lifecycle,leadTimeDays,moq,rohs,description,
                deleted,createTime,updateTime)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?)""",
            (
                code, name,
                payload.get("category"),
                payload.get("subCategory"),
                payload.get("manufacturer"),
                payload.get("model"),
                payload.get("specification"),
                payload.get("package"),
                json.dumps(payload.get("spec"), ensure_ascii=False)
                if payload.get("spec") else None,
                payload.get("unit"),
                price,
                payload.get("suggestedRetailPrice"),
                payload.get("stockWarningValue"),
                payload.get("supplierId"),
                payload.get("lifecycle", "量产"),
                payload.get("leadTimeDays"),
                payload.get("moq"),
                1 if payload.get("rohs", True) else 0,
                payload.get("description"),
                now, now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM parts WHERE id=?", (cur.lastrowid,)).fetchone()
        return ok(row_to_dict(row, _JSON_FIELDS), "创建成功")
    finally:
        conn.close()

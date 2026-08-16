"""库存域 —— 对齐 inventory_warning / inventory_page / inventory_check /
inventory_inbound / inventory_outbound / inventory_get 六个 MCP 工具。
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Header

from ..approvals import require_approval
from ..db import get_conn, paginate, row_to_dict
from ..resp import err, not_found, ok

router = APIRouter(prefix="/api/inventory", tags=["inventory"])

_PART_JSON = ("spec",)


def _with_part(conn, inv_row) -> dict:
    """库存记录 + 内嵌 partDetail（MCP 工具文档承诺返回这个字段）。"""
    d = dict(inv_row)
    p = conn.execute(
        """SELECT p.*, s.name AS supplierName
           FROM parts p LEFT JOIN suppliers s ON s.id = p.supplierId
           WHERE p.id = ?""",
        (d["partId"],),
    ).fetchone()
    d["partDetail"] = row_to_dict(p, _PART_JSON) if p else None
    return d


@router.get("/warning")
def warning():
    """库存低于安全库存的物料列表 —— 替代料链路的主要触发源。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM inventory WHERE currentQuantity < safetyStock ORDER BY partId"
        ).fetchall()
        return ok([_with_part(conn, r) for r in rows])
    finally:
        conn.close()


@router.get("/page")
def page(
    current: int = 1,
    size: int = 10,
    partName: str | None = None,
    warehouseLocation: str | None = None,
):
    sql = """SELECT i.* FROM inventory i
             LEFT JOIN parts p ON p.id = i.partId
             WHERE 1=1"""
    args: list = []
    if partName:
        sql += " AND p.name LIKE ?"
        args.append(f"%{partName}%")
    if warehouseLocation:
        sql += " AND i.warehouseLocation = ?"
        args.append(warehouseLocation)
    sql += " ORDER BY i.partId"

    conn = get_conn()
    try:
        rows = [_with_part(conn, r) for r in conn.execute(sql, args).fetchall()]
        return ok(paginate(rows, current, size))
    finally:
        conn.close()


@router.get("/check")
def check():
    """库存盘点总览。"""
    conn = get_conn()
    try:
        total = conn.execute("SELECT COUNT(*) c FROM inventory").fetchone()["c"]
        warn = conn.execute(
            "SELECT COUNT(*) c FROM inventory WHERE currentQuantity < safetyStock"
        ).fetchone()["c"]
        value = conn.execute(
            """SELECT COALESCE(SUM(i.currentQuantity * p.purchasePrice), 0) v
               FROM inventory i JOIN parts p ON p.id = i.partId"""
        ).fetchone()["v"]
        return ok({
            "totalSku": total,
            "warningCount": warn,
            "totalStockValue": round(value, 2),
        })
    finally:
        conn.close()


@router.post("/inbound")
def inbound(partId: int, quantity: int, warehouseLocation: str | None = None,
            x_approval_id: str | None = Header(default=None, alias="X-Approval-Id")):
    if quantity <= 0:
        return err("入库数量必须 > 0", code=400)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        # P0：库存写操作必须经审批
        approval = require_approval(conn, x_approval_id, "inventory_inbound")
        if "code" in approval:
            return approval

        row = conn.execute(
            "SELECT * FROM inventory WHERE partId=?", (partId,)
        ).fetchone()
        if row is None:
            if not conn.execute("SELECT id FROM parts WHERE id=?", (partId,)).fetchone():
                return not_found("零部件", partId)
            conn.execute(
                """INSERT INTO inventory
                   (partId,currentQuantity,reservedQty,inTransitQty,safetyStock,
                    warehouseLocation,updateTime)
                   VALUES (?,?,0,0,0,?,?)""",
                (partId, quantity, warehouseLocation, now),
            )
        else:
            conn.execute(
                """UPDATE inventory SET currentQuantity = currentQuantity + ?,
                   warehouseLocation = COALESCE(?, warehouseLocation),
                   updateTime = ? WHERE partId = ?""",
                (quantity, warehouseLocation, now, partId),
            )
        conn.commit()
        row = conn.execute("SELECT * FROM inventory WHERE partId=?", (partId,)).fetchone()
        return ok(_with_part(conn, row), f"入库 {quantity} 成功")
    finally:
        conn.close()


@router.post("/outbound")
def outbound(partId: int, quantity: int,
             x_approval_id: str | None = Header(default=None, alias="X-Approval-Id")):
    if quantity <= 0:
        return err("出库数量必须 > 0", code=400)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        # P0：库存写操作必须经审批
        approval = require_approval(conn, x_approval_id, "inventory_outbound")
        if "code" in approval:
            return approval

        row = conn.execute(
            "SELECT * FROM inventory WHERE partId=?", (partId,)
        ).fetchone()
        if row is None:
            return not_found("库存记录", partId)
        if row["currentQuantity"] < quantity:
            return err(
                f"库存不足：当前 {row['currentQuantity']}，申请出库 {quantity}",
                code=400,
            )
        conn.execute(
            """UPDATE inventory SET currentQuantity = currentQuantity - ?,
               updateTime = ? WHERE partId = ?""",
            (quantity, now, partId),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM inventory WHERE partId=?", (partId,)).fetchone()
        return ok(_with_part(conn, row), f"出库 {quantity} 成功")
    finally:
        conn.close()


@router.get("/get/{inv_id}")
def get_one(inv_id: int):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM inventory WHERE id=?", (inv_id,)).fetchone()
        if row is None:
            return not_found("库存记录", inv_id)
        return ok(_with_part(conn, row))
    finally:
        conn.close()

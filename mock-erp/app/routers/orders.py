"""订单域 —— 对齐 order_create / order_update / order_page / order_get /
order_search_details / order_statistics / order_update_status 七个 MCP 工具。
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Header

from ..approvals import require_approval
from ..db import get_conn, paginate, row_to_dict
from ..resp import err, not_found, ok

router = APIRouter(prefix="/api/orders", tags=["orders"])

_STATUS_TEXT = {0: "待审核", 1: "已审核", 2: "已发货", 3: "已收货", 4: "已完成"}


def _to_int(value) -> int | None:
    """严格整数转换：拒绝 bool、NaN、Infinity 和非整数。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() else None
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _to_price(value) -> Decimal | None:
    """有限、正数价格，使用 Decimal 避免浮点误差。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        price = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not price.is_finite() or price <= 0:
        return None
    if not math.isfinite(float(price)):
        return None
    return price


def _validate_order_details(conn, details: list) -> dict:
    """服务端订单明细校验（P0）。

    返回错误响应 dict，或 None 表示通过。
    校验项：
      - partId 必须存在
      - EOL 物料禁止下单
      - NRND 物料给出提示（不阻断，但返回 warning）
      - quantity >= 1, unitPrice > 0
      - 总金额由服务端重算，不信任客户端
    """
    if not isinstance(details, list) or not details:
        return err("orderDetail 不能为空", code=400)

    warnings: list[str] = []
    normalized: list[dict] = []
    for i, d in enumerate(details):
        if not isinstance(d, dict):
            return err(f"orderDetail[{i}] 格式错误", code=400)
        pid = _to_int(d.get("partId"))
        if pid is None or pid <= 0:
            return err(f"orderDetail[{i}].partId 为必填", code=400)
        quantity = _to_int(d.get("quantity"))
        if quantity is None or quantity < 1:
            return err(f"orderDetail[{i}].quantity 必须 >= 1", code=400)
        unit_price = _to_price(d.get("unitPrice"))
        if unit_price is None:
            return err(f"orderDetail[{i}].unitPrice 必须 > 0", code=400)

        part = conn.execute(
            "SELECT id, partCode, name, lifecycle FROM parts "
            "WHERE id=? AND deleted=0", (pid,),
        ).fetchone()
        if part is None:
            return err(f"orderDetail[{i}].partId={pid} 物料不存在", code=400)

        lifecycle = (part["lifecycle"] or "").strip().upper()
        if lifecycle == "EOL":
            return err(
                f"物料 {part['partCode']} 已停产（EOL），禁止下单。"
                f"请先走替代料流程（alt_search → alt_verify → 审批）。",
                code=400,
            )
        if lifecycle == "NRND":
            warnings.append(
                f"物料 {part['partCode']} 状态为 NRND（不推荐用于新设计），"
                f"请确认长期供应风险"
            )
        normalized.append({
            "partId": pid,
            "quantity": quantity,
            "unitPrice": float(unit_price),
            "isAlternative": bool(d.get("isAlternative")),
            "remark": d.get("remark"),
        })
    total = _recompute_total(normalized)
    if not math.isfinite(total):
        return err("订单金额溢出", code=400)
    return {"warnings": warnings, "details": normalized, "total": total}


def _recompute_total(details: list) -> float:
    """服务端重算总金额，忽略客户端传入的 totalAmount。"""
    total = Decimal("0")
    for d in details:
        quantity = _to_int(d.get("quantity")) or 0
        price = _to_price(d.get("unitPrice")) or Decimal("0")
        total += Decimal(quantity) * price
    return float(round(total, 2))


def _order_with_details(conn, order_row) -> dict:
    o = dict(order_row)
    details = conn.execute(
        """SELECT od.*, p.partCode, p.name AS partName, p.category, p.subCategory,
                  p.manufacturer, p.package, p.supplierId,
                  s.name AS supplierName
           FROM order_details od
           LEFT JOIN parts p ON p.id = od.partId
           LEFT JOIN suppliers s ON s.id = p.supplierId
           WHERE od.orderId = ?""",
        (o["id"],),
    ).fetchall()
    o["orderDetail"] = [dict(d) for d in details]
    return o


@router.post("/create")
def create(payload: dict, x_approval_id: str | None = Header(default=None, alias="X-Approval-Id")):
    number = payload.get("orderNumber")
    details = payload.get("orderDetail") or []
    if not number:
        return err("orderNumber 为必填", code=400)
    if not details:
        return err("orderDetail 不能为空", code=400)

    conn = get_conn()
    try:
        # P0：写操作必须经过 HITL 审批，否则直接调 REST/MCP 就能绕过审批
        approval = require_approval(conn, x_approval_id, "order_create")
        if "code" in approval:          # 失败时返回错误响应 dict
            return approval

        # P0：服务端校验物料存在性 / EOL 拦截 / NRND 提示
        v = _validate_order_details(conn, details)
        if "code" in v:                 # 失败时返回错误响应 dict
            return v
        details = v["details"]

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if conn.execute(
            "SELECT id FROM orders WHERE orderNumber=?", (number,)
        ).fetchone():
            return err(f"订单编号已存在: {number}", code=400)

        # P0：金额由服务端重算，不信任客户端传入的 totalAmount
        total = v["total"]
        # P0：审批人来自服务端审批记录，不信任请求体里的 approvedBy/status
        approver = approval["approver"]

        cur = conn.execute(
            """INSERT INTO orders (orderNumber,totalAmount,status,remark,orderTime,
                                   deleted,createTime,updateTime)
               VALUES (?,?,?,?,?,0,?,?)""",
            (
                number, total,
                0,   # 新建订单一律"待审核"，不信任客户端传入的 status
                payload.get("remark"),
                payload.get("orderTime") or now,
                now, now,
            ),
        )
        oid = cur.lastrowid
        for d in details:
            conn.execute(
                """INSERT INTO order_details
                   (orderId,partId,quantity,unitPrice,isAlternative,remark)
                   VALUES (?,?,?,?,?,?)""",
                (
                    oid, d["partId"], d["quantity"], d["unitPrice"],
                    1 if d.get("isAlternative") else 0,
                    d.get("remark"),
                ),
            )
        conn.commit()
        row = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        result = _order_with_details(conn, row)
        if v.get("warnings"):
            result["warnings"] = v["warnings"]
        result["approvedBy"] = approver
        return ok(result, "创建成功")
    finally:
        conn.close()


@router.put("/update/{order_id}")
def update(order_id: int, payload: dict,
           x_approval_id: str | None = Header(default=None, alias="X-Approval-Id")):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        approval = require_approval(conn, x_approval_id, "order_update")
        if "code" in approval:
            return approval

        row = conn.execute(
            "SELECT * FROM orders WHERE id=? AND deleted=0", (order_id,)
        ).fetchone()
        if row is None:
            return not_found("订单", order_id)

        # P0：明细变更也要做物料/EOL 校验，金额服务端重算；
        # 即使不传 orderDetail，客户端自填的 totalAmount 也一律忽略。
        safe_payload = {}
        new_details = None
        warnings: list[str] = []
        if payload.get("orderDetail") is not None:
            v = _validate_order_details(conn, payload["orderDetail"])
            if "code" in v:
                return v
            new_details = v["details"]
            warnings = v["warnings"]
            safe_payload["totalAmount"] = v["total"]
        if "remark" in payload:
            safe_payload["remark"] = payload["remark"]

        fields, args = [], []
        for col in ("totalAmount", "remark"):
            if col in safe_payload:
                fields.append(f"{col}=?")
                args.append(safe_payload[col])
        # 状态变更走单独的审批工具，不允许通过 update 偷偷改状态
        if fields:
            fields.append("updateTime=?")
            args.append(now)
            args.append(order_id)
            conn.execute(f"UPDATE orders SET {', '.join(fields)} WHERE id=?", args)

        if new_details is not None:
            # 明细整体替换（原语义保留）
            conn.execute("DELETE FROM order_details WHERE orderId=?", (order_id,))
            for d in new_details:
                conn.execute(
                    """INSERT INTO order_details
                       (orderId,partId,quantity,unitPrice,isAlternative,remark)
                       VALUES (?,?,?,?,?,?)""",
                    (
                        order_id, d["partId"], d["quantity"], d["unitPrice"],
                        1 if d.get("isAlternative") else 0, d.get("remark"),
                    ),
                )
        conn.commit()
        row = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        result = _order_with_details(conn, row)
        result["approvedBy"] = approval["approver"]
        if warnings:
            result["warnings"] = warnings
        return ok(result, "更新成功")
    finally:
        conn.close()


@router.get("/page")
def page(
    current: int = 1,
    size: int = 10,
    orderNumber: str | None = None,
    status: int | None = None,
    startDate: str | None = None,
    endDate: str | None = None,
):
    sql = "SELECT * FROM orders WHERE deleted=0"
    args: list = []
    if orderNumber:
        sql += " AND orderNumber LIKE ?"
        args.append(f"%{orderNumber}%")
    if status is not None:
        sql += " AND status = ?"
        args.append(status)
    if startDate:
        sql += " AND date(orderTime) >= date(?)"
        args.append(startDate)
    if endDate:
        sql += " AND date(orderTime) <= date(?)"
        args.append(endDate)
    sql += " ORDER BY id DESC"

    conn = get_conn()
    try:
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        return ok(paginate(rows, current, size))
    finally:
        conn.close()


@router.get("/get/{order_id}")
def get_one(order_id: int):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM orders WHERE id=? AND deleted=0", (order_id,)
        ).fetchone()
        if row is None:
            return not_found("订单", order_id)
        return ok(_order_with_details(conn, row))
    finally:
        conn.close()


@router.get("/search-details")
def search_details(
    partName: str | None = None,
    startDate: str | None = None,
    endDate: str | None = None,
):
    """按物料名 + 时间范围检索订单明细。

    这是采购分析的核心数据源：返回每条明细都带 partDetail 内嵌对象，
    Agent 常用它做比价、供应商份额、成本趋势分析。
    """
    sql = """SELECT od.id, od.orderId, od.partId, od.quantity, od.unitPrice,
                    od.isAlternative, od.remark,
                    o.orderNumber, o.status AS orderStatus, o.orderTime,
                    p.partCode, p.name AS partName, p.category, p.subCategory,
                    p.manufacturer, p.model, p.package, p.lifecycle,
                    p.purchasePrice, p.supplierId,
                    s.name AS supplierName, s.tier AS supplierTier
             FROM order_details od
             JOIN orders o ON o.id = od.orderId
             LEFT JOIN parts p ON p.id = od.partId
             LEFT JOIN suppliers s ON s.id = p.supplierId
             WHERE o.deleted = 0"""
    args: list = []
    if partName:
        sql += " AND p.name LIKE ?"
        args.append(f"%{partName}%")
    if startDate:
        sql += " AND datetime(o.orderTime) >= datetime(?)"
        args.append(startDate)
    if endDate:
        sql += " AND datetime(o.orderTime) <= datetime(?)"
        args.append(endDate)
    sql += " ORDER BY o.orderTime DESC, od.id"

    conn = get_conn()
    try:
        rows = conn.execute(sql, args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["partDetail"] = {
                "id": d.pop("partId", None),
                "partCode": d.pop("partCode", None),
                "name": d.pop("partName", None),
                "category": d.pop("category", None),
                "subCategory": d.pop("subCategory", None),
                "manufacturer": d.pop("manufacturer", None),
                "model": d.pop("model", None),
                "package": d.pop("package", None),
                "lifecycle": d.pop("lifecycle", None),
                "purchasePrice": d.pop("purchasePrice", None),
                "supplierId": d.pop("supplierId", None),
                "supplierName": d.pop("supplierName", None),
                "supplierTier": d.pop("supplierTier", None),
            }
            out.append(d)
        return ok(out)
    finally:
        conn.close()


@router.get("/statistics")
def statistics(startDate: str | None = None, endDate: str | None = None):
    sql = "SELECT * FROM orders WHERE deleted=0"
    args: list = []
    if startDate:
        sql += " AND date(orderTime) >= date(?)"
        args.append(startDate)
    if endDate:
        sql += " AND date(orderTime) <= date(?)"
        args.append(endDate)

    conn = get_conn()
    try:
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        by_status: dict[str, int] = {}
        for r in rows:
            k = _STATUS_TEXT.get(r["status"], str(r["status"]))
            by_status[k] = by_status.get(k, 0) + 1
        return ok({
            "orderCount": len(rows),
            "totalAmount": round(sum(r["totalAmount"] or 0 for r in rows), 2),
            "byStatus": by_status,
        })
    finally:
        conn.close()


@router.patch("/update-status/{order_id}")
def update_status(order_id: int, status: int,
                  x_approval_id: str | None = Header(default=None, alias="X-Approval-Id")):
    if status not in _STATUS_TEXT:
        return err(f"非法状态值: {status}", code=400)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        # P0：状态变更也是写操作，必须经审批
        approval = require_approval(conn, x_approval_id, "order_update_status")
        if "code" in approval:
            return approval

        row = conn.execute(
            "SELECT * FROM orders WHERE id=? AND deleted=0", (order_id,)
        ).fetchone()
        if row is None:
            return not_found("订单", order_id)

        # P0：状态流转合法性（只能向前推进，不能倒退/跳级）
        current = row["status"]
        if status == current:
            return ok({"id": order_id, "status": status,
                       "statusText": _STATUS_TEXT[status]}, "状态未变化")
        if status < current:
            return err(
                f"非法状态流转：{_STATUS_TEXT.get(current, current)} → "
                f"{_STATUS_TEXT[status]}（不允许回退）", code=400)
        if status != current + 1:
            return err(
                f"非法状态流转：{_STATUS_TEXT.get(current, current)} → "
                f"{_STATUS_TEXT[status]}（只能逐级推进）", code=400)

        conn.execute(
            "UPDATE orders SET status=?, updateTime=? WHERE id=? AND deleted=0",
            (status, now, order_id),
        )
        conn.commit()
        return ok({"id": order_id, "status": status,
                   "statusText": _STATUS_TEXT[status],
                   "approvedBy": approval["approver"]}, "状态更新成功")
    finally:
        conn.close()

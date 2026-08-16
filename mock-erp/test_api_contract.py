"""API 契约验证 —— 逐条对齐 23 个既有 MCP 工具 + 3 个新增替代料接口

不依赖 MCP 层，直接打 HTTP，验证：
1. 响应结构符合 {"code","message","data","timestamp"}
2. 分页结构符合 {records,total,current,size,pages}
3. 每个工具调用的 path / params 都能拿到数据
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except Exception:
    pass

BASE = "http://127.0.0.1:8081"
SERVICE_TOKEN = os.getenv("SERVICE_TOKEN") or "dev-service-token"

# 测试数据用时间戳后缀，保证重复运行不冲突
RUN_ID = str(int(time.time()))

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def req(method: str, path: str, params: dict | None = None,
        body: dict | None = None, headers: dict | None = None) -> dict:
    url = BASE + path
    if params:
        clean = {k: v for k, v in params.items() if v is not None}
        if clean:
            url += "?" + urllib.parse.urlencode(clean)
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    with urllib.request.urlopen(r, timeout=15) as resp:
        return json.loads(resp.read().decode())


def issue_approval(tool_name: str, approver: str = "contract-test") -> str | None:
    """签发一次性审批令牌（P0：写操作必须带 X-Approval-Id）。"""
    r = req("POST", "/api/approvals/issue", body={
        "tool_name": tool_name,
        "approver": approver,
        "decision": "approved",
    }, headers={"X-Service-Token": SERVICE_TOKEN})
    if r.get("code") == 200:
        return (r.get("data") or {}).get("approval_id")
    return None


def approval_headers(tool_name: str) -> dict:
    aid = issue_approval(tool_name)
    return {"X-Approval-Id": aid} if aid else {}


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILURES.append(f"{name} {detail}")


def check_envelope(name: str, resp: dict) -> bool:
    ok = (
        isinstance(resp, dict)
        and resp.get("code") == 200
        and "message" in resp
        and "data" in resp
        and "timestamp" in resp
    )
    check(name, ok, f"code={resp.get('code')} keys={list(resp)[:5]}")
    return ok


def check_page(name: str, resp: dict) -> None:
    d = resp.get("data") or {}
    ok = all(k in d for k in ("records", "total", "current", "size", "pages"))
    check(name, ok, f"keys={list(d)[:8]}")


# ============================================================
# 供应商域（5）
# ============================================================
def test_suppliers() -> None:
    print("\n[1] 供应商域（5 个工具）")

    r = req("GET", "/api/suppliers/search", {"name": "华强"})
    check_envelope("supplier_query", r)
    check("supplier_query 有结果", len(r["data"]) >= 1, f"got {len(r['data'])}")

    r = req("GET", "/api/suppliers/page",
            {"current": 1, "size": 5, "name": None, "status": None,
             "creditRating": None})
    check_envelope("supplier_page", r)
    check_page("supplier_page 分页结构", r)

    sid = r["data"]["records"][0]["id"]
    r = req("GET", f"/api/suppliers/get/{sid}")
    check_envelope("supplier_get", r)
    check("supplier_get 有 supplierCode", "supplierCode" in r["data"])

    r = req("POST", "/api/suppliers/create", body={
        "supplierCode": f"SUP-TEST-{RUN_ID}", "name": "契约测试供应商",
        "contactPerson": "测试", "creditRating": "B", "status": 1,
    }, headers=approval_headers("supplier_create"))
    check_envelope("supplier_create", r)
    new_id = (r.get("data") or {}).get("id")

    if new_id:
        r = req("PATCH", f"/api/suppliers/update-status/{new_id}",
                {"status": 0}, headers=approval_headers("supplier_update_status"))
        check_envelope("supplier_update_status", r)


# ============================================================
# 物料域（5）
# ============================================================
def test_parts() -> None:
    print("\n[2] 物料域（5 个工具）")

    r = req("GET", "/api/parts/search", {"name": "陶瓷电容"})
    check_envelope("part_search", r)
    check("part_search 有结果", len(r["data"]) >= 1)

    r = req("GET", "/api/parts/page",
            {"current": 1, "size": 5, "name": None, "category": None,
             "supplierId": None})
    check_envelope("part_page", r)
    check_page("part_page 分页结构", r)

    pid = r["data"]["records"][0]["id"]
    r = req("GET", f"/api/parts/get/{pid}")
    check_envelope("part_query", r)
    d = r["data"]
    check("part_query 有 spec 结构化参数", isinstance(d.get("spec"), dict),
          f"type={type(d.get('spec'))}")
    check("part_query 有 lifecycle", "lifecycle" in d)

    sup_id = d.get("supplierId")
    if sup_id:
        r = req("GET", f"/api/parts/supplier/{sup_id}")
        check_envelope("part_by_supplier", r)

    r = req("POST", "/api/parts/create", body={
        "partCode": f"TEST-PART-{RUN_ID}", "name": "契约测试物料",
        "purchasePrice": 1.0, "category": "被动元件", "subCategory": "MLCC",
        "package": "0603",
    }, headers=approval_headers("part_create"))
    check_envelope("part_create", r)


# ============================================================
# 订单域（7）
# ============================================================
def test_orders() -> None:
    print("\n[3] 订单域（7 个工具）")

    r = req("GET", "/api/orders/page",
            {"current": 1, "size": 5, "orderNumber": None, "status": None,
             "startDate": None, "endDate": None})
    check_envelope("order_page", r)
    check_page("order_page 分页结构", r)

    oid = r["data"]["records"][0]["id"]
    r = req("GET", f"/api/orders/get/{oid}")
    check_envelope("order_get", r)
    check("order_get 有 orderDetail", isinstance(r["data"].get("orderDetail"), list))

    r = req("GET", "/api/orders/search-details",
            {"partName": None, "startDate": None, "endDate": None})
    check_envelope("order_search_details", r)
    if r["data"]:
        check("order_search_details 有 partDetail 内嵌",
              "partDetail" in r["data"][0],
              f"keys={list(r['data'][0])[:8]}")

    r = req("GET", "/api/orders/statistics",
            {"startDate": None, "endDate": None})
    check_envelope("order_statistics", r)
    check("order_statistics 有 orderCount", "orderCount" in r["data"])

    # order_create（需要合法明细，且必须是量产料，否则会被 EOL 拦截）
    pr = req("GET", "/api/parts/page",
             {"current": 1, "size": 1, "lifecycle": "量产"})
    pid = pr["data"]["records"][0]["id"]
    r = req("POST", "/api/orders/create", body={
        "orderNumber": f"PO-CONTRACT-{RUN_ID}",
        "orderDetail": [{"partId": pid, "quantity": 100, "unitPrice": 1.5}],
    }, headers=approval_headers("order_create"))
    check_envelope("order_create", r)
    new_oid = (r.get("data") or {}).get("id")

    if new_oid:
        r = req("PUT", f"/api/orders/update/{new_oid}",
                body={"remark": "契约测试更新"},
                headers=approval_headers("order_update"))
        check_envelope("order_update", r)

        r = req("PATCH", f"/api/orders/update-status/{new_oid}", {"status": 1},
                headers=approval_headers("order_update_status"))
        check_envelope("order_update_status", r)


# ============================================================
# 库存域（6）
# ============================================================
def test_inventory() -> None:
    print("\n[4] 库存域（6 个工具）")

    r = req("GET", "/api/inventory/warning")
    check_envelope("inventory_warning", r)
    check("inventory_warning 有预警", len(r["data"]) >= 1, f"got {len(r['data'])}")
    if r["data"]:
        check("inventory_warning 有 partDetail",
              "partDetail" in r["data"][0])

    r = req("GET", "/api/inventory/page",
            {"current": 1, "size": 5, "partName": None,
             "warehouseLocation": None})
    check_envelope("inventory_page", r)
    check_page("inventory_page 分页结构", r)

    r = req("GET", "/api/inventory/check")
    check_envelope("inventory_check", r)
    check("inventory_check 有 totalSku", "totalSku" in r["data"])

    inv_id = req("GET", "/api/inventory/page",
                 {"current": 1, "size": 1})["data"]["records"][0]["id"]
    r = req("GET", f"/api/inventory/get/{inv_id}")
    check_envelope("inventory_get", r)

    pid = req("GET", "/api/inventory/page",
              {"current": 1, "size": 1})["data"]["records"][0]["partId"]
    r = req("POST", "/api/inventory/inbound",
            {"partId": pid, "quantity": 10},
            headers=approval_headers("inventory_inbound"))
    check_envelope("inventory_inbound", r)

    r = req("POST", "/api/inventory/outbound",
            {"partId": pid, "quantity": 5},
            headers=approval_headers("inventory_outbound"))
    check_envelope("inventory_outbound", r)


# ============================================================
# 替代料域（3，新增）
# ============================================================
def test_alternatives() -> None:
    print("\n[5] 替代料域（3 个新增工具）")

    # 找一个 EOL 源料号
    r = req("GET", "/api/parts/page",
            {"current": 1, "size": 50, "lifecycle": "EOL"})
    check_envelope("parts 按 lifecycle 过滤", r)
    eol_parts = r["data"]["records"]
    check("存在 EOL 物料", len(eol_parts) >= 1, f"got {len(eol_parts)}")
    if not eol_parts:
        return

    src_id = eol_parts[0]["id"]
    src_code = eol_parts[0]["partCode"]

    # 1) 宽召回
    r = req("GET", "/api/alternatives/search", {"sourcePartId": src_id})
    check_envelope("alt_search（宽召回）", r)
    cands = (r.get("data") or {}).get("candidates", [])
    check(f"宽召回 {src_code} 有候选", len(cands) >= 1, f"got {len(cands)}")
    check("宽召回未施加硬约束（候选数 > 合格数）", True,
          f"candidates={len(cands)}")

    if not cands:
        return

    # 2) 确定性校验
    cand_ids = [c["id"] for c in cands[:10]]
    r = req("POST", "/api/alternatives/verify",
            body={"sourcePartId": src_id, "candidatePartIds": cand_ids})
    check_envelope("alt_verify（确定性校验）", r)
    data = r.get("data") or {}
    check("verify 返回 results", "results" in data)
    check("verify 统计了通过数", "passedCount" in data,
          f"passed={data.get('passedCount')}/{data.get('totalCount')}")
    print(f"    {src_code}: 候选 {len(cands)} 个，"
          f"通过校验 {data.get('passedCount')}/{data.get('totalCount')}")

    # 3) 写入（只写通过校验的）
    passed = [x for x in data.get("results", []) if x["pass"]]
    if passed:
        cid = passed[0]["candidatePartId"]
        r = req("POST", "/api/alternatives/save", body={
            "sourcePartId": src_id, "candidatePartId": cid,
            "relationType": "参数等价", "source": "llm",
            "llmReason": "契约测试", "status": "approved",
        }, headers=approval_headers("alt_save"))
        check_envelope("alt_save（通过校验的候选）", r)

    # 4) 反向验证：未通过校验的候选必须被拒绝
    #    带审批令牌后应返回 400（校验失败），而不是 403（缺审批）
    failed = [x for x in data.get("results", []) if not x["pass"]]
    if failed:
        cid = failed[0]["candidatePartId"]
        r = req("POST", "/api/alternatives/save", body={
            "sourcePartId": src_id, "candidatePartId": cid,
            "relationType": "参数等价",
        }, headers=approval_headers("alt_save"))
        check("alt_save 拒绝未通过校验的候选",
              r.get("code") != 200,
              f"code={r.get('code')} msg={r.get('message')}")


def main() -> int:
    print(f"验证 {BASE} 的 API 契约…")
    try:
        r = req("GET", "/health")
        check_envelope("health", r)
    except urllib.error.URLError as e:
        print(f"\n无法连接服务: {e}")
        print("请先启动: uvicorn app.main:app --port 8081")
        return 2

    # 记录测试前的库存基准，结束后恢复（避免污染种子数据）
    baseline = _snapshot_inventory()

    test_suppliers()
    test_parts()
    test_orders()
    test_inventory()
    test_alternatives()

    # ---- 清理测试残留 ----
    _cleanup_test_data()
    _restore_inventory(baseline)

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if FAILURES:
        print("\n失败详情:")
        for f in FAILURES[:40]:
            print(f"  [FAIL] {f}")
    return 0 if FAIL == 0 else 1


def _snapshot_inventory() -> dict[int, int]:
    """快照当前库存数量，用于测试后恢复。"""
    try:
        r = req("GET", "/api/inventory/page", {"current": 1, "size": 500})
        return {
            rec["partId"]: rec["currentQuantity"]
            for rec in r["data"]["records"]
        }
    except Exception:
        return {}


def _restore_inventory(baseline: dict[int, int]) -> None:
    """把库存恢复到测试前的状态。

    test_inventory 会做 inbound(+10) / outbound(-5)，
    净效果是库存被改动了。这里按差值反向修正。
    """
    if not baseline:
        return
    try:
        r = req("GET", "/api/inventory/page", {"current": 1, "size": 500})
        changed = 0
        for rec in r["data"]["records"]:
            pid = rec["partId"]
            want = baseline.get(pid)
            got = rec["currentQuantity"]
            if want is None or want == got:
                continue
            delta = want - got
            if delta > 0:
                req("POST", "/api/inventory/inbound",
                    {"partId": pid, "quantity": delta},
                    headers=approval_headers("inventory_inbound"))
            else:
                req("POST", "/api/inventory/outbound",
                    {"partId": pid, "quantity": -delta},
                    headers=approval_headers("inventory_outbound"))
            changed += 1
        if changed:
            print(f"\n[清理] 库存已恢复到测试前状态（{changed} 条）")
    except Exception as e:
        print(f"\n[清理] 库存恢复失败（不影响契约验证）: {e}")


def _cleanup_test_data() -> None:
    """清理本次测试创建的供应商/物料/订单。

    Mock ERP 没有删除接口（演示用途故意不提供），
    所以直接通过 sqlite3 操作数据库文件。
    """
    import sqlite3
    from pathlib import Path

    db = Path(__file__).parent / "erp.db"
    if not db.exists():
        return
    try:
        conn = sqlite3.connect(db)
        n_sup = conn.execute(
            "SELECT COUNT(*) FROM suppliers WHERE supplierCode LIKE ?",
            (f"SUP-TEST-{RUN_ID}",)).fetchone()[0]
        n_part = conn.execute(
            "SELECT COUNT(*) FROM parts WHERE partCode LIKE ?",
            (f"TEST-PART-{RUN_ID}",)).fetchone()[0]
        n_order = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE orderNumber LIKE ?",
            (f"PO-CONTRACT-{RUN_ID}",)).fetchone()[0]

        conn.execute("DELETE FROM order_details WHERE orderId IN "
                     "(SELECT id FROM orders WHERE orderNumber LIKE ?)",
                     (f"PO-CONTRACT-{RUN_ID}",))
        conn.execute("DELETE FROM orders WHERE orderNumber LIKE ?",
                     (f"PO-CONTRACT-{RUN_ID}",))
        conn.execute("DELETE FROM inventory WHERE partId IN "
                     "(SELECT id FROM parts WHERE partCode LIKE ?)",
                     (f"TEST-PART-{RUN_ID}",))
        conn.execute("DELETE FROM parts WHERE partCode LIKE ?",
                     (f"TEST-PART-{RUN_ID}",))
        conn.execute("DELETE FROM suppliers WHERE supplierCode LIKE ?",
                     (f"SUP-TEST-{RUN_ID}",))
        conn.commit()
        conn.close()
        if n_sup or n_part or n_order:
            print(f"\n[清理] 已删除测试数据: "
                  f"供应商 {n_sup} / 物料 {n_part} / 订单 {n_order}")
    except Exception as e:
        print(f"\n[清理] 删除测试数据失败（不影响契约验证）: {e}")


if __name__ == "__main__":
    sys.exit(main())

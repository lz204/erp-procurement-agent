"""P0 端到端验证：审批拦截 + 认证

验证 mock-erp 侧：
1. 无审批令牌的写操作 → 403
2. 审批令牌签发（需 SERVICE_TOKEN）
3. 有审批令牌的写操作 → 成功
4. 一次性令牌：二次使用 → 403
"""
from __future__ import annotations

import json
import os
import sys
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

PASS = 0
FAIL = 0
ISSUES: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK   {name}")
    else:
        FAIL += 1
        ISSUES.append(f"{name} {detail}")
        print(f"  FAIL {name} {detail}")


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


def main() -> int:
    print("[1] 无审批令牌的写操作必须被拒绝")
    # 找一个【量产】物料（不能是 EOL，否则会被 EOL 校验先拦下）
    parts = req("GET", "/api/parts/page",
                {"current": 1, "size": 1, "lifecycle": "量产"})
    pid = parts["data"]["records"][0]["id"]

    r = req("POST", "/api/orders/create", body={
        "orderNumber": "PO-P0-TEST-001",
        "orderDetail": [{"partId": pid, "quantity": 10, "unitPrice": 1.0}],
    })
    ok("order_create 无审批 → 403", r.get("code") == 403,
       f"code={r.get('code')} msg={r.get('message','')[:60]}")

    r = req("POST", "/api/inventory/inbound",
            {"partId": pid, "quantity": 5})
    ok("inventory_inbound 无审批 → 403", r.get("code") == 403,
       f"code={r.get('code')}")

    r = req("POST", "/api/inventory/outbound",
            {"partId": pid, "quantity": 5})
    ok("inventory_outbound 无审批 → 403", r.get("code") == 403)

    r = req("POST", "/api/alternatives/save", body={
        "sourcePartId": 1, "candidatePartId": 2,
    })
    ok("alt_save 无审批 → 403", r.get("code") == 403,
       f"code={r.get('code')}")

    r = req("POST", "/api/suppliers/create", body={
        "supplierCode": "SUP-P0-TEST", "name": "P0测试供应商",
    })
    ok("supplier_create 无审批 → 403", r.get("code") == 403)

    r = req("POST", "/api/parts/create", body={
        "partCode": "PART-P0-TEST", "name": "P0测试物料",
        "purchasePrice": 1.0,
    })
    ok("part_create 无审批 → 403", r.get("code") == 403)

    print("\n[2] 审批签发（需 SERVICE_TOKEN）")
    r = req("POST", "/api/approvals/issue", body={
        "tool_name": "order_create", "approver": "u-test",
        "decision": "approved",
    })
    ok("无 service token 签发被拒", r.get("code") == 401,
       f"code={r.get('code')}")

    r = req("POST", "/api/approvals/issue", body={
        "tool_name": "order_create", "approver": "u-test",
        "decision": "approved",
    }, headers={"X-Service-Token": SERVICE_TOKEN})
    ok("有 service token 签发成功", r.get("code") == 200,
       f"code={r.get('code')} msg={r.get('message','')[:60]}")
    approval_id = (r.get("data") or {}).get("approval_id")

    print("\n[3] 有审批令牌的写操作应成功")
    if approval_id:
        r = req("POST", "/api/orders/create", body={
            "orderNumber": "PO-P0-TEST-002",
            "orderDetail": [{"partId": pid, "quantity": 10, "unitPrice": 1.0}],
            "status": 4,   # 客户端试图直接设为"已完成"
            "totalAmount": 0.01,  # 客户端试图伪造金额
        }, headers={"X-Approval-Id": approval_id})
        ok("order_create 有审批 → 成功", r.get("code") == 200,
           f"code={r.get('code')} msg={r.get('message','')[:80]}")
        data = r.get("data") or {}
        # 服务端重算金额：10 * 1.0 = 10.0
        ok("金额由服务端重算（忽略客户端 totalAmount）",
           abs((data.get("totalAmount") or 0) - 10.0) < 0.01,
           f"got {data.get('totalAmount')}")
        # 状态由服务端设为 0（待审核），忽略客户端 status=4
        ok("状态由服务端设定（忽略客户端 status）",
           data.get("status") == 0, f"got {data.get('status')}")
        ok("审批人来自服务端记录",
           data.get("approvedBy") == "u-test", str(data.get("approvedBy")))

        # 一次性：复用同一 approval_id
        r2 = req("POST", "/api/orders/create", body={
            "orderNumber": "PO-P0-TEST-003",
            "orderDetail": [{"partId": pid, "quantity": 1, "unitPrice": 1.0}],
        }, headers={"X-Approval-Id": approval_id})
        ok("同一审批令牌不能复用", r2.get("code") == 403,
           f"code={r2.get('code')}")

    print("\n[4] EOL 物料拦截（服务端）")
    # 找一个 EOL 物料
    eol = req("GET", "/api/parts/page",
              {"current": 1, "size": 1, "lifecycle": "EOL"})
    eol_parts = eol["data"]["records"]
    if eol_parts:
        eol_id = eol_parts[0]["id"]
        # 签发审批
        r = req("POST", "/api/approvals/issue", body={
            "tool_name": "order_create", "approver": "u-test",
            "decision": "approved",
        }, headers={"X-Service-Token": SERVICE_TOKEN})
        aid = (r.get("data") or {}).get("approval_id")
        r = req("POST", "/api/orders/create", body={
            "orderNumber": "PO-P0-EOL-001",
            "orderDetail": [{"partId": eol_id, "quantity": 1,
                             "unitPrice": 1.0}],
        }, headers={"X-Approval-Id": aid})
        ok("EOL 物料下单被服务端拦截", r.get("code") == 400,
           f"code={r.get('code')} msg={r.get('message','')[:80]}")
        ok("错误信息提到 EOL",
           "EOL" in (r.get("message") or "") or "停产" in (r.get("message") or ""),
           r.get("message", "")[:80])

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if ISSUES:
        print("\n失败详情:")
        for i in ISSUES:
            print(f"  [FAIL] {i}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

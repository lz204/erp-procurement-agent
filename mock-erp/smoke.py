"""Mock ERP 冒烟测试 —— 重启后验证服务在新依赖下正常工作"""
from __future__ import annotations

import json
import os
import sys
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
FAILURES: list[str] = []


def get(path: str, params: dict | None = None) -> dict:
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.loads(r.read().decode())


def post(path: str, body: dict, headers: dict | None = None) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def issue_approval(tool_name: str, approver: str = "smoke-test") -> str | None:
    """签发一次性审批令牌（P0：写操作必须带 X-Approval-Id）。"""
    r = post("/api/approvals/issue", {
        "tool_name": tool_name,
        "approver": approver,
        "decision": "approved",
    }, headers={"X-Service-Token": SERVICE_TOKEN})
    if r.get("code") == 200:
        return (r.get("data") or {}).get("approval_id")
    return None


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK   {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name} {detail}")
        print(f"  FAIL {name} {detail}")


def main() -> int:
    print("Mock ERP 冒烟测试\n")

    print("[1] 健康检查")
    r = get("/health")
    check("health", r.get("code") == 200)
    print(f"    {r['data']}")

    print("\n[2] 各域基础查询")
    r = get("/api/suppliers/page", {"current": 1, "size": 3})
    check("suppliers", r.get("code") == 200 and r["data"]["total"] > 0,
          f"total={r['data'].get('total')}")

    r = get("/api/parts/page", {"current": 1, "size": 3})
    check("parts", r.get("code") == 200 and r["data"]["total"] > 0,
          f"total={r['data'].get('total')}")
    total_parts = r["data"]["total"]

    r = get("/api/orders/page", {"current": 1, "size": 3})
    check("orders", r.get("code") == 200 and r["data"]["total"] > 0,
          f"total={r['data'].get('total')}")

    r = get("/api/inventory/check")
    check("inventory", r.get("code") == 200 and r["data"]["totalSku"] > 0)

    print("\n[3] 3C 元器件业务特征")
    r = get("/api/parts/page", {"current": 1, "size": 1, "lifecycle": "EOL"})
    eol_total = r["data"]["total"]
    check("存在 EOL 物料", eol_total > 0, f"total={eol_total}")
    print(f"    EOL/NRND 物料: {eol_total} 条")

    r = get("/api/inventory/warning")
    warn = len(r["data"])
    check("存在库存预警", warn > 0, f"count={warn}")
    print(f"    库存预警: {warn} 条")

    # 验证分类均为 3C 电子元器件大类
    r = get("/api/parts/page", {"current": 1, "size": 200})
    cats = {p["category"] for p in r["data"]["records"] if p.get("category")}
    print(f"    一级分类: {sorted(cats)}")
    check("分类是 3C 元器件", any(c in cats for c in
          ("被动元件", "集成电路", "连接器")), f"cats={cats}")
    check("分类均为 3C 元器件大类", cats <= {"被动元件", "分立半导体", "集成电路", "光电器件",
                                                "晶振与时钟", "连接器", "PCB"}, f"cats={cats}")

    subs = {p["subCategory"] for p in r["data"]["records"] if p.get("subCategory")}
    print(f"    二级分类: {sorted(subs)}")

    print("\n[4] 替代料核心链路")
    r = get("/api/parts/page", {"current": 1, "size": 1, "lifecycle": "EOL"})
    src = r["data"]["records"][0]
    src_id = src["id"]
    print(f"    源料号: {src['partCode']} ({src['subCategory']}, {src['package']})")

    r = get("/api/alternatives/search", {"sourcePartId": src_id})
    cands = r["data"]["candidates"]
    check("宽召回有候选", len(cands) > 0, f"count={len(cands)}")
    print(f"    宽召回: {len(cands)} 个候选")

    cand_ids = [c["id"] for c in cands[:10]]
    r = post("/api/alternatives/verify",
             {"sourcePartId": src_id, "candidatePartIds": cand_ids})
    vd = r["data"]
    passed = [x for x in vd["results"] if x["pass"]]
    failed = [x for x in vd["results"] if not x["pass"]]
    print(f"    校验: {vd['passedCount']}/{vd['totalCount']} 通过")
    check("存在通过的候选", len(passed) > 0, f"count={len(passed)}")
    check("存在未通过的候选", len(failed) > 0, f"count={len(failed)}")

    if failed:
        f0 = failed[0]
        items = [k for k, v in f0["checks"].items() if not v["pass"]]
        print(f"    未通过示例: {f0['partCode']} -> {items}")
        check("失败项可定位", len(items) > 0)

    if passed:
        # P0：写操作必须带审批令牌
        aid = issue_approval("alt_save")
        r = post("/api/alternatives/save", {
            "sourcePartId": src_id,
            "candidatePartId": passed[0]["candidatePartId"],
            "relationType": "参数等价",
            "status": "approved",
        }, headers={"X-Approval-Id": aid} if aid else None)
        check("save 通过校验的候选", r.get("code") == 200, str(r.get("message")))

    if failed:
        # 即使带审批令牌，未通过校验的候选仍应被拒（返回 400 而非 403）
        aid2 = issue_approval("alt_save")
        r = post("/api/alternatives/save", {
            "sourcePartId": src_id,
            "candidatePartId": failed[0]["candidatePartId"],
        }, headers={"X-Approval-Id": aid2} if aid2 else None)
        check("save 拒绝未通过校验的候选", r.get("code") != 200,
              f"code={r.get('code')}")

    print(f"\n{'=' * 50}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if FAILURES:
        for f in FAILURES:
            print(f"  [FAIL] {f}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print(f"\n连接失败: {type(e).__name__}: {e}")
        sys.exit(2)

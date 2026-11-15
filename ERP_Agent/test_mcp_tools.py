"""MCP 工具层验证 —— 直接调用工具函数，验证 26 个工具都能连通自建 ERP

不启动 MCP Server，直接 import 工具模块并调用注册的 async 函数，
这样能验证"工具 → HTTP → ERP"这条链路，而不受 SSE 传输影响。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 确保 .env 被加载（ERP_BASE_URL 指向自建后端）
from src.agent.env_utils import get_env  # noqa: E402

PASS = 0
FAIL = 0
FAILURES: list[str] = []
TOOLS: dict[str, object] = {}


class FakeMCP:
    """捕获 @mcp.tool() 注册的函数"""

    def tool(self):
        def deco(fn):
            TOOLS[fn.__name__] = fn
            return fn
        return deco


def register_all() -> None:
    from src.mcp_server.tools.suppliers_tools import register_supplier_tools
    from src.mcp_server.tools.parts_tools import register_parts_tools
    from src.mcp_server.tools.order_tools import register_order_tools
    from src.mcp_server.tools.inventory_tools import register_inventory_tools
    from src.mcp_server.tools.alternatives_tools import register_alternative_tools

    fake = FakeMCP()
    register_supplier_tools(fake)
    register_parts_tools(fake)
    register_order_tools(fake)
    register_inventory_tools(fake)
    register_alternative_tools(fake)


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILURES.append(f"{name} {detail}")


def parse(raw: str) -> dict:
    return json.loads(raw)


def _issue_approval(tool_name: str, approver: str = "mcp-test") -> str | None:
    """签发一次性审批令牌（P0：写操作必须带审批令牌）。

    通过 mock-erp 的 /api/approvals/issue 接口，需 SERVICE_TOKEN。
    """
    import urllib.request

    base = get_env("ERP_BASE_URL", "http://127.0.0.1:8081")
    service_token = get_env("SERVICE_TOKEN", "dev-service-token")
    body = json.dumps({
        "tool_name": tool_name,
        "approver": approver,
        "decision": "approved",
    }).encode()
    req = urllib.request.Request(
        f"{base}/api/approvals/issue", data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Service-Token", service_token)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
        if data.get("code") == 200:
            return (data.get("data") or {}).get("approval_id")
    except Exception:
        pass
    return None


async def call(tool_name: str, **kwargs) -> dict:
    """调用注册的 MCP 工具。

    注意：形参必须叫 tool_name 而不是 name —— 否则调用
    supplier_query(name="华强") 时会与形参 name 冲突，
    报 "got multiple values for argument 'name'"。
    """
    fn = TOOLS[tool_name]
    raw = await fn(**kwargs)
    return parse(raw)


async def main() -> int:
    base = get_env("ERP_BASE_URL", "")
    print(f"ERP_BASE_URL = {base}")
    check("ERP_BASE_URL 指向自建后端", "127.0.0.1" in base or "localhost" in base,
          f"got {base}")

    register_all()
    print(f"注册工具数: {len(TOOLS)}")
    check("工具总数 = 26", len(TOOLS) == 26, f"got {len(TOOLS)}")

    expected = {
        "supplier_query", "supplier_page", "supplier_get", "supplier_create",
        "supplier_update_status",
        "part_query", "part_search", "part_by_supplier", "part_page",
        "part_create",
        "order_create", "order_update", "order_page", "order_get",
        "order_search_details", "order_statistics", "order_update_status",
        "inventory_warning", "inventory_page", "inventory_check",
        "inventory_inbound", "inventory_outbound", "inventory_get",
        "alt_search", "alt_verify", "alt_save",
    }
    missing = expected - set(TOOLS)
    extra = set(TOOLS) - expected
    check("工具名完全匹配", not missing and not extra,
          f"missing={missing} extra={extra}")

    print("\n[1] 供应商域")
    r = await call("supplier_page", current=1, size=3)
    check("supplier_page", r.get("code") == 200, str(r.get("message")))
    check("supplier_page 分页结构",
          all(k in r["data"] for k in ("records", "total", "pages")))

    r = await call("supplier_query", name="华强")
    check("supplier_query", r.get("code") == 200 and len(r["data"]) >= 1)

    print("\n[2] 物料域")
    r = await call("part_page", current=1, size=3, lifecycle="EOL")
    check("part_page 按 EOL 过滤", r.get("code") == 200)
    eol = r["data"]["records"]
    check("存在 EOL 物料", len(eol) >= 1, f"got {len(eol)}")

    if eol:
        src_id = eol[0]["id"]
        r = await call("part_query", id=src_id)
        check("part_query", r.get("code") == 200)
        d = r["data"]
        check("part_query 有结构化 spec", isinstance(d.get("spec"), dict))
        check("part_query 有 subCategory", bool(d.get("subCategory")))
        print(f"    原料号: {d['partCode']} / {d['subCategory']} / "
              f"{d['package']} / {d['lifecycle']}")

        print("\n[3] 替代料域（核心链路）")
        r = await call("alt_search", source_part_id=src_id)
        check("alt_search", r.get("code") == 200)
        cands = r["data"]["candidates"]
        check("宽召回有候选", len(cands) >= 1, f"got {len(cands)}")
        print(f"    宽召回 {len(cands)} 个候选")

        cand_ids = [c["id"] for c in cands[:10]]
        r = await call("alt_verify",
                       source_part_id=src_id,
                       candidate_part_ids=cand_ids)
        check("alt_verify", r.get("code") == 200)
        vd = r["data"]
        check("alt_verify 返回 results", "results" in vd)
        check("alt_verify 统计通过数", "passedCount" in vd)
        print(f"    校验结果: {vd['passedCount']}/{vd['totalCount']} 通过")

        passed = [x for x in vd["results"] if x["pass"]]
        failed = [x for x in vd["results"] if not x["pass"]]
        check("存在通过校验的候选", len(passed) >= 1, f"got {len(passed)}")
        check("存在未通过校验的候选（闸门有活干）", len(failed) >= 1,
              f"got {len(failed)}")

        if failed:
            # 验证失败项信息完整（能解释原因）
            f0 = failed[0]
            failed_items = [k for k, v in f0["checks"].items() if not v["pass"]]
            check("失败项可定位", len(failed_items) >= 1, str(failed_items))
            print(f"    未通过示例: {f0['partCode']} 失败项={failed_items}")

        if passed:
            p0 = passed[0]
            # P0：写操作需要审批令牌（模拟 HITL 批准后的签发）
            aid = _issue_approval("alt_save")
            r = await call("alt_save",
                           source_part_id=src_id,
                           candidate_part_id=p0["candidatePartId"],
                           relation_type="参数等价",
                           llm_reason="同为同封装同参数",
                           status="approved",
                           approval_id=aid)
            check("alt_save 通过校验的候选", r.get("code") == 200,
                  str(r.get("message")))

        if failed:
            # 即使带审批令牌，未通过校验的候选仍应被拒（返回 400）
            aid2 = _issue_approval("alt_save")
            r = await call("alt_save",
                           source_part_id=src_id,
                           candidate_part_id=failed[0]["candidatePartId"],
                           approval_id=aid2)
            check("alt_save 拒绝未通过校验的候选", r.get("code") != 200,
                  f"code={r.get('code')}")

    print("\n[4] 订单域")
    r = await call("order_statistics")
    check("order_statistics", r.get("code") == 200)
    check("统计含 orderCount", "orderCount" in r["data"])
    print(f"    订单数 {r['data']['orderCount']}, "
          f"总额 {r['data']['totalAmount']}")

    r = await call("order_search_details")
    check("order_search_details", r.get("code") == 200)
    if r["data"]:
        check("明细含 partDetail", "partDetail" in r["data"][0])

    print("\n[5] 库存域")
    r = await call("inventory_warning")
    check("inventory_warning", r.get("code") == 200)
    # 新结构：data 是 {totalCount, returned, records}
    d = r.get("data") or {}
    check("有 totalCount", "totalCount" in d, str(list(d)))
    check("有预警", d.get("totalCount", 0) >= 1, f"got {d.get('totalCount')}")
    check("明细已截断", d.get("returned", 0) <= 20,
          f"returned={d.get('returned')}")
    print(f"    预警 {d.get('totalCount')} 条，返回 {d.get('returned')} 条")

    r = await call("inventory_check")
    check("inventory_check", r.get("code") == 200)
    print(f"    SKU {r['data']['totalSku']}, "
          f"预警 {r['data']['warningCount']}, "
          f"总值 {r['data']['totalStockValue']}")

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if FAILURES:
        print("\n失败详情:")
        for f in FAILURES:
            print(f"  [FAIL] {f}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

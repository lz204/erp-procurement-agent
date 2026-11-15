"""MCP 客户端端到端验证

验证重写后的 mcp_client.py（MCP SDK 原生客户端）能：
1. 连上 MCP Server
2. 列出全部 26 个工具
3. 把 MCP 工具正确包装成 LangChain 工具
4. 实际调用工具能拿到真实数据
"""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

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


async def main() -> int:
    from langchain_core.tools import BaseTool

    from src.agent.tools.mcp_client import (
        invalidate_cache,
        load_mcp_tools,
    )

    print("[1] 连接 MCP Server 并列出工具")
    invalidate_cache()
    tools = await load_mcp_tools(force_refresh=True)

    ok("成功加载工具", len(tools) > 0, f"got {len(tools)}")
    ok("工具数 = 26", len(tools) == 26, f"got {len(tools)}")

    names = sorted(t.name for t in tools)
    print(f"    工具: {', '.join(names[:8])} ...")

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
    missing = expected - set(names)
    extra = set(names) - expected
    ok("工具名完全匹配", not missing and not extra,
       f"missing={missing} extra={extra}")

    print("\n[2] 工具是 LangChain BaseTool")
    ok("全部是 BaseTool 实例",
       all(isinstance(t, BaseTool) for t in tools))
    ok("全部有 description",
       all(bool(t.description) for t in tools))

    print("\n[3] 参数 schema 正确生成")
    by_name = {t.name: t for t in tools}
    for tname, expect_fields in [
        ("supplier_page", {"current", "size"}),
        ("part_page", {"current", "size", "lifecycle"}),
        ("alt_search", {"source_part_id"}),
        ("alt_verify", {"source_part_id", "candidate_part_ids"}),
        ("inventory_warning", set()),
    ]:
        t = by_name.get(tname)
        if t is None:
            ok(f"{tname} 存在", False)
            continue
        schema = t.args_schema.model_json_schema()
        props = set(schema.get("properties", {}).keys())
        ok(f"{tname} 参数含 {expect_fields}",
           expect_fields <= props, f"got {props}")

    print("\n[4] 实际调用工具（真实数据）")
    # 4.1 供应商分页
    r = await by_name["supplier_page"].ainvoke(
        {"current": 1, "size": 3, "name": None, "status": None,
         "credit_rating": None})
    ok("supplier_page 返回数据", "supplierCode" in r or "records" in r,
       r[:120])

    # 4.2 查 EOL 物料
    r = await by_name["part_page"].ainvoke(
        {"current": 1, "size": 5, "name": None, "category": None,
         "supplier_id": None, "sub_category": None,
         "lifecycle": "EOL", "package": None})
    ok("part_page 按 EOL 过滤", "GRM" in r or "partCode" in r, r[:120])

    # 4.3 替代料链路
    import json
    r = await by_name["part_page"].ainvoke(
        {"current": 1, "size": 1, "name": None, "category": None,
         "supplier_id": None, "sub_category": None,
         "lifecycle": "EOL", "package": None})
    data = json.loads(r)
    src_id = data["data"]["records"][0]["id"]
    src_code = data["data"]["records"][0]["partCode"]
    print(f"    源料号: {src_code} (id={src_id})")

    r = await by_name["alt_search"].ainvoke(
        {"source_part_id": src_id, "limit": 20})
    data = json.loads(r)
    cands = data["data"]["candidates"]
    ok("alt_search 宽召回", len(cands) > 0, f"got {len(cands)}")
    print(f"    宽召回 {len(cands)} 个候选")

    cand_ids = [c["id"] for c in cands[:10]]
    r = await by_name["alt_verify"].ainvoke(
        {"source_part_id": src_id, "candidate_part_ids": cand_ids})
    data = json.loads(r)
    vd = data["data"]
    ok("alt_verify 返回结果", "results" in vd)
    ok("alt_verify 有通过项", vd["passedCount"] > 0,
       f"{vd['passedCount']}/{vd['totalCount']}")
    ok("alt_verify 有拒绝项", vd["passedCount"] < vd["totalCount"],
       f"{vd['passedCount']}/{vd['totalCount']}")
    print(f"    校验: {vd['passedCount']}/{vd['totalCount']} 通过")

    # 4.4 库存预警
    r = await by_name["inventory_warning"].ainvoke({})
    ok("inventory_warning 返回数据", len(r) > 50, r[:80])
    # 新结构应含 totalCount，避免 Agent 靠数数组长度
    ok("inventory_warning 含 totalCount", "totalCount" in r, r[:120])

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if ISSUES:
        for i in ISSUES:
            print(f"  [FAIL] {i}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

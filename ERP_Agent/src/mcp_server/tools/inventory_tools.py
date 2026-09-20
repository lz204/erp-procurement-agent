"""
库存管理 MCP 工具
inventory_warning / inventory_page / inventory_check / inventory_inbound / inventory_outbound
"""
import json
from typing import Optional
from fastmcp import FastMCP
from ..http_base import approval_headers, erp_client


def register_inventory_tools(mcp: FastMCP):
    """注册库存管理工具到 MCP Server"""

    @mcp.tool()
    async def inventory_warning(limit: int = 20) -> str:
        """获取库存预警列表（当前库存低于安全库存的元器件）。

        ✅ 回答"有多少物料低于安全库存"这类问题时，直接读 totalCount，
           **不要为了数条数去调大 limit 或反复 read_file** —— totalCount
           就是完整数量，与 limit 无关。

        ⚠️ 默认只返回缺口最大的 20 条明细，但 totalCount 始终是完整数量。
        完整列表 JSON 体积过大会触发工具结果落盘，Agent 需反复 read_file
        才能数清条数，既浪费 token 又容易数错。

        Args:
            limit: 返回明细条数上限，默认 20。除非用户明确要求"列出全部"，
                   否则保持默认。

        Returns:
            JSON 含：
            - totalCount：完整预警总数（回答问题用这个）
            - returned：本次返回明细条数
            - records：明细列表（按缺口比例降序）
        """
        result = await erp_client.get("/api/inventory/warning")
        records = result.get("data") or []
        total = len(records)

        # 按缺口比例排序：缺得最狠的排前面，比按 partId 排序更有业务意义
        def gap_ratio(r: dict) -> float:
            cur = r.get("currentQuantity") or 0
            safe = r.get("safetyStock") or 0
            return (safe - cur) / safe if safe > 0 else 0.0

        ordered = sorted(records, key=gap_ratio, reverse=True)[:max(1, limit)]

        payload = {
            "code": 200,
            "message": "操作成功",
            "data": {
                # totalCount 放最前面，且用 summary 一句话直给答案，
                # 避免 Agent 去数 records 长度（会被 limit 截断而算错）
                "totalCount": total,
                "summary": f"当前共 {total} 个物料库存低于安全库存",
                "returned": len(ordered),
                "note": (f"totalCount={total} 是完整数量，直接用它回答"
                         f"「有多少」类问题；records 仅返回缺口最大的 "
                         f"{len(ordered)} 条明细，不要用 records 长度作答"),
                "records": ordered,
            },
            "timestamp": result.get("timestamp"),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def inventory_page(
        current: int = 1,
        size: int = 10,
        part_name: str = None,
        warehouse_location: str = None,
    ) -> str:
        """分页查询库存列表。

        Args:
            current: 当前页码，默认1
            size: 每页大小，默认10
            part_name: 零件名称（可选，模糊匹配）
            warehouse_location: 仓库位置（可选）

        Returns:
            分页库存数据JSON，包含 currentQuantity, safetyStock, warehouseLocation, partDetail
        """
        params = {
            "current": current,
            "size": size,
            "partName": part_name,
            "warehouseLocation": warehouse_location,
        }
        result = await erp_client.get("/api/inventory/page", params=params)
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def inventory_check() -> str:
        """执行库存盘点，返回库存总览统计。

        Returns:
            库存盘点统计JSON，包含总SKU数、预警数量、总库存价值等
        """
        result = await erp_client.get("/api/inventory/check")
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def inventory_inbound(
        part_id: int,
        quantity: int,
        warehouse_location: str = None,
        approval_id: Optional[str] = None,
    ) -> str:
        """执行入库操作（写操作，必须经 HITL 审批）。

        Args:
            part_id: 物料ID（必填）.
            quantity: 入库数量（必填，>0）
            warehouse_location: 仓库位置（可选）
            approval_id: 人工审批令牌（Agent 自动注入；直调会被拒绝 403）

        Returns:
            操作结果JSON
        """
        params = {
            "partId": part_id,
            "quantity": quantity,
            "warehouseLocation": warehouse_location,
        }
        result = await erp_client.post(
            "/api/inventory/inbound", params=params,
            headers=approval_headers(approval_id))
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def inventory_outbound(part_id: int, quantity: int,
                                 approval_id: Optional[str] = None) -> str:
        """执行出库操作（写操作，必须经 HITL 审批）。

        Args:
            part_id: 物料ID（必填）
            quantity: 出库数量（必填，>0）
            approval_id: 人工审批令牌

        Returns:
            操作结果JSON
        """
        params = {
            "partId": part_id,
            "quantity": quantity,
        }
        result = await erp_client.post(
            "/api/inventory/outbound", params=params,
            headers=approval_headers(approval_id))
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def inventory_get(id: int) -> str:
        """获取单条库存记录详情。

        Args:
            id: 库存记录ID

        Returns:
            库存详情JSON
        """
        result = await erp_client.get(f"/api/inventory/get/{id}")
        return json.dumps(result, ensure_ascii=False, indent=2)

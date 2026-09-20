"""
产品/物料管理 MCP 工具
part_query / part_search / part_by_supplier / part_page
"""
import json
from typing import Optional
from fastmcp import FastMCP
from ..http_base import approval_headers, erp_client


def register_parts_tools(mcp: FastMCP):
    """注册物料管理工具到 MCP Server"""

    @mcp.tool()
    async def part_query(id: int) -> str:
        """获取单个物料的详细信息。

        Args:
            id: 物料ID

        Returns:
            物料详细信息JSON，包含 partCode, name, category, subCategory,
            manufacturer, model, package, spec（结构化参数：容值/阻值/耐压/
            介质/极性/温度范围/引脚数）, lifecycle, purchasePrice, supplierId
        """
        result = await erp_client.get(f"/api/parts/get/{id}")
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def part_search(name: str) -> str:
        """根据名称关键字搜索物料。

        Args:
            name: 物料名称关键字，例如"陶瓷电容"、"贴片电阻"、"MOSFET"

        Returns:
            匹配的物料列表JSON
        """
        result = await erp_client.get("/api/parts/search", params={"name": name})
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def part_by_supplier(supplier_id: int) -> str:
        """获取指定供应商的所有物料列表。

        Args:
            supplier_id: 供应商ID

        Returns:
            该供应商提供的物料列表JSON
        """
        result = await erp_client.get(f"/api/parts/supplier/{supplier_id}")
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def part_page(
        current: int = 1,
        size: int = 10,
        name: str = None,
        category: str = None,
        supplier_id: int = None,
        sub_category: str = None,
        lifecycle: str = None,
        package: str = None,
    ) -> str:
        """分页查询物料列表。

        Args:
            current: 当前页码，默认1
            size: 每页大小，默认10
            name: 物料名称（可选，模糊匹配）
            category: 一级分类（可选），例如"被动元件"、"集成电路"、"连接器"
            supplier_id: 供应商ID（可选）
            sub_category: 二级分类（可选），例如"MLCC"、"片式电阻"、"MOSFET"
            lifecycle: 生命周期（可选）：量产 / NRND / EOL / 缺货。
                       EOL 物料必须走替代料流程，不能直接下单
            package: 封装（可选），例如"0603"、"0805"、"SOT-23"

        Returns:
            分页物料数据JSON，包含 records, total, current, size, pages
        """
        params = {
            "current": current,
            "size": size,
            "name": name,
            "category": category,
            "supplierId": supplier_id,
            "subCategory": sub_category,
            "lifecycle": lifecycle,
            "package": package,
        }
        result = await erp_client.get("/api/parts/page", params=params)
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def part_create(
        part_code: str,
        name: str,
        purchase_price: float,
        category: str = None,
        sub_category: str = None,
        manufacturer: str = None,
        package: str = None,
        spec: str = None,
        model: str = None,
        specification: str = None,
        unit: str = None,
        suggested_retail_price: float = None,
        stock_warning_value: int = None,
        supplier_id: int = None,
        lifecycle: str = None,
        description: str = None,
        approval_id: Optional[str] = None,
    ) -> str:
        """创建新物料（写操作，必须经 HITL 审批）。

        Args:
            part_code: 物料编码（必填，通常是原厂料号）
            name: 物料名称（必填）
            purchase_price: 采购单价（必填，>=0）
            category: 一级分类（被动元件/分立半导体/集成电路/连接器/PCB/晶振与时钟/光电器件/保护器件）
            sub_category: 二级分类（MLCC/片式电阻/MOSFET/MCU/LDO 等）
            manufacturer: 原厂名称
            package: 封装（0603/0805/SOT-23/LQFP-48 等）
            spec: 结构化参数JSON字符串，如 {"capacitance":"100nF","ratedVoltage":"16V","dielectric":"X7R","tempRange":"-55~125℃","pins":2}
            model: 型号
            specification: 规格描述
            unit: 单位（个/套/件）
            suggested_retail_price: 建议零售价
            stock_warning_value: 库存预警值
            supplier_id: 供应商ID
            lifecycle: 生命周期（量产/NRND/EOL/缺货）
            description: 描述
            approval_id: 人工审批令牌（Agent 自动注入；直调会被拒绝 403）

        Returns:
            创建结果JSON
        """
        data = {
            "partCode": part_code,
            "name": name,
            "purchasePrice": purchase_price,
            "category": category,
            "subCategory": sub_category,
            "manufacturer": manufacturer,
            "package": package,
            "spec": json.loads(spec) if isinstance(spec, str) and spec else spec,
            "model": model,
            "specification": specification,
            "unit": unit,
            "suggestedRetailPrice": suggested_retail_price,
            "stockWarningValue": stock_warning_value,
            "supplierId": supplier_id,
            "lifecycle": lifecycle,
            "description": description,
        }
        data = {k: v for k, v in data.items() if v is not None}
        result = await erp_client.post(
            "/api/parts/create", json_data=data,
            headers=approval_headers(approval_id))
        return json.dumps(result, ensure_ascii=False, indent=2)

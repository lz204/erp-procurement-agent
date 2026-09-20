"""
替代料管理 MCP 工具（新增）
alt_search / alt_verify / alt_save

设计原则：召回要宽，闸门要严。
- alt_search 只做同品类粗筛，不施加任何硬约束
- alt_verify 是唯一的硬约束执行点（纯代码，不经过 LLM）
- alt_save 服务端会重算校验，不信任客户端传入结果
"""
import json
from typing import Optional
from fastmcp import FastMCP
from ..http_base import approval_headers, erp_client


def register_alternative_tools(mcp: FastMCP):
    """注册替代料管理工具到 MCP Server"""

    @mcp.tool()
    async def alt_search(source_part_id: int, limit: int = 40) -> str:
        """宽召回同品类替代料候选。

        只按 category + subCategory 做粗筛，**不施加封装/容值/耐压/介质/温度等硬约束**。
        返回的候选里必然混着不合格项，这是设计如此 ——
        硬约束统一由 alt_verify 执行，避免重复过滤导致校验失去意义。

        Args:
            source_part_id: 原料号的数据库ID
            limit: 返回候选上限，默认40

        Returns:
            JSON，含 source（原料号完整信息）和 candidates（候选列表）
        """
        result = await erp_client.get(
            "/api/alternatives/search",
            params={"sourcePartId": source_part_id, "limit": limit},
        )
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def alt_verify(source_part_id: int, candidate_part_ids: list[int]) -> str:
        """对候选执行确定性校验（纯代码，不经过 LLM）。

        按品类分派校验项（4–7 项，SPEC_MAP 共 14 个键含铝电解）：
          - MLCC 7项：封装/引脚/标称值等值/耐压/介质同族/温度覆盖/lifecycle
          - 钽电容、铝电解 7项：封装/引脚/极性/标称值等值/耐压/温度覆盖/lifecycle
          - MOSFET 7项：封装/引脚/沟道/vds/id/温度覆盖/lifecycle
          - 电阻、电感、磁珠 6项：封装/引脚/标称值等值/功率或额定电流/温度覆盖/lifecycle
          - TVS/LDO 6项；晶振/LED 5项；MCU/连接器/PCB 仅 4 项基础项

        关键规则：
          - 标称值必须【等值】，不是越大越好（0.1uF→1uF 会改变滤波特性）
          - 介质只判【同族】，不比高低（C0G 与 X7R 是"不同"不是"优劣"）
          - 耐压/功率/额定电流可以更大（单调）
          - 候选自身不能是 EOL

        Args:
            source_part_id: 原料号ID
            candidate_part_ids: 候选物料ID列表

        Returns:
            JSON，含每个候选的 pass 与逐项 checks（失败项可直接用于解释原因）
        """
        result = await erp_client.post(
            "/api/alternatives/verify",
            json_data={
                "sourcePartId": source_part_id,
                "candidatePartIds": candidate_part_ids,
            },
        )
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def alt_save(
        source_part_id: int,
        candidate_part_id: int,
        relation_type: str = "参数等价",
        llm_reason: str = None,
        risk_note: str = None,
        status: str = "pending",
        approval_id: Optional[str] = None,
    ) -> str:
        """保存替代料关系（写操作，必须经 HITL 审批）。

        服务端会重新执行一次确定性校验，不通过则拒绝写入 ——
        不信任调用方传入的校验结果。
        审批状态与审批人由服务端审批记录决定，请求体里的 status 会被忽略。

        Args:
            source_part_id: 原料号ID
            candidate_part_id: 候选物料ID
            relation_type: 关系类型（pin-to-pin / 参数等价 / 降额可用 / 仅应急）
            llm_reason: 推荐理由（应引用具体参数值）
            risk_note: 风险提示
            status: 已废弃（服务端按审批记录设定）
            approval_id: 人工审批令牌（Agent 自动注入；直调会被拒绝 403）

        Returns:
            JSON，保存结果；若校验不通过会返回失败项
        """
        result = await erp_client.post(
            "/api/alternatives/save",
            json_data={
                "sourcePartId": source_part_id,
                "candidatePartId": candidate_part_id,
                "relationType": relation_type,
                "llmReason": llm_reason,
                "riskNote": risk_note,
            },
            headers=approval_headers(approval_id),
        )
        return json.dumps(result, ensure_ascii=False, indent=2)

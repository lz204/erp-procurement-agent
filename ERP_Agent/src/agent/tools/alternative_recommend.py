"""替代料推荐编排工具（本地自定义工具，对应 AGENTS.md 中的 alternative_recommend）。

调用自建 ERP 的推荐编排接口 GET /api/alternatives/recommend：
    Step 1 宽召回（同品类，不做硬约束过滤）
    Step 2 结构化相似度排序，只排序不排除，取 top_n（默认 8），带 matchScore
    Step 3 对 top_n 逐个执行确定性校验（纯代码，等价 alt_verify）

⚠️ 该工具只做编排与打分，不绕过、也不替代 alt_verify 的硬约束；
    LLM 只负责解释推荐理由，不能改变 pass 结果。
"""
from __future__ import annotations

import json
from typing import Optional

import httpx
from langchain_core.tools import tool

from ..config import ERP_BASE_URL
from ..env_utils import get_env
from ..log_utils import agent_logger


def _erp_base_url() -> str:
    return get_env("ERP_BASE_URL", ERP_BASE_URL) or ERP_BASE_URL


@tool
def alternative_recommend(source_part_id: int, top_n: int = 8) -> str:
    """替代料推荐编排：宽召回 → 相似度排序 top N → 确定性校验（纯代码）。

    当物料停产（EOL）/ 不推荐新设计（NRND）/ 缺货，或需要查找替代料时使用。
    返回每个候选的 matchScore、pass、逐项 checks 与 failedChecks；
    只有 pass=true 的候选才可作为"可用替代"推荐，理由必须引用具体参数值。

    Args:
        source_part_id: 原料号的数据库ID
        top_n: 排序后取前 N 个候选，默认 8

    Returns:
        推荐编排结果（JSON 文本）
    """
    url = f"{_erp_base_url().rstrip('/')}/api/alternatives/recommend"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                url,
                params={"sourcePartId": source_part_id, "top_n": top_n},
            )
        data = resp.json()
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception as e:  # 编排接口不可用时明确报错，不伪造推荐结果
        agent_logger.warning(f"alternative_recommend failed: {e}")
        return json.dumps(
            {
                "code": 503,
                "message": f"替代料推荐编排接口调用失败: {type(e).__name__}",
                "data": None,
            },
            ensure_ascii=False,
        )

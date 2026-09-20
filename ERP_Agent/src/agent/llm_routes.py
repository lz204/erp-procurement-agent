"""
模型路由 + 成本计价配置

设计原则（诚实版，别过度宣称）：
    这是【按任务类型路由】，不是"智能路由"。
    规划/评审用强模型，字段抽取/摘要用便宜的 —— 规则明确、可预测、可解释。

角色划分：
    planner    规划阶段（write_todos 前的思考）
    reviewer   评审阶段（RubricMiddleware 的 grader）
    executor   主执行（工具调用与回答生成）
    extractor  字段抽取（订单信息提取等结构化任务）
    summarizer 上下文摘要（长会话压缩）

单价说明：
    下表单价为公开价目表的量级参考，实际以阿里云百炼控制台为准。
    成本报表里的金额是【估算值】，用于横向对比不同角色的开销占比，
    不是账单金额。这一点必须在报表和面试里都说清楚。
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelRoute:
    """单个角色的模型配置。"""
    model: str
    input_price_per_1k: float    # 元 / 千 input token
    output_price_per_1k: float   # 元 / 千 output token
    note: str = ""


# ============================================================
# 路由表（YAML 之外的轻量方案：改这里不用改业务代码）
# ============================================================
# 单价参考（元/千token），数量级正确即可，报表会标注"估算"
DEFAULT_ROUTES: dict[str, ModelRoute] = {
    "planner": ModelRoute(
        "qwen-plus", 0.0008, 0.002,
        "规划需要强推理，用 plus",
    ),
    "reviewer": ModelRoute(
        "qwen-plus", 0.0008, 0.002,
        "评审 grader 需要判断力，用 plus",
    ),
    "executor": ModelRoute(
        "qwen-plus", 0.0008, 0.002,
        "主执行链路，质量优先",
    ),
    "extractor": ModelRoute(
        "qwen-turbo", 0.0003, 0.0006,
        "字段抽取是结构化任务，turbo 够用",
    ),
    "summarizer": ModelRoute(
        "qwen-turbo", 0.0003, 0.0006,
        "摘要压缩，turbo 够用",
    ),
}

# 未知角色回退到这个模型
FALLBACK_ROUTE = ModelRoute("qwen-plus", 0.0008, 0.002, "未知角色回退")

# 评测模式下强制 temperature=0（保证可复现）
EVAL_MODE = os.getenv("EVAL_MODE", "0") == "1"
DEFAULT_TEMPERATURE = 0.0 if EVAL_MODE else 0.1


def resolve_route(role: str) -> ModelRoute:
    """按角色解析模型路由。

    支持用环境变量覆盖单个角色的模型，便于 A/B 对比：
        LLM_ROUTE_EXECUTOR=qwen-max
    """
    override = os.getenv(f"LLM_ROUTE_{role.upper()}")
    base = DEFAULT_ROUTES.get(role, FALLBACK_ROUTE)
    if override:
        return ModelRoute(
            override, base.input_price_per_1k, base.output_price_per_1k,
            f"环境变量覆盖（原 {base.model}）",
        )
    return base


def estimate_cost(model: str, prompt_tokens: int,
                  completion_tokens: int) -> float:
    """按 token 数与单价估算成本（元）。

    ⚠️ 这是估算，不是账单。单价按公开价目表量级设定，
    实际计费以云厂商为准。

    单价查找顺序：
    1. 路由表里模型名精确匹配
    2. 模型名含 flash 的按 flash 档位（比 plus 便宜）
    3. 回退到 FALLBACK_ROUTE 单价
    """
    # 1) 精确匹配
    for r in DEFAULT_ROUTES.values():
        if r.model == model:
            return round(
                prompt_tokens / 1000 * r.input_price_per_1k
                + completion_tokens / 1000 * r.output_price_per_1k,
                6,
            )

    # 2) 按模型家族粗略分档（qwen-flash 系列比 plus 便宜约 1/4）
    m = (model or "").lower()
    if "flash" in m:
        in_p, out_p = 0.0002, 0.0005
    elif "turbo" in m:
        in_p, out_p = 0.0003, 0.0006
    elif "max" in m:
        in_p, out_p = 0.0024, 0.0096
    else:
        in_p, out_p = FALLBACK_ROUTE.input_price_per_1k, \
            FALLBACK_ROUTE.output_price_per_1k

    return round(prompt_tokens / 1000 * in_p
                 + completion_tokens / 1000 * out_p, 6)


def describe_routes() -> str:
    """生成路由表说明（含环境变量覆盖后的实际模型）。"""
    lines = ["模型路由表（按任务类型，非智能路由）："]
    for role in DEFAULT_ROUTES:
        actual = resolve_route(role)
        base = DEFAULT_ROUTES[role]
        overridden = actual.model != base.model
        mark = " [env 覆盖]" if overridden else ""
        lines.append(
            f"  {role:12s} -> {actual.model:36s}"
            f" 入 ¥{actual.input_price_per_1k}/千"
            f" 出 ¥{actual.output_price_per_1k}/千{mark}"
        )
    if EVAL_MODE:
        lines.append("  [EVAL_MODE] temperature 强制为 0.0")
    return "\n".join(lines)

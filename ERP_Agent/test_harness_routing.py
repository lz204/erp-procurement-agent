"""Harness 任务类型识别测试

重点验证：
1. 替代料场景不会误落到 analysis rubric（否则 alt_verify 校验被跳过）
2. 各类业务场景能正确路由
3. 平局时 priority 生效
"""
from __future__ import annotations

import sys

sys.path.insert(0, ".")

from langchain_core.messages import HumanMessage

from src.agent.harness import build_rubric, detect_task_type, load_harness_config

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(name: str, got, want) -> None:
    global PASS, FAIL
    if got == want:
        PASS += 1
    else:
        FAIL += 1
        FAILURES.append(f"{name}: got={got!r} want={want!r}")


def detect(text: str, cfg: dict) -> str:
    return detect_task_type([HumanMessage(content=text)], cfg)


def main() -> int:
    cfg = load_harness_config()

    print("配置加载检查")
    check("task_types 已加载", len(cfg.get("task_types", {})) >= 5, True)
    check("rubrics 已加载", len(cfg.get("rubrics", {})) >= 5, True)
    check("存在 alternative rubric", "alternative" in cfg.get("rubrics", {}), True)
    check("phases 4 个", len(cfg.get("phases", [])), 4)

    print("\n[1] 替代料场景（最关键：不能误判为 analysis）")
    alt_cases = [
        "GRM188R71C104KA01D 停产了有什么能顶上的",
        "分析一下这颗停产料有什么替代",
        "有没有替代料",
        "这个料 EOL 了怎么办",
        "缺料了，找个兼容料",
        "帮我做个国产替代方案",
        "这颗料 NRND，有没有 pin-to-pin 替换",
    ]
    for text in alt_cases:
        check(f"'{text}' -> alternative", detect(text, cfg), "alternative")

    print("\n[2] 订单场景")
    for text in ["帮我下单 100 个电阻", "创建采购订单", "修改订单数量"]:
        check(f"'{text}' -> order", detect(text, cfg), "order")

    print("\n[3] 库存场景")
    for text in ["查一下库存预警", "做个库存盘点", "哪些物料低于安全库存"]:
        check(f"'{text}' -> inventory", detect(text, cfg), "inventory")

    print("\n[4] 供应商场景")
    for text in ["对比几家供应商的交期", "查供应商信用评级", "哪些是授权代理"]:
        check(f"'{text}' -> supplier", detect(text, cfg), "supplier")

    print("\n[5] 分析场景（不含替代料关键词）")
    for text in ["统计一下采购趋势", "生成品类采购占比图表", "做个季度采购报表"]:
        check(f"'{text}' -> analysis", detect(text, cfg), "analysis")

    print("\n[6] 无关键词 -> default")
    check("'你好' -> default", detect("你好", cfg), "default")
    check("'今天天气不错' -> default", detect("今天天气不错", cfg), "default")

    print("\n[7] 平局决胜（priority）")
    # "替代" + "分析" 同时命中，alternative priority=10 < analysis=50
    check("替代+分析 -> alternative",
          detect("分析这颗料的替代方案", cfg), "alternative")
    # "订单" + "分析" 同时命中，order priority=20 < analysis=50
    check("订单+分析 -> order",
          detect("分析一下订单数据", cfg), "order")

    print("\n[8] rubric 内容校验")
    alt_rubric = build_rubric("alternative", cfg)
    check("alternative rubric 要求 alt_verify", "alt_verify" in alt_rubric, True)
    check("alternative rubric 要求只报 pass", "pass=true" in alt_rubric, True)
    check("alternative rubric 要求引用参数值", "参数值" in alt_rubric, True)
    check("alternative rubric 要求无解时说无解",
          "暂无可靠替代料" in alt_rubric, True)

    order_rubric = build_rubric("order", cfg)
    check("order rubric 检查 lifecycle", "lifecycle" in order_rubric, True)
    check("order rubric 禁止 EOL 下单", "EOL" in order_rubric, True)

    analysis_rubric = build_rubric("analysis", cfg)
    check("analysis rubric 禁用未实现图表类型", "禁用" in analysis_rubric, True)
    check("analysis rubric 点名 box_plot", "box_plot" in analysis_rubric, True)

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if FAILURES:
        print("\n失败详情:")
        for f in FAILURES:
            print(f"  [FAIL] {f}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

"""图表类型一致性测试

验证 CHART_TYPES 枚举与 CHART_SCRIPT 分支严格一致。

这是修复一个真实 bug 的回归测试：
原枚举列了 26 个名字，但 CHART_SCRIPT 只实现 16 个分支，
另外 10 个曾会静默落到 else 画成柱状图 —— 现在入口直接返回明确错误，
CHART_TYPES 只保留已实现的 16 种，UNIMPLEMENTED_TYPES 单列 10 种用于报错提示。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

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


def extract_implemented(script: str) -> set[str]:
    """从 CHART_SCRIPT 源码中提取实际处理的类型名。"""
    impl: set[str] = set()
    for m in re.finditer(r'chart_type (?:==|in) (\(?[^:]+?\)?)\s*:', script):
        expr = m.group(1)
        for t in re.findall(r'"([a-z_]+)"', expr):
            impl.add(t)
    return impl


def main() -> int:
    from src.agent.tools.chart_generator import (
        CHART_SCRIPT,
        CHART_TYPES,
        UNIMPLEMENTED_TYPES,
    )

    print("[1] 枚举与实现一致性")
    impl = extract_implemented(CHART_SCRIPT)
    print(f"    CHART_TYPES: {len(CHART_TYPES)} 个")
    print(f"    CHART_SCRIPT 实现: {len(impl)} 个")

    ok("枚举数 = 实现数", len(CHART_TYPES) == len(impl),
       f"{len(CHART_TYPES)} vs {len(impl)}")

    enum_set = set(CHART_TYPES)
    ok("枚举里每个类型都有实现分支",
       enum_set <= impl,
       f"缺实现: {enum_set - impl}")
    ok("实现分支都在枚举里",
       impl <= enum_set,
       f"缺枚举: {impl - enum_set}")

    print("\n[2] 未实现类型单列")
    ok("未实现类型 10 个", len(UNIMPLEMENTED_TYPES) == 10,
       str(len(UNIMPLEMENTED_TYPES)))
    ok("未实现类型不在枚举里",
       not (set(UNIMPLEMENTED_TYPES) & enum_set),
       str(set(UNIMPLEMENTED_TYPES) & enum_set))
    ok("枚举+未实现 = 原 26 种",
       len(CHART_TYPES) + len(UNIMPLEMENTED_TYPES) == 26,
       str(len(CHART_TYPES) + len(UNIMPLEMENTED_TYPES)))

    print("\n[3] 未实现类型调用时明确报错")
    from src.agent.tools.chart_generator import generate_chart

    # generate_chart 是 @tool 装饰的 StructuredTool，取底层函数
    fn = getattr(generate_chart, "func", generate_chart)

    for bad in ("box_plot", "sankey", "gauge"):
        r = fn(chart_type=bad, data='[{"label":"a","value":1}]', title="t")
        ok(f"{bad} 报错且提示未实现",
           isinstance(r, str) and "尚未实现" in r, r[:80])

    # 完全未知的类型
    r = fn(chart_type="not_a_type", data='[{"label":"a","value":1}]', title="t")
    ok("未知类型报不支持",
       isinstance(r, str) and "不支持" in r, r[:80])

    print("\n[4] 已实现类型能通过参数校验")
    for good in CHART_TYPES:
        r = fn(chart_type=good, data='[{"label":"a","value":1}]', title="t")
        # 沙箱不可用时会返回"沙箱不可用"，但不应是"不支持"或"未实现"
        ok(f"{good} 通过类型校验",
           "不支持" not in str(r) and "尚未实现" not in str(r),
           str(r)[:60])

    print("\n[5] 文档一致性")
    doc = Path("src/agent/tools/chart_generator.py").read_text(encoding="utf-8")
    ok("docstring 说明 16 种", "16 种图表类型" in doc, "")
    ok("不再宣称 26 种", "支持26种" not in doc and "（支持26种类型）" not in doc)

    skill = Path("src/skills/procurement/chart_params.md")
    if skill.exists():
        text = skill.read_text(encoding="utf-8")
        ok("skill 文档标注 16 种", "16 种" in text or "16种" in text)
        ok("skill 文档用 grouped_bar",
           "grouped_bar" in text and "bar_grouped" not in text)

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if ISSUES:
        print("\n失败详情:")
        for i in ISSUES[:20]:
            print(f"  [FAIL] {i}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

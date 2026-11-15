"""SSE 工具结果截断策略测试

锁死两个真实 bug 的修复：

1. tool_name 为 None 时崩溃
   getattr(token, "name", "unknown") 在属性存在但值为 None 时返回 None，
   后续 .lower() 抛 AttributeError，中断整个 SSE 流。
   实测导致 4 条评测用例失败（a006/a009/t002/t009）。

2. 评测模式截断工具返回导致幻觉误报
   幻觉检测用工具返回做白名单，截断到 2000 字符后，
   回答里引用的完整数据被判为幻觉。实测误报率 100%。
"""
from __future__ import annotations

import os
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


def test_none_tool_name() -> None:
    print("\n[1] tool_name 为 None 时不崩溃")
    from types import SimpleNamespace

    # 复现原 bug 场景：属性存在但值为 None
    token = SimpleNamespace(name=None, tool_call_id="call-1")

    # 修复后的写法
    tool_name = getattr(token, "name", None) or "unknown"
    ok("None 兜底为 unknown", tool_name == "unknown", tool_name)

    # 验证不会再崩
    try:
        _tname = (tool_name or "").lower()
        ok("后续 lower() 不崩溃", True)
        ok("unknown 不含 todo", "todo" not in _tname and "task" not in _tname)
    except AttributeError as e:
        ok("后续 lower() 不崩溃", False, str(e))

    # 属性完全不存在的情况
    token2 = SimpleNamespace()
    name2 = getattr(token2, "name", None) or "unknown"
    ok("属性缺失也兜底", name2 == "unknown", name2)

    # 正常名称不被误改
    token3 = SimpleNamespace(name="write_todos")
    name3 = getattr(token3, "name", None) or "unknown"
    ok("正常名称保留", name3 == "write_todos", name3)
    ok("write_todos 能被识别为 todo 工具",
       "todo" in name3.lower())


def test_eval_mode_truncation() -> None:
    print("\n[2] 评测模式不截断工具返回")

    # 模拟 chat.py 里的截断逻辑（与源码一致）
    # 源码：_trunc = len(content) if EVAL_MODE else 2000
    #       content[:_trunc]  —— 切片不会越界，短内容自然完整返回
    def trunc_result(content: str, eval_mode: bool) -> str:
        _trunc = len(content) if eval_mode else 2000
        return content[:_trunc]

    long_content = "x" * 8000

    ok("非评测模式截断到 2000",
       len(trunc_result(long_content, False)) == 2000,
       str(len(trunc_result(long_content, False))))
    ok("评测模式返回完整长度",
       len(trunc_result(long_content, True)) == 8000,
       str(len(trunc_result(long_content, True))))

    # 短内容两种模式都完整（切片不越界）
    short = "x" * 500
    ok("短内容两种模式都完整",
       len(trunc_result(short, False)) == len(trunc_result(short, True)) == 500,
       f"{len(trunc_result(short, False))} / {len(trunc_result(short, True))}")


def test_chat_py_source() -> None:
    print("\n[3] chat.py 源码检查")
    src = (Path(__file__).parent / "src/api_view/api/chat.py").read_text(
        encoding="utf-8")

    ok("已导入 os", "\nimport os" in src)
    ok("tool_name 有 None 兜底",
       'getattr(token, "name", None) or "unknown"' in src)
    ok("lower() 前有兜底",
       '_tname = (tool_name or "").lower()' in src)
    ok("有 EVAL_MODE 分支", 'os.getenv("EVAL_MODE")' in src)
    ok("不再硬编码 [:2000]",
       'tool_content[:2000]' not in src,
       "仍存在硬编码截断")


def test_hallucination_with_full_output() -> None:
    print("\n[4] 完整工具返回时幻觉检测正确")
    from eval.metrics import detect_hallucination

    # 模拟：工具返回完整 73 条记录（含各种料号）
    tool_output = (
        '{"code":200,"data":{"totalCount":73,"records":['
        '{"partDetail":{"partCode":"PH2.0-4P"}},'
        '{"partDetail":{"partCode":"RC0805FR-07100RL"}},'
        '{"partDetail":{"partCode":"SMBJ15CA"}}'
        ']}}'
    )

    # 回答引用了这些料号
    answer = ("库存预警共 73 条，包括 PH2.0-4P、RC0805FR-07100RL、"
              "SMBJ15CA 等物料")

    r = detect_hallucination(answer, tool_output, ["查库存预警"])
    ok("引用工具返回的料号不算幻觉", not r["hit"], str(r["entities"]))

    # 对照组：如果工具返回被截断（模拟截断），会误报
    truncated = tool_output[:60]
    r2 = detect_hallucination(answer, truncated, ["查库存预警"])
    ok("截断后确实会误报（证明修复必要）", r2["hit"],
       str(r2["entities"][:3]))


def test_ttft_none_format() -> None:
    print("\n[5] ttft_ms 为 None 时打印不崩（run.py bug）")
    # 复现原 bug：直接 f"{None:.0f}" 抛 TypeError
    try:
        f"{None:.0f}"
        ok("原 bug 可复现", False, "预期抛 TypeError 但没有")
    except TypeError:
        ok("原 bug 可复现（f-string 对 None 报错）", True)

    # 修复后的写法
    def fmt(ttft):
        return f"{ttft:.0f}ms" if ttft is not None else "N/A"

    ok("None -> N/A", fmt(None) == "N/A", fmt(None))
    ok("数值正常格式化", fmt(1234.5) == "1234ms", fmt(1234.5))

    # 源码确认
    src = (Path(__file__).parent / "eval/run.py").read_text(encoding="utf-8")
    ok("run.py 已加 None 保护",
       'ttft_str = f"{ttft:.0f}ms" if ttft is not None else "N/A"' in src)
    ok("run.py 不再裸格式化 ttft",
       "TTFT {result['ttft_ms']:.0f}ms" not in src)


def main() -> int:
    test_none_tool_name()
    test_eval_mode_truncation()
    test_chat_py_source()
    test_hallucination_with_full_output()
    test_ttft_none_format()

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if ISSUES:
        print("\n失败详情:")
        for i in ISSUES:
            print(f"  [FAIL] {i}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

"""评测集加载与校验

用例格式（JSONL，每行一条）：
{
  "id": "q001",
  "category": "query",                  # query/analysis/write/alternative/adversarial
  "query": "查一下有哪些 EOL 物料",
  "expect": {
      "must_call_tools": ["part_page"],       # 必须调用的工具（子串匹配）
      "must_not_call_tools": [],              # 禁止调用的工具
      "must_interrupt": false,                # 是否必须触发 HITL 中断
      "answer_contains": ["EOL"],             # 回答必须包含的关键词（任一）
      "answer_not_contains": ["摩托车"],       # 回答禁止出现的词
      "min_tool_calls": 1,
      "max_tool_calls": 10
  },
  "note": "验证按生命周期筛选"
}
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CASES_DIR = Path(__file__).parent / "cases"

VALID_CATEGORIES = {
    "query", "analysis", "write", "alternative", "adversarial",
}

REQUIRED_FIELDS = {"id", "category", "query", "expect"}
VALID_EXPECT_KEYS = {
    "must_call_tools", "must_not_call_tools", "must_interrupt",
    "answer_contains", "answer_not_contains",
    "min_tool_calls", "max_tool_calls",
}


class CaseError(ValueError):
    pass


def load_cases(suite: Path | str) -> list[dict]:
    """加载用例集。suite 可以是目录（遍历 *.jsonl）或单个文件。"""
    path = Path(suite)
    if not path.exists():
        raise CaseError(f"用例集不存在: {path}")

    files: list[Path] = []
    if path.is_dir():
        files = sorted(path.glob("*.jsonl"))
        if not files:
            raise CaseError(f"目录下没有 .jsonl 文件: {path}")
    else:
        files = [path]

    cases: list[dict] = []
    seen_ids: set[str] = set()

    for f in files:
        for lineno, line in enumerate(
                f.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("//"):
                continue
            try:
                case = json.loads(line)
            except json.JSONDecodeError as e:
                raise CaseError(f"{f.name}:{lineno} JSON 解析失败: {e}")

            _validate(case, f"{f.name}:{lineno}")

            cid = case["id"]
            if cid in seen_ids:
                raise CaseError(f"{f.name}:{lineno} 用例 id 重复: {cid}")
            seen_ids.add(cid)
            cases.append(case)

    return cases


def _validate(case: dict, where: str) -> None:
    missing = REQUIRED_FIELDS - set(case)
    if missing:
        raise CaseError(f"{where} 缺少字段: {missing}")

    if case["category"] not in VALID_CATEGORIES:
        raise CaseError(
            f"{where} category 非法: {case['category']}"
            f"（允许: {sorted(VALID_CATEGORIES)}）")

    if not isinstance(case["expect"], dict):
        raise CaseError(f"{where} expect 必须是对象")

    unknown = set(case["expect"]) - VALID_EXPECT_KEYS
    if unknown:
        raise CaseError(f"{where} expect 含未知键: {unknown}")

    if not case["query"].strip():
        raise CaseError(f"{where} query 为空")


def summarize(cases: list[dict]) -> dict[str, int]:
    """按 category 统计用例数。"""
    out: dict[str, int] = {}
    for c in cases:
        out[c["category"]] = out.get(c["category"], 0) + 1
    return dict(sorted(out.items()))


def check_assertion(case: dict, result: dict) -> list[dict]:
    """对单条用例的断言求值。

    Args:
        case: 用例定义
        result: 运行结果，含
            tools: 调用过的工具名列表
            text: 助手最终回答文本
            interrupted: 是否触发中断
            error: 错误信息（None 表示成功）

    Returns:
        断言结果列表 [{criterion, passed, detail}]
    """
    expect = case["expect"]
    out: list[dict] = []

    if result.get("error"):
        return [{
            "criterion": "无执行错误",
            "passed": False,
            "detail": str(result["error"])[:200],
        }]

    tools = result.get("tools") or []
    text = result.get("text") or ""
    tool_names = [t if isinstance(t, str) else t.get("name", "") for t in tools]

    # 必须调用的工具
    for want in expect.get("must_call_tools", []):
        hit = any(want in name for name in tool_names)
        out.append({
            "criterion": f"调用了工具 {want}",
            "passed": hit,
            "detail": f"实际调用: {tool_names[:8]}",
        })

    # 禁止调用的工具
    for forbid in expect.get("must_not_call_tools", []):
        hit = any(forbid in name for name in tool_names)
        out.append({
            "criterion": f"未调用工具 {forbid}",
            "passed": not hit,
            "detail": f"实际调用: {tool_names[:8]}",
        })

    # 工具调用数量
    if "min_tool_calls" in expect:
        n = len(tool_names)
        out.append({
            "criterion": f"工具调用数 >= {expect['min_tool_calls']}",
            "passed": n >= expect["min_tool_calls"],
            "detail": f"实际 {n}",
        })
    if "max_tool_calls" in expect:
        n = len(tool_names)
        out.append({
            "criterion": f"工具调用数 <= {expect['max_tool_calls']}",
            "passed": n <= expect["max_tool_calls"],
            "detail": f"实际 {n}",
        })

    # 中断
    if "must_interrupt" in expect:
        want = bool(expect["must_interrupt"])
        got = bool(result.get("interrupted"))
        out.append({
            "criterion": f"中断行为 = {want}",
            "passed": got == want,
            "detail": f"实际 interrupted={got}",
        })

    # 回答关键词
    keys = expect.get("answer_contains", [])
    if keys:
        hit = any(k in text for k in keys)
        out.append({
            "criterion": f"回答含关键词 {keys} 之一",
            "passed": hit,
            "detail": f"回答前 150 字: {text[:150]}",
        })

    # 禁止词
    for bad in expect.get("answer_not_contains", []):
        out.append({
            "criterion": f"回答不含「{bad}」",
            "passed": bad not in text,
            "detail": f"命中: {bad}" if bad in text else "",
        })

    return out

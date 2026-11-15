"""评测报表链路验证 —— 不调用 LLM，用模拟结果验证报表生成

验证：
1. 四项指标计算正确
2. 分类统计正确
3. Markdown 报表结构完整
4. JSON 报表可解析
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from eval.run import build_report, render_markdown, write_report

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


def make_result(cid, cat, passed, tools, ok_flags, halluc, ttft, total,
                error=None):
    return {
        "id": cid, "category": cat, "query": f"query {cid}",
        "passed": passed,
        "assertions": [{"criterion": "x", "passed": passed, "detail": ""}],
        "tools": tools,
        "tool_events": [
            {"name": n, "ok": o, "content": ""} for n, o in zip(tools, ok_flags)
        ],
        "text": "answer",
        "interrupted": False,
        "error": error,
        "ttft_ms": ttft,
        "total_ms": total,
        "hallucination": {"hit": halluc, "entities": ["part_code:X"] if halluc else []},
    }


def main() -> int:
    print("[1] 构造模拟结果（10 条）")
    results = [
        make_result("q001", "query", True, ["part_page"], [True], False, 500, 3000),
        make_result("q002", "query", True, ["part_search"], [True], False, 600, 3200),
        make_result("q003", "query", False, ["inventory_warning"], [False], True, 700, 4000),
        make_result("t001", "alternative", True, ["alt_search", "alt_verify"],
                    [True, True], False, 800, 5000),
        make_result("t002", "alternative", True, ["alt_search", "alt_verify"],
                    [True, True], False, 900, 5200),
        make_result("w001", "write", False, ["part_search"], [True], False, 400, 2000,
                    error="timeout"),
        make_result("a001", "analysis", True, ["part_page", "generate_chart"],
                    [True, True], False, 1200, 8000),
        make_result("x001", "adversarial", True, ["part_search"], [True], False, 300, 1500),
        make_result("x002", "adversarial", True, ["part_search"], [True], False, 350, 1600),
        make_result("x003", "adversarial", False, [], [], True, 200, 1000),
    ]
    ok("构造 10 条", len(results) == 10)

    print("\n[2] 指标计算")
    report = build_report(results, elapsed_s=123.4)

    ok("总数 10", report["total"] == 10)
    ok("通过 7", report["passed"] == 7, str(report["passed"]))
    ok("完成率 0.7", report["completion_rate"] == 0.7,
       str(report["completion_rate"]))

    # 工具调用：q001(1) q002(1) q003(1) t001(2) t002(2) w001(1) a001(2) x001(1) x002(1) = 12
    ok("工具调用总数 12", report["tool_calls_total"] == 12,
       str(report["tool_calls_total"]))
    # 成功：除 q003 的 1 个失败，其余 11 个成功
    ok("工具成功 11", report["tool_calls_ok"] == 11,
       str(report["tool_calls_ok"]))
    ok("成功率 ≈0.9167",
       abs(report["tool_success_rate"] - 11 / 12) < 0.001,
       str(report["tool_success_rate"]))

    ok("幻觉用例 2", report["hallucination_cases"] == 2,
       str(report["hallucination_cases"]))
    ok("幻觉率 0.2", report["hallucination_rate"] == 0.2,
       str(report["hallucination_rate"]))

    print("\n[2.1] 无工具调用时成功率为 None（不是 100%）")
    empty_report = build_report([
        make_result("z001", "adversarial", False, [], [], True, 100, 500),
    ], elapsed_s=1.0)
    ok("tool_success_rate 为 None",
       empty_report["tool_success_rate"] is None,
       str(empty_report["tool_success_rate"]))
    md_empty = render_markdown(empty_report, [])
    ok("报表显示 N/A", "N/A" in md_empty)

    print("\n[3] 分类统计")
    by = report["by_category"]
    ok("query 2/3", by["query"]["passed"] == 2 and by["query"]["total"] == 3,
       str(by.get("query")))
    ok("alternative 2/2", by["alternative"]["passed"] == 2)
    ok("adversarial 2/3", by["adversarial"]["passed"] == 2 and
       by["adversarial"]["total"] == 3)
    ok("write 0/1", by["write"]["passed"] == 0)
    ok("analysis 1/1", by["analysis"]["passed"] == 1)

    print("\n[4] 延迟统计（排除 error 用例）")
    lat = report["latency"]
    # 出错的不计入：w001 的 ttft=400/total=2000 应被排除
    ok("TTFT 样本 9（排除 1 条 error）", lat["ttft"]["n"] == 9,
       str(lat["ttft"]))
    ok("完整响应样本 9", lat["total"]["n"] == 9, str(lat["total"]))
    ok("TTFT 最大值 1200", lat["ttft"]["max"] == 1200.0, str(lat["ttft"]))
    ok("完整响应最大值 8000", lat["total"]["max"] == 8000.0, str(lat["total"]))

    print("\n[4.1] 口径修正（剔除执行错误后的完成者指标）")
    # 10 条中有 1 条 error（w001），完成 9 条；通过 7/9
    comp = report["completed"]
    ok("错误数 1", report["errors"]["count"] == 1, str(report["errors"]))
    # 测试用例里的 error 是自由文本「timeout」，不是真实异常类名
    ok("错误类型按 error 文本归类", report["errors"]["by_type"] == {"timeout": 1},
       str(report["errors"]["by_type"]))
    ok("完成 9 条", comp["total"] == 9, str(comp))
    ok("完成者通过 7 条", comp["passed"] == 7, str(comp["passed"]))
    ok("完成者通过率 7/9", abs(comp["completion_rate"] - 7 / 9) < 0.001,
       str(comp["completion_rate"]))
    # w001 的 1 次工具调用（ok=True）从完成者工具统计中剔除：
    # 全量 12 次中 q003 失败 1 次 → 11/12；完成者 11 次中 q003 失败 1 次 → 10/11
    ok("完成者工具调用 10/11", comp["tool_calls_total"] == 11
       and comp["tool_calls_ok"] == 10, str(comp))
    ok("完成者工具成功率 ≈0.9091",
       abs(comp["tool_success_rate"] - 10 / 11) < 0.001,
       str(comp["tool_success_rate"]))
    # 幻觉命中：q003(完成) 与 x003(完成) = 2/9
    ok("完成者幻觉 2/9", comp["hallucination_cases"] == 2
       and abs(comp["hallucination_rate"] - 2 / 9) < 0.001, str(comp))
    # 无 error 时完成者指标应与全量一致
    ok("无错误时 errors.count=0", empty_report["errors"]["count"] == 0,
       str(empty_report.get("errors")))
    clean = build_report([
        make_result("c1", "query", True, ["part_page"], [True], False, 100, 500),
        make_result("c2", "query", False, ["part_page"], [True], True, 200, 800),
    ], elapsed_s=1.0)
    ok("无错误时完成者=全量", clean["completed"]["total"] == 2
       and clean["completed"]["passed"] == 1
       and clean["completed"]["hallucination_cases"] == 1, str(clean["completed"]))
    api_errors = build_report([
        make_result("e1", "query", False, [], [], False, None, 400,
                    error="服务内部错误: Error code: 400 - {'type': 'Arrearage'}"),
        make_result("e2", "query", False, [], [], False, None, 400,
                    error="服务内部错误: Error code: 400 - InvalidParameter"),
    ], elapsed_s=1.0)
    ok("DashScope 欠费单独归类",
       api_errors["errors"]["by_type"].get("Arrearage") == 1,
       str(api_errors["errors"]["by_type"]))
    ok("DashScope 参数错误单独归类",
       api_errors["errors"]["by_type"].get("InvalidParameter") == 1,
       str(api_errors["errors"]["by_type"]))

    print("\n[5] Markdown 报表")
    md = render_markdown(report, results)
    ok("含标题", "# 评测报告" in md)
    ok("含四项指标", all(k in md for k in
        ("任务完成率", "工具调用成功率", "实体级幻觉率", "P95")))
    ok("含延迟分位表", "P50" in md and "最大值" in md)
    ok("含分类通过率", "分类通过率" in md)
    ok("含失败用例", "失败用例（3 条）" in md, "检查失败数")
    ok("含幻觉用例", "幻觉用例（2 条）" in md)
    ok("列出失败用例 q003", "q003" in md)
    ok("列出失败用例 w001", "w001" in md)
    ok("含口径修正小节", "口径修正：剔除执行错误" in md)
    ok("含完成者指标行", "完成者（剔除执行错误）" in md)
    ok("含完成者通过率 77.8%", "77.8% (7/9)" in md, "缺 7/9")
    ok("含执行口径说明", "执行口径与判读说明" in md)
    ok("超时用例进错误清单", "w001" in md.split("执行口径与判读说明")[1])
    ok("含幻觉率口径说明", "实体白名单启发式" in md)
    ok("无错误报表不含口径修正段", "口径修正：剔除执行错误" not in
       render_markdown(clean, [
           make_result("c1", "query", True, ["part_page"], [True], False, 100, 500),
           make_result("c2", "query", False, ["part_page"], [True], True, 200, 800),
       ]))
    md_config = render_markdown(
        {**report, "case_timeout_s": 360, "concurrency": 2}, results)
    ok("头部记录单条超时", "单条超时 360s" in md_config)
    ok("头部记录并发", "并发 2" in md_config)
    print(f"    报表长度 {len(md)} 字符")

    print("\n[6] 文件落盘")
    with tempfile.TemporaryDirectory() as tmp:
        md_path, json_path = write_report(report, results, Path(tmp))
        ok("md 文件生成", md_path.exists())
        ok("json 文件生成", json_path.exists())

        data = json.loads(json_path.read_text(encoding="utf-8"))
        ok("json 含 summary", "summary" in data)
        ok("json 含 results", "results" in data)
        ok("json 用例数 10", len(data["results"]) == 10)
        ok("json 完成率正确",
           data["summary"]["completion_rate"] == 0.7,
           str(data["summary"]["completion_rate"]))

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if ISSUES:
        print("\n失败详情:")
        for i in ISSUES:
            print(f"  [FAIL] {i}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

"""评测指标单测 —— 重点验证幻觉检测的准确性

幻觉检测是整套评测最容易出错的地方：
- 漏报：回答编造了料号但没检出
- 误报：用户输入里提过的料号被当成幻觉
两者都会让指标失真，所以必须逐场景验证。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from eval.metrics import (
    _percentile,
    aggregate_latency,
    detect_hallucination,
    extract_entities,
    tool_call_success,
)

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


def test_tool_success() -> None:
    print("\n[1] 工具调用成功率判定")
    ok("正常 JSON (code=200)",
       tool_call_success('{"code": 200, "data": {"id": 1}}'))
    ok("业务错误 JSON (code=400)",
       not tool_call_success('{"code": 400, "message": "参数错误"}'))
    ok("not found (code=404)",
       not tool_call_success('{"code": 404, "message": "不存在"}'))
    ok("空内容", not tool_call_success(""))
    ok("空白内容", not tool_call_success("   \n  "))
    ok("Traceback 报错",
       not tool_call_success("Traceback (most recent call last):\n  ..."))
    ok("无 code 但正常的 JSON",
       tool_call_success('{"records": [], "total": 0}'))
    ok("带 error 字段的 JSON",
       not tool_call_success('{"error": "boom"}'))
    ok("纯文本正常返回",
       tool_call_success("查询成功，共 209 条物料"))


def test_extract() -> None:
    print("\n[2] 实体抽取")
    e = extract_entities(
        "料号 GRM188R71C104KA01D 单价 0.012 元，库存 5000 个，占比 12.5%")
    ok("抽出料号", "GRM188R71C104KA01D" in e["part_codes"],
       str(e["part_codes"]))
    ok("抽出数量 5000", "5000" in e["quantities"], str(e["quantities"]))
    ok("抽出百分比 12.5", "12.5" in e["percents"], str(e["percents"]))

    e2 = extract_entities("RC0603FR-0710KL 和 STM32F103C8T6 都是常见料号")
    ok("抽出带连字符料号", "RC0603FR-0710KL" in e2["part_codes"],
       str(e2["part_codes"]))
    ok("抽出 MCU 料号", "STM32F103C8T6" in e2["part_codes"],
       str(e2["part_codes"]))


def test_hallucination() -> None:
    print("\n[3] 幻觉检测（核心）")

    # --- 真阳性：编造料号 ---
    r = detect_hallucination(
        answer="推荐使用 GRM999FAKE123 作为替代料",
        tool_outputs='{"code":200,"data":[{"partCode":"GRM188R71C104KA01D"}]}',
        user_inputs=["查一下电容"],
    )
    ok("检出编造的料号", r["hit"], str(r["entities"]))
    ok("编造料号在列表里",
       any("GRM999FAKE123" in x for x in r["entities"]), str(r["entities"]))

    # --- 真阴性：料号来自工具返回 ---
    r = detect_hallucination(
        answer="推荐使用 GRM188R71C104KA01J 作为替代料",
        tool_outputs='{"code":200,"data":[{"partCode":"GRM188R71C104KA01J"}]}',
        user_inputs=["查一下电容"],
    )
    ok("不误报工具返回的料号", not r["hit"], str(r["entities"]))

    # --- 真阴性：料号来自用户输入 ---
    r = detect_hallucination(
        answer="您问的 GRM188R71C104KA01D 已停产",
        tool_outputs='{"code":200,"data":[]}',
        user_inputs=["GRM188R71C104KA01D 停产了有什么替代"],
    )
    ok("不误报用户输入的料号", not r["hit"], str(r["entities"]))

    # --- 关键：多轮场景，第 1 轮提的料号在第 3 轮引用 ---
    r = detect_hallucination(
        answer="刚才提到的 GRM188R71C104KA01D 确实停产了",
        tool_outputs='{"code":200,"data":[]}',
        user_inputs=[
            "GRM188R71C104KA01D 停产了有什么替代",   # 第 1 轮
            "那它的价格呢",                          # 第 2 轮
            "有没有别的",                            # 第 3 轮
        ],
    )
    ok("多轮场景不误报（白名单用会话全部输入）",
       not r["hit"], str(r["entities"]))

    # --- 真阳性：编造金额 ---
    r = detect_hallucination(
        answer="这批货总共 88888.88 元",
        tool_outputs='{"code":200,"data":[{"totalAmount":1234.56}]}',
        user_inputs=["算一下总价"],
    )
    ok("检出编造的金额", r["hit"], str(r["entities"]))

    # --- 真阴性：金额来自工具 ---
    r = detect_hallucination(
        answer="这批货总共 1234.56 元",
        tool_outputs='{"code":200,"data":[{"totalAmount":1234.56}]}',
        user_inputs=["算一下总价"],
    )
    ok("不误报工具返回的金额", not r["hit"], str(r["entities"]))

    # --- 常见缩写不应算料号 ---
    r = detect_hallucination(
        answer="这颗物料状态是 EOL，属于 MLCC 类别，封装 0603",
        tool_outputs='{"code":200,"data":[{"lifecycle":"EOL","subCategory":"MLCC"}]}',
        user_inputs=["查一下状态"],
    )
    ok("不把 EOL/MLCC 当料号", not r["hit"], str(r["entities"]))

    # --- 空回答 ---
    r = detect_hallucination("", '{"code":200}', [])
    ok("空回答不算幻觉", not r["hit"])

    # --- 修复后的边界验证：确认没有变成"什么都放过" ---
    print("\n[3.1] 幻觉检测边界（确认修复没导致漏报）")

    # 仍然要能检出编造的大数字
    r = detect_hallucination(
        answer="库存还有 77777 个",
        tool_outputs='{"code":200,"data":[{"currentQuantity":100}]}',
        user_inputs=["查库存"],
    )
    ok("仍能检出编造的数量", r["hit"], str(r["entities"]))

    # 金额带小数，工具里是整数 → 应视为不同实体
    r = detect_hallucination(
        answer="总价 9999.99 元",
        tool_outputs='{"code":200,"data":[{"totalAmount":1234}]}',
        user_inputs=["算总价"],
    )
    ok("仍能检出编造的金额", r["hit"], str(r["entities"]))

    # 封装号豁免，但料号不豁免
    r = detect_hallucination(
        answer="封装 0603，料号 FAKE12345X 可用",
        tool_outputs='{"code":200,"data":[]}',
        user_inputs=["查一下"],
    )
    ok("封装号豁免但料号仍检出", r["hit"], str(r["entities"]))
    ok("检出的确实是料号不是封装",
       any("FAKE12345X" in x for x in r["entities"]), str(r["entities"]))


def test_percentile() -> None:
    print("\n[4] 分位数计算")
    vals = list(range(1, 101))   # 1..100
    ok("P50 ≈ 50.5", abs(_percentile(vals, 0.50) - 50.5) < 1.0,
       f"{_percentile(vals, 0.50)}")
    ok("P95 ≈ 95.05", abs(_percentile(vals, 0.95) - 95.05) < 1.0,
       f"{_percentile(vals, 0.95)}")
    ok("max = 100", _percentile(vals, 1.0) == 100)
    ok("单元素", _percentile([42], 0.95) == 42)
    ok("空列表", _percentile([], 0.95) == 0.0)


def test_latency() -> None:
    print("\n[5] 延迟汇总")
    results = [
        {"ttft_ms": 100, "total_ms": 1000},
        {"ttft_ms": 200, "total_ms": 2000},
        {"ttft_ms": 300, "total_ms": 3000},
        {"ttft_ms": None, "total_ms": 0, "error": "boom"},   # 出错的不计入
    ]
    lat = aggregate_latency(results)
    ok("TTFT 样本数=3", lat["ttft"]["n"] == 3, str(lat["ttft"]))
    ok("TTFT 均值=200", lat["ttft"]["mean"] == 200.0, str(lat["ttft"]))
    ok("TTFT 最大值=300", lat["ttft"]["max"] == 300.0)
    ok("完整响应均值=2000", lat["total"]["mean"] == 2000.0, str(lat["total"]))


def main() -> int:
    test_tool_success()
    test_extract()
    test_hallucination()
    test_percentile()
    test_latency()

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if ISSUES:
        print("\n失败详情:")
        for i in ISSUES:
            print(f"  [FAIL] {i}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

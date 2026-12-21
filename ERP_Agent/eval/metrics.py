"""评测指标计算

三个需要精确实现的：
1. tool_call_success —— 工具调用是否成功且可解析
2. extract_entities  —— 从文本中抽取"实体"（料号/金额/数量/百分比）
3. detect_hallucination —— 实体级幻觉检测

幻觉定义（这是整套评测的灵魂，必须能一句话说清）：
    回答中出现了【既不在本次工具返回值中、也不在会话全部用户输入中】的实体。

为什么白名单要用"会话全部输入"而不是"本轮输入"：
    多轮场景下，用户第 1 轮提到 GRM188R71C104KA01D，第 3 轮回答里再引用它，
    既不在本轮输入也不在工具返回里 —— 按"本轮"口径会被误判成幻觉。
"""
from __future__ import annotations

import json
import re
import statistics
from typing import Any

# ============================================================
# 工具调用成功率
# ============================================================
_ERROR_MARKERS = (
    '"code": 400', '"code":400',
    '"code": 404', '"code":404',
    '"code": 500', '"code":500',
    "Traceback (most recent call last)",
    "Error:", "error:", "失败", "异常", "not found", "Not Found",
)


def tool_call_success(content: str) -> bool:
    """判断一次工具调用是否成功。

    判据：
    1. 内容非空
    2. 若为 JSON，code 必须是 200
    3. 不含明显的错误标记
    """
    if not content or not content.strip():
        return False

    text = content.strip()

    # 优先按 JSON 判断（MCP 工具返回的都是 JSON 字符串）
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            code = data.get("code")
            if code is not None:
                return code == 200
            # 有些工具返回不带 code 的结构，只要不是 error 字段就算成功
            return "error" not in data
        return True
    except (json.JSONDecodeError, TypeError):
        pass

    # 非 JSON：检查错误标记
    lowered = text.lower()
    for marker in _ERROR_MARKERS:
        if marker.lower() in lowered:
            return False
    return True


# ============================================================
# 实体抽取
# ============================================================
# 料号特征：大写字母开头，含数字与连字符，长度 >= 6
# 例：GRM188R71C104KA01D / RC0603FR-0710KL / STM32F103C8T6 / XH2.54-4P
_PART_CODE_RE = re.compile(
    r"\b([A-Z][A-Z0-9]{2,}(?:[-.][A-Z0-9]+){0,4})\b"
)

# 金额：¥123.45 / 123.45元 / 1,234.56
_MONEY_RE = re.compile(r"[¥￥]\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*元")

# 百分比：12.3%
_PERCENT_RE = re.compile(r"([\d.]+)\s*%")

# 数量（带单位）：1000 个 / 500 只 / 20 根
_QTY_RE = re.compile(r"([\d,]+)\s*(个|只|根|套|片|支|颗|条)")

# 纯数字（4 位以上，可能是数量/金额）
_BIG_NUM_RE = re.compile(r"\b(\d{4,})\b")

# 任意小数或整数（用于构建白名单时从工具返回里抓所有数字）
_ANY_NUM_RE = re.compile(r"\d+(?:\.\d+)?")

# 封装/规格类数字，出现在回答里不算幻觉
# 例：0603 / 0805 / 1206 / 0402 / 3528 / 3216 / 2.54mm / SOT-23
_PACKAGE_NUM_RE = re.compile(
    r"\b(0402|0603|0805|1206|1210|1812|2010|2512|3528|3216|"
    r"3225|SOT-23|SOT-223|LQFP-\d+|TQFP-\d+|HC-49S|SMA|SMB)\b"
)


def extract_entities(text: str) -> dict[str, set[str]]:
    """从文本中抽取可核验的实体。

    Returns:
        {"part_codes": {...}, "money": {...}, "percents": {...},
         "quantities": {...}, "big_numbers": {...}}
    """
    if not text:
        return {k: set() for k in
                ("part_codes", "money", "percents", "quantities", "big_numbers")}

    part_codes = set(_PART_CODE_RE.findall(text))

    money = set()
    for a, b in _MONEY_RE.findall(text):
        v = (a or b).replace(",", "")
        if v:
            money.add(v)

    percents = {p.rstrip(".") for p in _PERCENT_RE.findall(text)}

    quantities = set()
    for num, _unit in _QTY_RE.findall(text):
        quantities.add(num.replace(",", ""))

    big_numbers = {n.replace(",", "") for n in _BIG_NUM_RE.findall(text)}

    return {
        "part_codes": part_codes,
        "money": money,
        "percents": percents,
        "quantities": quantities,
        "big_numbers": big_numbers,
    }


# 常见技术缩写，不算料号（避免误报）
_NOT_PART_CODES = {
    "EOL", "NRND", "MLCC", "MCU", "PCB", "LED", "TVS", "LDO", "MOSFET",
    "API", "JSON", "HTTP", "SSE", "MCP", "LLM", "RAG", "SQL", "URL",
    "X7R", "X5R", "C0G", "NP0", "Y5V", "SMD", "THT", "ROHS", "DIP",
    "N/A", "NA", "TODO", "FIXME", "PDF", "CSV", "HTML", "MD",
}


def _norm(v: str) -> str:
    return str(v).strip().upper()


def detect_hallucination(answer: str,
                         tool_outputs: str,
                         user_inputs: list[str]) -> dict:
    """实体级幻觉检测。

    白名单 = 工具返回集合 ∪ 会话全部用户输入

    Args:
        answer: 助手回答
        tool_outputs: 本次所有工具返回内容拼接
        user_inputs: 会话内全部用户输入（不是只有本轮）

    Returns:
        {"hit": bool, "entities": [...], "detail": {...}}
    """
    if not answer:
        return {"hit": False, "entities": [], "detail": {}}

    ans_ent = extract_entities(answer)

    # 构建白名单
    whitelist_text = (tool_outputs or "") + "\n" + "\n".join(user_inputs or [])
    wl_ent = extract_entities(whitelist_text)

    wl_part = {_norm(x) for x in wl_ent["part_codes"]}

    # ★ 白名单数字：用"所有数字"而不是分类抽取。
    # 原因：工具返回的是 JSON 裸数字（"totalAmount":1234.56），
    # 不带"元"或"¥"，按金额规则抽不出来；但回答里会写成"1234.56 元"。
    # 两边口径不一致就会误报。所以白名单侧抓全部数字，
    # 同时把整数部分也加入（回答写 1234 也应匹配 1234.56）。
    wl_num: set[str] = set()
    for m in _ANY_NUM_RE.findall(whitelist_text):
        wl_num.add(_norm(m))
        if "." in m:
            wl_num.add(_norm(m.split(".")[0]))

    # 封装/规格类数字：属于产品规格，不是可核验业务实体，豁免
    package_like = {_norm(x) for x in _PACKAGE_NUM_RE.findall(answer)}
    package_like |= {_norm(x) for x in _PACKAGE_NUM_RE.findall(whitelist_text)}

    suspicious: list[dict] = []

    # 1) 料号：回答里有但白名单里没有
    for code in ans_ent["part_codes"]:
        if _norm(code) in wl_part:
            continue
        if _norm(code) in {_norm(x) for x in _NOT_PART_CODES}:
            continue
        if len(code) < 6:
            continue
        suspicious.append({"type": "part_code", "value": code})

    # 2) 金额/数量/大数字
    for key in ("money", "quantities", "big_numbers"):
        for num in ans_ent[key]:
            n = _norm(num)
            if n in wl_num:
                continue
            # 整数部分在白名单里也算已知（1234 匹配 1234.56）
            if "." in n and n.split(".")[0] in wl_num:
                continue
            # 封装/规格数字豁免
            if n in package_like:
                continue
            suspicious.append({"type": key, "value": num})

    # 3) 百分比
    for pct in ans_ent["percents"]:
        if _norm(pct) in wl_num:
            continue
        suspicious.append({"type": "percent", "value": pct})

    # 去重
    seen: set[tuple[str, str]] = set()
    uniq: list[dict] = []
    for s in suspicious:
        k = (s["type"], s["value"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(s)

    return {
        "hit": len(uniq) > 0,
        "entities": [f"{s['type']}:{s['value']}" for s in uniq],
        "detail": {
            "answer_entities": {k: sorted(v) for k, v in ans_ent.items()},
            "whitelist_part_codes": sorted(wl_part)[:30],
        },
    }


# ============================================================
# 延迟统计
# ============================================================
def _percentile(values: list[float], p: float) -> float:
    """线性插值分位数。"""
    if not values:
        return 0.0
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    frac = k - lo
    return s[lo] + (s[hi] - s[lo]) * frac


def aggregate_latency(results: list[dict]) -> dict:
    """汇总延迟指标。

    ⚠️ n=50 时 P95 本质是"第二差那次"，统计上很抖。
    所以报表同时给 均值 / P50 / P95 / 最大值，被问到能解释。
    """
    ttft = [r["ttft_ms"] for r in results
            if r.get("ttft_ms") is not None and not r.get("error")]
    total = [r["total_ms"] for r in results
             if r.get("total_ms") and not r.get("error")]

    def stat(vals: list[float]) -> dict:
        if not vals:
            return {"mean": 0, "p50": 0, "p95": 0, "max": 0, "n": 0}
        return {
            "mean": round(statistics.fmean(vals), 1),
            "p50": round(_percentile(vals, 0.50), 1),
            "p95": round(_percentile(vals, 0.95), 1),
            "max": round(max(vals), 1),
            "n": len(vals),
        }

    return {"ttft": stat(ttft), "total": stat(total)}

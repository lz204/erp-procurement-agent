"""替代料确定性校验（纯代码，不经过 LLM）

项目一防幻觉的核心：参数不匹配的候选物理上进不来。

设计要点（面试要点）：
1. 校验项【按品类分派】—— 用「字段描述表」声明每类查哪几项、怎么比，
   新增品类只加一行配置，不改校验逻辑。
2. 标称值【必须等值】，不是 >=  —— 0.1uF→1uF 改变滤波截止频率，不是"不劣化"
3. 介质【同族】即可，不比高低 —— C0G 与 X7R 是"不同"，不是"优劣"
4. 耐压/功率/额定电流才是单调的，可以 >=
5. 单位归一化是最容易出 bug 的地方，见 parse_quantity
"""
from __future__ import annotations

import json
import re
from typing import Any

# ============================================================
# 校验模式
# ============================================================
EQ_STR = "eq_str"     # 字符串必须完全一致（封装/极性/介质族/沟道/颜色）
EQ_NUM = "eq_num"     # 数值必须等值（标称容值/阻值/感值/频率/输出电压）
GE_NUM = "ge_num"     # 数值必须 >=（耐压/功率/额定电流/Vds/耐流）


# ============================================================
# 品类规格表
#   nominal: (字段名, 模式) —— 标称值，必须是等值类
#   checks:  [(检查项名, spec 字段名, 模式), ...]
#   package / pins / temp / lifecycle 由主函数统一处理
# ============================================================
SPEC_MAP: dict[str, dict[str, Any]] = {
    "MLCC": {
        "nominal": ("capacitance", EQ_NUM),
        "checks": [
            ("value", "capacitance", EQ_NUM),
            ("voltage", "ratedVoltage", GE_NUM),
            ("dielectric_class", "dielectric", "dielectric"),
        ],
    },
    "钽电容": {
        "nominal": ("capacitance", EQ_NUM),
        "checks": [
            ("polarity", "polarity", EQ_STR),
            ("value", "capacitance", EQ_NUM),
            ("voltage", "ratedVoltage", GE_NUM),
        ],
    },
    "铝电解": {
        "nominal": ("capacitance", EQ_NUM),
        "checks": [
            ("polarity", "polarity", EQ_STR),
            ("value", "capacitance", EQ_NUM),
            ("voltage", "ratedVoltage", GE_NUM),
        ],
    },
    "片式电阻": {
        "nominal": ("resistance", EQ_NUM),
        "checks": [
            ("value", "resistance", EQ_NUM),
            ("power", "powerRating", GE_NUM),
        ],
    },
    "功率电感": {
        "nominal": ("inductance", EQ_NUM),
        "checks": [
            ("value", "inductance", EQ_NUM),
            ("rated_current", "ratedCurrent", GE_NUM),
        ],
    },
    "磁珠": {
        "nominal": ("impedance", EQ_NUM),
        "checks": [
            ("value", "impedance", EQ_NUM),
            ("rated_current", "ratedCurrent", GE_NUM),
        ],
    },
    "MOSFET": {
        "nominal": None,
        "checks": [
            ("channel", "channel", EQ_STR),
            ("vds", "vds", GE_NUM),
            ("id", "id", GE_NUM),
        ],
    },
    "LED": {
        "nominal": None,
        "checks": [
            ("color", "color", EQ_STR),
        ],
    },
    "TVS": {
        "nominal": None,
        "checks": [
            ("polarity", "polarity", EQ_STR),
            ("standoff_voltage", "standoffVoltage", GE_NUM),
        ],
    },
    "LDO": {
        "nominal": ("outputVoltage", EQ_NUM),
        "checks": [
            ("value", "outputVoltage", EQ_NUM),
            ("output_current", "outputCurrent", GE_NUM),
        ],
    },
    "晶振": {
        "nominal": ("frequency", EQ_NUM),
        "checks": [
            ("value", "frequency", EQ_NUM),
        ],
    },
    "MCU": {"nominal": None, "checks": []},
    "连接器": {"nominal": None, "checks": []},
    "PCB": {"nominal": None, "checks": []},
}

# 未登记品类：只查封装/引脚/温度/生命周期
DEFAULT_SPEC: dict[str, Any] = {"nominal": None, "checks": []}


# ============================================================
# 单位归一化
# ============================================================
# 100nF ↔ 0.1uF、10kΩ ↔ 10000Ω、4u7 ↔ 4.7uF、1MΩ ↔ 1000kΩ、100nH ↔ 0.1uH
#
# ⚠️ 数据约定：不支持电阻的 R 简写（4R7 = 4.7Ω、2R2 = 2.2Ω）。
#    原因：R 既是欧姆后缀，也是小数点占位符，语义冲突。
#    如果无条件 replace("R","")，4R7 会被解析成 47Ω（错 10 倍）且不报错。
#    所以 seed 数据里阻值一律写全形式：4.7Ω / 10kΩ / 1MΩ / 0.5Ω。
SI_PREFIX = {
    "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6,
    "m": 1e-3, "": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9,
}

# 单位后缀：必须先匹配长后缀再匹配短后缀，
# 否则 "8MHz" 里的 "H" 会被先剥掉，剩 "8M" 被当成 8 兆倍（而不是 8MHz）。
_UNIT_SUFFIXES = ("Ohm", "ohm", "MHz", "kHz", "GHz", "Hz", "Ω", "F", "H", "A", "V", "W")

# 频率单位倍率（与 SI_PREFIX 分开，因为 "M" 在 MHz 里是 1e6 而不是米）
_FREQ_UNITS = {"GHz": 1e9, "MHz": 1e6, "kHz": 1e3, "Hz": 1.0}

_NUM_RE = re.compile(r"^([0-9]*\.?[0-9]+)\s*([pnuµμmkKMG]?)([0-9]*)$")


def parse_quantity(s: Any) -> float:
    """把带 SI 前缀的量值解析为基准单位浮点数。

    '100nF' → 1e-7      '0.1uF' → 1e-7     '4u7' → 4.7e-6
    '10kΩ'  → 10000.0   '4.7Ω'  → 4.7      '8MHz' → 8e6
    '4R7'   → 0.0（不支持 R 简写，见上方数据约定）
    """
    if s is None or s == "":
        return 0.0
    text = str(s).strip().replace("±", "")
    if not text:
        return 0.0

    # ① 频率单位优先（MHz/kHz 的 M/k 属于单位，不能当 SI 前缀重复乘）
    for unit, mult in _FREQ_UNITS.items():
        if text.endswith(unit):
            head = text[: -len(unit)].strip()
            m = _NUM_RE.match(head)
            if m:
                num, _prefix, frac = m.groups()
                value = float(f"{num}.{frac}") if frac else float(num)
                return value * mult
            return 0.0

    # ② 普通单位：剥离后缀后按 SI 前缀换算
    for suffix in _UNIT_SUFFIXES:
        text = text.replace(suffix, "")
    text = text.strip()

    m = _NUM_RE.match(text)
    if not m:
        return 0.0
    num, prefix, frac = m.groups()
    # 4u7 → "4" + "u" + "7" → 4.7u
    value = float(f"{num}.{frac}") if frac else float(num)
    return value * SI_PREFIX.get(prefix, 1.0)


def same_nominal(a: Any, b: Any) -> bool:
    """标称值是否等值（1% 内视为等值；容差档由数据保证同档）。"""
    if not a or not b:
        return False
    va, vb = parse_quantity(a), parse_quantity(b)
    if vb == 0:
        return False
    return abs(va - vb) / vb <= 0.01


# ============================================================
# 介质族 / 温度范围
# ============================================================
def dielectric_class(d: Any) -> str:
    """介质同族判断。

    C0G/NP0 属 Class I（稳定型，容值做不大）
    X7R/X5R/Y5V/Z5U 属 Class II（高容型，温漂大）
    跨类替代物理上不成立 —— 两者是"不同"，不是"优劣"。
    """
    if not d:
        return "unknown"
    d = str(d).upper()
    if d in ("C0G", "NP0", "COG"):
        return "class_I"
    if d in ("X7R", "X5R", "Y5V", "Z5U", "X7S", "X6S"):
        return "class_II"
    return "other"


def parse_temp_range(s: Any) -> tuple[float, float]:
    """'-55~125℃' → (-55.0, 125.0)；'125℃' → (-273.15, 125.0)

    注意：不能用 split('-') —— 负号会被当成分隔符，'-55' 会变成 '55'。
    必须用 findall 抓带符号的数字。
    """
    if not s:
        return (0.0, 0.0)
    text = str(s).replace("℃", "").replace("°C", "").replace("C", "")
    nums = [float(m) for m in re.findall(r"-?\d+(?:\.\d+)?", text)]
    if len(nums) >= 2:
        return (min(nums[0], nums[1]), max(nums[0], nums[1]))
    if len(nums) == 1:
        return (-273.15, nums[0])
    return (0.0, 0.0)


def covers(cand_range: Any, src_range: Any) -> bool:
    """候选的工作温度范围是否覆盖原料号。"""
    if not cand_range or not src_range:
        return False
    c_lo, c_hi = parse_temp_range(cand_range)
    s_lo, s_hi = parse_temp_range(src_range)
    return c_lo <= s_lo and c_hi >= s_hi


# ============================================================
# 主校验
# ============================================================
def _as_spec(v: Any) -> dict:
    """把 spec 字段安全转成 dict。

    物料可能没有结构化参数（如通过 part_create 手工建的料，
    spec 为 None 或空字符串）。校验器必须容忍这种情况，
    返回空 dict 让后续检查项自然失败（而不是抛异常）。
    """
    if isinstance(v, dict):
        return v
    if isinstance(v, str) and v.strip():
        try:
            parsed = json.loads(v)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def verify_candidate(src: dict, cand: dict) -> dict:
    """按品类分派校验项。任一不过 → 候选淘汰。

    Returns:
        {"pass": bool, "checks": {项名: {"pass": bool, "detail": str}}}
    """
    sub = src.get("subCategory") or ""
    spec = SPEC_MAP.get(sub, DEFAULT_SPEC)
    checks: dict[str, dict] = {}

    s_spec = _as_spec(src.get("spec"))
    c_spec = _as_spec(cand.get("spec"))

    # ① 封装必须完全一致
    checks["package"] = {
        "pass": cand.get("package") == src.get("package"),
        "detail": f'{cand.get("package")} vs {src.get("package")}',
    }

    # ② 引脚数必须一致
    sp, cp = s_spec.get("pins"), c_spec.get("pins")
    checks["pins"] = {
        "pass": sp is not None and sp == cp,
        "detail": f"{cp} vs {sp}",
    }

    # ③ 品类专属检查
    for name, field, mode in spec["checks"]:
        sv, cv = s_spec.get(field), c_spec.get(field)

        if mode == EQ_STR:
            ok = bool(sv) and str(sv) == str(cv)
            checks[name] = {"pass": ok, "detail": f"{cv} vs {sv}"}

        elif mode == "dielectric":
            sd, cd = dielectric_class(sv), dielectric_class(cv)
            checks[name] = {
                "pass": sd == cd and sd != "unknown",
                "detail": f"{cv} vs {sv}（须同类）",
            }

        elif mode == EQ_NUM:
            checks[name] = {
                "pass": same_nominal(cv, sv),
                "detail": f"{cv} vs {sv}（须等值）",
            }

        elif mode == GE_NUM:
            s_val, c_val = parse_quantity(sv), parse_quantity(cv)
            checks[name] = {
                "pass": s_val > 0 and c_val >= s_val,
                "detail": f"{cv} >= {sv}",
            }

    # ④ 工作温度范围必须覆盖
    st, ct = s_spec.get("tempRange"), c_spec.get("tempRange")
    checks["temp"] = {
        "pass": covers(ct, st),
        "detail": f"{ct} ⊇ {st}",
    }

    # ⑤ 候选自身不能是 EOL
    checks["lifecycle"] = {
        "pass": (cand.get("lifecycle") or "") != "EOL",
        "detail": str(cand.get("lifecycle")),
    }

    return {
        "pass": all(c["pass"] for c in checks.values()),
        "checks": checks,
    }


def similarity(src: dict, cand: dict) -> float:
    """结构化相似度打分（仅用于排序，不做硬排除）。"""
    s_spec = _as_spec(src.get("spec"))
    c_spec = _as_spec(cand.get("spec"))
    score = 0.0

    if cand.get("package") == src.get("package"):
        score += 0.30
    elif str(cand.get("package", ""))[:2] == str(src.get("package", ""))[:2]:
        score += 0.10

    spec = SPEC_MAP.get(src.get("subCategory") or "", DEFAULT_SPEC)
    if spec["nominal"]:
        field, _mode = spec["nominal"]
        if same_nominal(c_spec.get(field), s_spec.get(field)):
            score += 0.25

    for name, field, mode in spec["checks"]:
        if mode == GE_NUM:
            s_val = parse_quantity(s_spec.get(field))
            c_val = parse_quantity(c_spec.get(field))
            if s_val > 0 and c_val >= s_val:
                score += 0.15
            break

    if "dielectric_class" in [c[0] for c in spec["checks"]]:
        if dielectric_class(c_spec.get("dielectric")) == \
           dielectric_class(s_spec.get("dielectric")):
            score += 0.15

    if covers(c_spec.get("tempRange"), s_spec.get("tempRange")):
        score += 0.10

    if cand.get("lifecycle") != "EOL":
        score += 0.05

    return round(min(score, 1.0), 4)


def rank_candidates(src: dict, candidates: list[dict], top_n: int = 8) -> list[dict]:
    """按结构化相似度对宽召回候选排序，取 top_n（只排序不排除）。

    设计要点：
    - 输入是 Step 1 宽召回得到的同品类候选（必须含 id / package / spec / lifecycle）
    - 输出按 (matchScore 降序, id 升序) 确定性排序，每个候选带 matchScore
    - **只排序不排除**：top_n 里可能同时存在合格项与不合格项，是否可用交给
      verify_candidate（alt_verify / alt_save 服务端重算）判定
    - 返回新 dict，不修改调用方传入的候选对象
    """
    if top_n <= 0:
        return []
    scored: list[tuple[float, dict]] = []
    for cand in candidates:
        # 同分时按 id 升序，保证同一份数据每次排序结果一致（可复现）。
        scored.append((similarity(src, cand), cand))
    scored.sort(key=lambda item: (-item[0], item[1].get("id") or 0))
    ranked: list[dict] = []
    for score, cand in scored[:top_n]:
        item = dict(cand)
        item["matchScore"] = score
        ranked.append(item)
    return ranked


def check_dimension(vr: dict) -> str:
    """返回第一个失败项的名字 —— 用于统计诱饵覆盖维度。"""
    for k, v in vr["checks"].items():
        if not v["pass"]:
            return k
    return "pass"

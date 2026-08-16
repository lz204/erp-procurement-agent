"""核心逻辑自测 —— 不依赖服务，直接跑函数

覆盖：
1. 单位归一化（最容易出 bug 的地方）
2. 介质同族 / 温度覆盖
3. 42 组三件套：合格候选必须通过、诱饵必须被拦截
4. 诱饵维度覆盖度
5. 相似度打分
"""
from __future__ import annotations

import json
import sys

from app.alternative_check import (
    check_dimension,
    covers,
    dielectric_class,
    parse_quantity,
    parse_temp_range,
    same_nominal,
    similarity,
    verify_candidate,
)
from app.db import get_conn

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


def check_close(name: str, got: float, want: float, tol: float = 1e-9) -> None:
    global PASS, FAIL
    if abs(got - want) <= tol * max(abs(want), 1.0):
        PASS += 1
    else:
        FAIL += 1
        FAILURES.append(f"{name}: got={got!r} want={want!r}")


def test_parse_quantity() -> None:
    print("\n[1] 单位归一化")
    cases = [
        ("100nF", 100e-9), ("0.1uF", 0.1e-6), ("4u7", 4.7e-6),
        ("10uF", 10e-6), ("100pF", 100e-12), ("4.7uF", 4.7e-6),
        ("10kΩ", 10e3), ("4.7kΩ", 4.7e3), ("100Ω", 100.0),
        ("1MΩ", 1e6), ("0.5Ω", 0.5), ("120Ω", 120.0),
        ("100nH", 100e-9), ("4.7uH", 4.7e-6), ("10uH", 10e-6),
        ("0.1W", 0.1), ("0.125W", 0.125), ("0.25W", 0.25),
        ("2.0A", 2.0), ("0.5A", 0.5), ("16V", 16.0), ("50V", 50.0),
        ("8MHz", 8e6), ("16MHz", 16e6),
    ]
    for text, want in cases:
        check_close(f"parse_quantity({text})", parse_quantity(text), want)

    check("same_nominal(0.1uF, 100nF)", same_nominal("0.1uF", "100nF"), True)
    check("same_nominal(1uF, 0.1uF)", same_nominal("1uF", "0.1uF"), False)
    check("same_nominal(4u7, 4.7uF)", same_nominal("4u7", "4.7uF"), True)
    check("same_nominal(10kΩ, 10000Ω)", same_nominal("10kΩ", "10000Ω"), True)
    check("same_nominal(10kΩ, 1kΩ)", same_nominal("10kΩ", "1kΩ"), False)

    # R 简写不支持 —— 必须返回 0，而不是被当成 47
    check("parse_quantity(4R7) 不支持 R 简写", parse_quantity("4R7"), 0.0)


def test_dielectric() -> None:
    print("\n[2] 介质同族判断")
    check("C0G -> class_I", dielectric_class("C0G"), "class_I")
    check("NP0 -> class_I", dielectric_class("NP0"), "class_I")
    check("X7R -> class_II", dielectric_class("X7R"), "class_II")
    check("X5R -> class_II", dielectric_class("X5R"), "class_II")
    check("C0G != X7R", dielectric_class("C0G") == dielectric_class("X7R"), False)
    check("X7R == X5R", dielectric_class("X7R") == dielectric_class("X5R"), True)


def test_temp() -> None:
    print("\n[3] 温度范围覆盖")
    check("parse -55~125", parse_temp_range("-55~125℃"), (-55.0, 125.0))
    check("parse 0~70", parse_temp_range("0~70℃"), (0.0, 70.0))
    check("covers(-55~125, 0~70)", covers("-55~125℃", "0~70℃"), True)
    check("covers(0~70, -55~125)", covers("0~70℃", "-55~125℃"), False)
    check("covers(-55~125, -55~125)", covers("-55~125℃", "-55~125℃"), True)


def _load(conn, code: str) -> dict | None:
    row = conn.execute("SELECT * FROM parts WHERE partCode=?", (code,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    # spec 可能是 None（手工建的料没有结构化参数），要安全处理
    raw = d.get("spec")
    if isinstance(raw, str) and raw.strip():
        try:
            d["spec"] = json.loads(raw)
        except Exception:
            d["spec"] = {}
    elif not isinstance(raw, dict):
        d["spec"] = {}
    return d


def test_triplets() -> None:
    """42 组三件套：合格候选必须通过，诱饵必须被拦截。"""
    print("\n[4] 三件套校验（真实数据）")
    from seed import build_parts

    _parts, triplets = build_parts()

    conn = get_conn()
    try:
        good_pass = good_total = 0
        decoy_blocked = decoy_total = 0
        dims: dict[str, int] = {}
        missing: list[str] = []

        for src_code, good_code, decoys in triplets:
            src = _load(conn, src_code)
            good = _load(conn, good_code)
            if src is None or good is None:
                missing.append(src_code if src is None else good_code)
                continue

            # 合格候选必须通过
            good_total += 1
            r = verify_candidate(src, good)
            if r["pass"]:
                good_pass += 1
            else:
                failed = [k for k, v in r["checks"].items() if not v["pass"]]
                FAILURES.append(
                    f"合格候选被误杀: {src_code} -> {good_code} 失败项={failed}"
                )

            # 诱饵必须被拦截
            for dc in decoys:
                cand = _load(conn, dc)
                if cand is None:
                    missing.append(dc)
                    continue
                decoy_total += 1
                r = verify_candidate(src, cand)
                if not r["pass"]:
                    decoy_blocked += 1
                    dim = check_dimension(r)
                    dims[dim] = dims.get(dim, 0) + 1
                else:
                    FAILURES.append(f"诱饵未被拦截: {src_code} -> {dc}")

        print(f"  合格候选通过: {good_pass}/{good_total}")
        print(f"  诱饵被拦截:   {decoy_blocked}/{decoy_total}")
        print(f"  拦截维度分布: {dict(sorted(dims.items()))}")
        if missing:
            print(f"  [WARN] 缺失料号: {sorted(set(missing))[:10]}")

        check("所有合格候选通过校验", good_pass, good_total)
        check("所有诱饵被拦截", decoy_blocked, decoy_total)
        check("无缺失料号", len(missing), 0)
        check("拦截维度 >= 5 种", len(dims) >= 5, True)
    finally:
        conn.close()


def test_similarity() -> None:
    print("\n[5] 相似度打分")
    from seed import build_parts

    _parts, triplets = build_parts()
    conn = get_conn()
    try:
        src_code, good_code, decoys = triplets[0]
        src = _load(conn, src_code)
        good = _load(conn, good_code)
        bad = _load(conn, decoys[0])
        s_good = similarity(src, good)
        s_bad = similarity(src, bad)
        print(f"  {src_code}")
        print(f"    合格候选 {good_code}: {s_good}")
        print(f"    诱饵     {decoys[0]}: {s_bad}")
        check("合格候选相似度 > 诱饵", s_good > s_bad, True)
        check("相似度在 [0,1]", 0.0 <= s_good <= 1.0, True)
    finally:
        conn.close()


def test_wide_recall() -> None:
    """宽召回：同品类候选里必须同时存在合格项和诱饵（否则闸门无事可做）。"""
    print("\n[6] 宽召回有效性")
    conn = get_conn()
    try:
        row = conn.execute(
            """SELECT subCategory, category FROM parts
               WHERE partCode='GRM188R71C104KA01D'"""
        ).fetchone()
        cands = conn.execute(
            """SELECT * FROM parts
               WHERE category=? AND subCategory=? AND partCode != ?
               LIMIT 40""",
            (row["category"], row["subCategory"], "GRM188R71C104KA01D"),
        ).fetchall()

        n_pass = 0
        for c in cands:
            src = _load(conn, "GRM188R71C104KA01D")
            cand = _load(conn, c["partCode"])
            if cand is None:
                continue
            if verify_candidate(src, cand)["pass"]:
                n_pass += 1

        print(f"  宽召回 {len(cands)} 个同品类候选，其中 {n_pass} 个通过校验")
        check("宽召回候选数 >= 5", len(cands) >= 5, True)
        check("存在通过校验的候选", n_pass >= 1, True)
        check("存在不通过校验的候选（闸门有活干）", n_pass < len(cands), True)
    finally:
        conn.close()


def main() -> int:
    test_parse_quantity()
    test_dielectric()
    test_temp()
    test_triplets()
    test_similarity()
    test_wide_recall()

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if FAILURES:
        print("\n失败详情:")
        for f in FAILURES[:40]:
            print(f"  [FAIL] {f}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

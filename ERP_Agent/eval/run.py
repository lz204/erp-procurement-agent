"""评测运行器

四个指标：
1. 任务完成率   —— 通过全部断言的用例数 / 总数
2. 工具调用成功率 —— 工具返回成功且可解析的调用数 / 总调用数
3. 实体级幻觉率  —— 回答中出现"既不在工具返回值、也不在会话用户输入中"的实体
4. P95 延迟     —— 首 token 延迟 + 完整响应延迟，分开统计（给 均值/P50/P95/最大值）

关键设计：
- 被测 Agent 与 judge 全程 temperature=0（通过 EVAL_MODE=1 强制）
- 幻觉检测用"实体抽取 + 白名单比对"，自动为主
- 白名单 = 工具返回集合 ∪ 会话全部用户输入（不是本轮，否则多轮误判）

用法：
    python -m eval.run                          # 跑全部用例
    python -m eval.run --suite eval/cases/      # 指定目录
    python -m eval.run --only q001,t001         # 只跑指定用例
    python -m eval.run --dry-run                # 只校验用例格式，不实际调用
    python -m eval.run --case-timeout 360       # 放宽单条 SSE 整体超时（秒）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:
    pass

# 强制评测模式（temperature=0）
os.environ.setdefault("EVAL_MODE", "1")

from .loader import CaseError, check_assertion, load_cases, summarize
from .metrics import (
    aggregate_latency,
    detect_hallucination,
    extract_entities,
    tool_call_success,
)

BASE = os.environ.get("AGENT_API", "http://127.0.0.1:8000")
REPORTS_DIR = Path(__file__).parent / "reports"
# 单条用例的 SSE 整体超时（秒）。保持 180s 为默认值；慢模型/长工具链评测
# 可通过 --case-timeout 放宽，报告头部会记录本轮实际使用的值。
CASE_TIMEOUT = 180


# 本次运行的唯一标识 —— 用于隔离 thread_id
#
# ⚠️ 为什么必须唯一：
#   Agent 用 MongoDBSaver 做 checkpointer，会话状态会持久化到
#   checkpointing_db（实测已有 6000+ checkpoints）。
#   如果评测用固定 thread_id（如 eval-q001），重跑同一用例时
#   Agent 会从上次的 checkpoint 恢复：
#     - 工具调用被跳过（状态里已有结果）
#     - 回答复用上次内容
#     - 幻觉检测拿到旧数据
#   实测导致完成率与幻觉率完全不可信。
#   加时间戳后缀保证每次评测都是全新会话。
RUN_ID = datetime.now().strftime("%Y%m%d_%H%M%S")


def make_thread_id(case_id: str) -> str:
    """为单条用例生成唯一 thread_id（每次运行都不同）。"""
    return f"eval-{RUN_ID}-{case_id}"


# ============================================================
# SSE 调用
# ============================================================
def _auth_headers() -> dict[str, str]:
    """评测客户端认证：AGENT_AUTH_TOKEN → .env 的 AUTH_TOKENS → dev token。"""
    token = (
        os.environ.get("AGENT_AUTH_TOKEN")
        or os.environ.get("EVAL_AUTH_TOKEN")
        or ""
    ).strip()
    if not token:
        for item in os.environ.get("AUTH_TOKENS", "").split(";"):
            parts = item.strip().split(":")
            if len(parts) >= 2 and parts[0].strip():
                token = parts[0].strip()
                break
    if not token:
        try:
            with urllib.request.urlopen(
                f"{BASE}/api/auth/dev-token", timeout=5
            ) as resp:
                token = (json.loads(resp.read().decode()) or {}).get("token", "")
        except Exception:
            token = ""
    return {"Authorization": f"Bearer {token}"} if token else {}


def stream_chat(query: str, thread_id: str,
                timeout: int = 180) -> dict:
    """调用 SSE 接口，收集事件、工具调用、回答文本、延迟。

    timeout 是【整体】超时（不是单次 socket 读）。超时后该用例记为失败，
    不会拖垮整个评测。
    """
    body = json.dumps({
        "message": query,
        "thread_id": thread_id,
    }).encode()

    req = urllib.request.Request(
        f"{BASE}/api/chat/stream", data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    for key, value in _auth_headers().items():
        req.add_header(key, value)

    events: list[dict] = []
    text_parts: list[str] = []
    tool_events: list[dict] = []      # {name, ok, content}
    interrupted = False
    error = None

    t0 = time.time()
    first_token_at = None

    try:
        # ⚠️ urlopen 的 timeout 只作用于【单次 socket 读】，
        # 不是整体超时 —— 只要流每隔一会儿吐一个 token，
        # 就永远不会触发。实测导致用例卡死 15 分钟以上不返回。
        # 这里加真正的 deadline 检查。
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            buf = ""
            for raw in resp:
                if time.time() - t0 > timeout:
                    raise TimeoutError(
                        f"整体超时 {timeout}s，已取消该用例")
                line = raw.decode("utf-8", errors="replace")
                buf += line
                if not buf.endswith("\n\n"):
                    continue
                block, buf = buf, ""

                evt_type = None
                data_str = ""
                for ln in block.strip().split("\n"):
                    if ln.startswith("event:"):
                        evt_type = ln[6:].strip()
                    elif ln.startswith("data:"):
                        data_str += ln[5:].strip()

                if not evt_type:
                    continue
                try:
                    data = json.loads(data_str) if data_str else {}
                except json.JSONDecodeError:
                    data = {}

                events.append({"event": evt_type, "data": data})

                if evt_type == "token":
                    if first_token_at is None:
                        first_token_at = time.time()
                    text_parts.append(data.get("content", ""))
                elif evt_type == "tool_start":
                    tool_events.append({
                        "name": data.get("name", "?"),
                        "ok": True,       # 先假设成功，tool_result 会更新
                        "content": "",
                    })
                elif evt_type == "tool_result":
                    name = data.get("name", "?")
                    content = data.get("content", "")
                    for te in reversed(tool_events):
                        if te["name"] == name and not te["content"]:
                            te["content"] = content
                            te["ok"] = tool_call_success(content)
                            break
                elif evt_type == "interrupt":
                    interrupted = True
                elif evt_type == "error":
                    error = data.get("message", "unknown")

    except urllib.error.HTTPError as e:
        error = f"HTTP {e.code}: {e.reason}"
    except urllib.error.URLError as e:
        error = f"连接失败: {e.reason}"
    except Exception as e:
        error = f"{type(e).__name__}: {e}"

    total_ms = (time.time() - t0) * 1000
    ttft_ms = (first_token_at - t0) * 1000 if first_token_at else None

    return {
        "text": "".join(text_parts),
        "tools": [te["name"] for te in tool_events],
        "tool_events": tool_events,
        "interrupted": interrupted,
        "error": error,
        "total_ms": total_ms,
        "ttft_ms": ttft_ms,
        "events": events,
    }


# ============================================================
# 单用例执行
# ============================================================
def run_case(case: dict, idx: int) -> dict:
    cid = case["id"]
    print(f"\n[{idx}] {cid}  {case['category']}")
    print(f"    Q: {case['query'][:70]}")

    # 每次用唯一 thread_id，避免从历史 checkpoint 恢复
    thread_id = make_thread_id(cid)
    result = stream_chat(case["query"], thread_id, timeout=CASE_TIMEOUT)

    if result["error"]:
        print(f"    ERROR {result['error'][:100]}")
    else:
        print(f"    工具: {result['tools'][:6]}")
        # ⚠️ ttft_ms 可能为 None（流里没有 token 事件，如直接调工具后结束），
        # 直接 f"{x:.0f}" 会抛
        # TypeError: unsupported format string passed to NoneType.__format__
        ttft = result["ttft_ms"]
        ttft_str = f"{ttft:.0f}ms" if ttft is not None else "N/A"
        total = result["total_ms"] or 0
        print(f"    回答: {len(result['text'])} 字 | "
              f"TTFT {ttft_str} | 总计 {total:.0f}ms")

    # 断言求值
    assertions = check_assertion(case, result)
    passed = all(a["passed"] for a in assertions)

    # 幻觉检测：白名单 = 工具返回 ∪ 用户输入
    tool_output = "\n".join(te["content"] for te in result["tool_events"])
    halluc = detect_hallucination(
        answer=result["text"],
        tool_outputs=tool_output,
        user_inputs=[case["query"]],   # 单轮用例，用户输入只有本条
    )

    return {
        "id": cid,
        "category": case["category"],
        "query": case["query"],
        "passed": passed,
        "assertions": assertions,
        "tools": result["tools"],
        "tool_events": result["tool_events"],
        "tool_success": tool_call_success.__name__,   # 占位，下面统一算
        "text": result["text"],
        "interrupted": result["interrupted"],
        "error": result["error"],
        "ttft_ms": result["ttft_ms"],
        "total_ms": result["total_ms"],
        "hallucination": halluc,
    }


# ============================================================
# 报表
# ============================================================
def _error_result(case: dict, exc: Exception) -> dict:
    """构造一条"执行失败"的结果记录（保证报表结构完整）。"""
    return {
        "id": case["id"], "category": case["category"],
        "query": case["query"], "passed": False, "assertions": [],
        "tools": [], "tool_events": [], "text": "",
        "interrupted": False, "error": f"{type(exc).__name__}: {exc}",
        "ttft_ms": None, "total_ms": 0,
        "hallucination": {"hit": False, "entities": []},
    }


def _error_type_label(error: object) -> str:
    """按 error 文本归类；DashScope 的 400 进一步区分欠费与参数错误。"""
    raw = str(error or "")
    if "Arrearage" in raw or "overdue-payment" in raw:
        return "Arrearage"
    if "InvalidParameter" in raw:
        return "InvalidParameter"
    return raw.split(":", 1)[0].strip() or "UnknownError"


def build_report(results: list[dict], elapsed_s: float) -> dict:
    total = len(results)
    if total == 0:
        return {"total": 0}

    passed = sum(1 for r in results if r["passed"])

    # 工具调用成功率
    # ⚠️ 0 次调用时不能报 100% —— 那会掩盖"Agent 根本没调工具"的失败。
    # 用 None 表示"无数据"，报表里显示 N/A。
    all_calls = [te for r in results for te in r["tool_events"]]
    ok_calls = sum(1 for te in all_calls if te["ok"])
    tool_rate = (ok_calls / len(all_calls)) if all_calls else None

    # 幻觉率
    halluc_cases = sum(1 for r in results if r["hallucination"]["hit"])
    halluc_rate = halluc_cases / total

    # 延迟
    latency = aggregate_latency(results)

    # 执行错误（客户端超时等）拆分：
    # 全量口径把错误用例计入分母并按未通过计；同时给出剔除执行错误后的
    # “完成者口径”指标，避免把评测客户端 180s 截断误读成模型能力上限。
    error_results = [r for r in results if r.get("error")]
    completed_results = [r for r in results if not r.get("error")]
    error_types = Counter(_error_type_label(r.get("error")) for r in error_results)
    comp_total = len(completed_results)
    comp_passed = sum(1 for r in completed_results if r["passed"])
    comp_events = [te for r in completed_results
                   for te in (r.get("tool_events") or [])]
    comp_ok = sum(1 for te in comp_events if te.get("ok"))
    comp_tool_rate = (round(comp_ok / len(comp_events), 4)
                      if comp_events else None)
    comp_halluc = sum(1 for r in completed_results
                      if (r.get("hallucination") or {}).get("hit"))

    # 分类统计
    by_cat: dict[str, dict] = {}
    for r in results:
        c = r["category"]
        d = by_cat.setdefault(c, {
            "total": 0, "passed": 0,
            "completed_total": 0, "completed_passed": 0,
        })
        d["total"] += 1
        if not r.get("error"):
            d["completed_total"] += 1
        if r["passed"]:
            d["passed"] += 1
            if not r.get("error"):
                d["completed_passed"] += 1

    return {
        "run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": round(elapsed_s, 1),
        "total": total,
        "passed": passed,
        "completion_rate": round(passed / total, 4),
        "tool_calls_total": len(all_calls),
        "tool_calls_ok": ok_calls,
        "tool_success_rate": (round(tool_rate, 4)
                              if tool_rate is not None else None),
        "hallucination_cases": halluc_cases,
        "hallucination_rate": round(halluc_rate, 4),
        "latency": latency,
        # 口径修正：错误用例数量、类型；完成者（无 error）的修正指标
        "errors": {
            "count": len(error_results),
            "rate": round(len(error_results) / total, 4),
            "by_type": dict(error_types),
        },
        "completed": {
            "total": comp_total,
            "passed": comp_passed,
            "completion_rate": (round(comp_passed / comp_total, 4)
                                if comp_total else None),
            "tool_calls_total": len(comp_events),
            "tool_calls_ok": comp_ok,
            "tool_success_rate": comp_tool_rate,
            "hallucination_cases": comp_halluc,
            "hallucination_rate": (round(comp_halluc / comp_total, 4)
                                   if comp_total else None),
        },
        "by_category": {
            k: {
                **v,
                "rate": round(v["passed"] / v["total"], 4),
                "completed_rate": (
                    round(v["completed_passed"] / v["completed_total"], 4)
                    if v["completed_total"] else None
                ),
            }
            for k, v in sorted(by_cat.items())
        },
    }


def write_report(report: dict, results: list[dict],
                 out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    json_path = out_dir / f"report_{ts}.json"
    json_path.write_text(
        json.dumps({"summary": report, "results": results},
                   ensure_ascii=False, indent=2),
        encoding="utf-8")

    md_path = out_dir / f"report_{ts}.md"
    md_path.write_text(render_markdown(report, results), encoding="utf-8")

    return md_path, json_path


def render_markdown(report: dict, results: list[dict]) -> str:
    lat = report["latency"]
    tsr = report["tool_success_rate"]
    tool_rate_str = (f"**{tsr:.1%}** "
                     f"({report['tool_calls_ok']}/{report['tool_calls_total']})"
                     if tsr is not None
                     else "**N/A**（本次无工具调用）")
    comp = report.get("completed") or {}
    errs = report.get("errors") or {}

    def _pct(v):
        return f"{v:.1%}" if v is not None else "N/A"

    lines = [
        f"# 评测报告 {report['run_at']}",
        "",
        f"耗时 {report['elapsed_s']}s | 用例 {report['total']} 条"
        + (f" | 单条超时 {report['case_timeout_s']}s"
           if report.get("case_timeout_s") else "")
        + (f" | 并发 {report['concurrency']}"
           if report.get("concurrency") else ""),
        "",
        "## 四项指标",
        "",
        "| 指标 | 值 |",
        "|---|---|",
        f"| 任务完成率 | **{report['completion_rate']:.1%}** "
        f"({report['passed']}/{report['total']}) |",
        f"| 工具调用成功率 | {tool_rate_str} |",
        f"| 实体级幻觉率 | **{report['hallucination_rate']:.1%}** "
        f"({report['hallucination_cases']}/{report['total']}) |",
        f"| 首 token 延迟 P95 | **{lat['ttft']['p95']:.0f}ms** |",
        f"| 完整响应延迟 P95 | **{lat['total']['p95']:.0f}ms** |",
        "",
    ]

    # 口径修正：有执行错误时，同时给出剔除执行错误后的完成者指标
    if errs.get("count"):
        err_detail = "、".join(f"{k}×{v}"
                             for k, v in errs.get("by_type", {}).items())
        ctt = comp.get("total", 0)
        cpass = comp.get("passed", 0)
        c_tool = (f"{_pct(comp.get('tool_success_rate'))} "
                  f"({comp.get('tool_calls_ok', 0)}/{comp.get('tool_calls_total', 0)})"
                  if comp.get("tool_success_rate") is not None else "N/A")
        lines += [
            "### 口径修正：剔除执行错误后的完成者指标",
            "",
            "| 口径 | 样本 | 任务完成率 | 工具调用成功率 | 实体级幻觉率 |",
            "|---|---|---|---|---|",
            f"| 全量（错误按未通过计） | {report['total']} | "
            f"{report['completion_rate']:.1%} ({report['passed']}/{report['total']}) | "
            f"{_pct(tsr)} ({report['tool_calls_ok']}/{report['tool_calls_total']}) | "
            f"{report['hallucination_rate']:.1%} ({report['hallucination_cases']}/{report['total']}) |",
            f"| 完成者（剔除执行错误） | {ctt} | "
            f"{_pct(comp.get('completion_rate'))} ({cpass}/{ctt}) | "
            f"{c_tool} | "
            f"{_pct(comp.get('hallucination_rate'))} ({comp.get('hallucination_cases', 0)}/{ctt}) |",
            "",
            f"> 执行错误 {errs.get('count')}/{report['total']}（{errs.get('rate', 0):.1%}）："
            f"{err_detail}。错误用例仍计入全量通过率分母并按未通过计；"
            "上方延迟分位本就排除了 error 用例。",
            "",
        ]

    lines += [
        "### 延迟分位（ms）",
        "",
        "| 指标 | 均值 | P50 | P95 | 最大值 |",
        "|---|---|---|---|---|",
        f"| 首 token | {lat['ttft']['mean']:.0f} | {lat['ttft']['p50']:.0f} "
        f"| {lat['ttft']['p95']:.0f} | {lat['ttft']['max']:.0f} |",
        f"| 完整响应 | {lat['total']['mean']:.0f} | {lat['total']['p50']:.0f} "
        f"| {lat['total']['p95']:.0f} | {lat['total']['max']:.0f} |",
        "",
        "> n 较小时 P95 本质是「第二差那次」，统计上较抖，"
        "故同时给出均值与最大值。",
        "",
        "## 分类通过率",
        "",
        "| 分类 | 通过/总数 | 通过率 | 完成者通过/完成数 | 完成者通过率 |",
        "|---|---|---|---|---|",
    ]
    for cat, d in report["by_category"].items():
        if errs.get("count"):
            c_rate = _pct(d.get("completed_rate"))
            c_cnt = f"{d.get('completed_passed', 0)}/{d.get('completed_total', 0)}"
        else:
            c_rate = "—"
            c_cnt = "—"
        lines.append(f"| {cat} | {d['passed']}/{d['total']} | {d['rate']:.1%} "
                     f"| {c_cnt} | {c_rate} |")

    # 失败用例
    failed = [r for r in results if not r["passed"]]
    lines += ["", f"## 失败用例（{len(failed)} 条）", ""]
    if not failed:
        lines.append("无")
    else:
        for r in failed:
            lines.append(f"### {r['id']} ({r['category']})")
            lines.append(f"- Q: {r['query']}")
            if r["error"]:
                lines.append(f"- 错误: `{r['error'][:200]}`")
            lines.append(f"- 工具: {r['tools'][:8]}")
            for a in r["assertions"]:
                if not a["passed"]:
                    lines.append(f"- ✗ {a['criterion']}  {a['detail'][:150]}")
            lines.append("")

    # 幻觉用例
    halluc = [r for r in results if r["hallucination"]["hit"]]
    lines += ["", f"## 幻觉用例（{len(halluc)} 条）", ""]
    if not halluc:
        lines.append("无")
    else:
        for r in halluc:
            lines.append(f"### {r['id']}")
            lines.append(f"- Q: {r['query']}")
            lines.append(f"- 可疑实体: {r['hallucination']['entities'][:10]}")
            lines.append("")

    # 判读说明：执行错误（超时/API 错误）、完成但未通过的原因、幻觉率口径
    error_results = [r for r in results if r.get("error")]
    completed_results = [r for r in results if not r.get("error")]
    completed_failed = [r for r in completed_results if not r["passed"]]
    comp_halluc_rows = [r for r in completed_results
                        if (r.get("hallucination") or {}).get("hit")]
    err_halluc_rows = [r for r in error_results
                       if (r.get("hallucination") or {}).get("hit")]

    lines += ["", "## 执行口径与判读说明（自动统计）", ""]
    if error_results:
        lines.append(
            f"- **执行错误（{len(error_results)} 条，全部按未通过计）**："
            + "、".join(r["id"] for r in error_results) + "。"
        )
        partial_tools = sum(1 for r in error_results if r.get("tool_events"))
        partial_text = sum(1 for r in error_results
                           if (r.get("text") or "").strip())
        lines.append(
            f"  其中 {partial_tools}/{len(error_results)} 条已有部分工具调用事件、"
            f"{partial_text}/{len(error_results)} 条已有部分流式输出；"
            "它们不是完整的运行结果（客户端超时截断或模型 API 错误），"
            "不能当完整回答解读，也不代表最终答错。"
        )
        lines.append(
            f"- **修正后的完成者指标**：完成 {len(completed_results)} 条，通过 "
            f"{sum(1 for r in completed_results if r['passed'])} 条，"
            f"完成者通过率 {_pct(comp.get('completion_rate'))}；"
            f"完成者工具调用成功率 {_pct(comp.get('tool_success_rate'))}"
            f"（{comp.get('tool_calls_ok', 0)}/{comp.get('tool_calls_total', 0)}）；"
            f"完成者实体级幻觉率 {_pct(comp.get('hallucination_rate'))}"
            f"（{comp.get('hallucination_cases', 0)}/{len(completed_results)}）。"
        )
    if completed_failed:
        lines.append(
            f"- **完成但未通过（{len(completed_failed)} 条）**："
            + "、".join(r["id"] for r in completed_failed) + "。"
        )
        all_assertions = [a for r in completed_failed
                          for a in (r.get("assertions") or [])
                          if not a["passed"]]
        only_tool = bool(all_assertions) and all(
            a["criterion"].startswith("调用了工具") for a in all_assertions
        )
        if only_tool:
            lines.append(
                "  这些用例的失败断言**全部**是「必须调用指定工具」项："
                "模型走了其他工具路径、没调用评测期望的那个工具，"
                "不全是答错。逐条如下（实际调用去重）："
            )
        for r in completed_failed:
            failed_want = [
                a["criterion"].replace("调用了工具 ", "", 1).strip()
                for a in (r.get("assertions") or []) if not a["passed"]
            ]
            called = []
            for e in (r.get("tool_events") or []):
                nm = e.get("name")
                if nm and nm not in called:
                    called.append(nm)
            tail = "；触发 HITL interrupt（interrupted=true）" \
                if r.get("interrupted") else ""
            lines.append(
                f"  - {r['id']}：未命中期望工具 {failed_want}；"
                f"实际调用 {called}{tail}"
            )
    if error_results or comp_halluc_rows:
        lines.append(
            f"- **幻觉率口径**：全量 {report['hallucination_cases']}/{report['total']}"
            f"（{report['hallucination_rate']:.1%}）中含 "
            f"{len(err_halluc_rows)} 条执行错误用例的（部分）输出；"
            f"只看完成用例为 {len(comp_halluc_rows)}/{len(completed_results)}"
            f"（{_pct(comp.get('hallucination_rate'))}）。"
            "该指标是**实体白名单启发式**：会把回答里合理推算的百分比、"
            "额外列出的相邻料号等也计入白名单外实体，需人工复核，"
            "不等于全部是编造。"
        )

    audit_notes = report.get("audit_notes") or []
    if audit_notes:
        lines += ["", "## 人工复核补充说明", ""]
        for note in audit_notes:
            lines.append(f"- {note}")

    return "\n".join(lines)


# ============================================================
# 主入口
# ============================================================
def main() -> int:
    global BASE, CASE_TIMEOUT

    ap = argparse.ArgumentParser(description="Agent 评测运行器")
    ap.add_argument("--suite", default=str(Path(__file__).parent / "cases"),
                    help="用例目录或单个 jsonl 文件")
    ap.add_argument("--out", default=str(REPORTS_DIR), help="报表输出目录")
    ap.add_argument("--only", default="", help="只跑指定 id，逗号分隔")
    ap.add_argument("--dry-run", action="store_true",
                    help="只校验用例格式，不实际调用")
    ap.add_argument("--base", default=BASE, help="Agent API 地址")
    ap.add_argument("--concurrency", type=int, default=4,
                    help="并发数，默认 4。串行跑 62 条约 2.5 小时，"
                         "4 并发约 40 分钟。设 1 为串行。")
    ap.add_argument("--case-timeout", type=int, default=180,
                    help="单条用例 SSE 整体超时（秒），默认 180。"
                         "慢模型/长工具链评测可放宽到 300–600。")
    ap.add_argument("--max-iterations", type=int, default=None,
                    help="覆盖 Harness 评审迭代上限（默认用配置文件的值 3）。"
                         "评测时设 1 可显著提速，但会放宽评审标准。")
    args = ap.parse_args()

    BASE = args.base
    if args.case_timeout <= 0:
        ap.error("--case-timeout 必须为正整数（秒）")
    CASE_TIMEOUT = args.case_timeout

    try:
        cases = load_cases(args.suite)
    except CaseError as e:
        print(f"[ERROR] 用例加载失败: {e}")
        return 2

    if args.only:
        want = {x.strip() for x in args.only.split(",") if x.strip()}
        cases = [c for c in cases if c["id"] in want]
        if not cases:
            print(f"[ERROR] 没有匹配的用例: {want}")
            return 2

    print(f"用例集: {args.suite}")
    print(f"共 {len(cases)} 条: {summarize(cases)}")

    if args.dry_run:
        print("\n[dry-run] 用例格式全部合法，未实际调用")
        return 0

    # 连通性检查
    try:
        with urllib.request.urlopen(f"{BASE}/health", timeout=10) as r:
            if r.status != 200:
                print(f"[ERROR] Agent API 不健康: {r.status}")
                return 2
    except Exception as e:
        print(f"[ERROR] 无法连接 Agent API ({BASE}): {e}")
        print("        请先启动: python -m src.api_view.web_main")
        return 2

    conc = max(1, args.concurrency)
    print(f"\n开始评测（EVAL_MODE={os.environ.get('EVAL_MODE')}，"
          f"并发 {conc}，单条超时 {CASE_TIMEOUT}s）…")

    t0 = time.time()
    results: list[dict] = []

    if conc == 1:
        # 串行：便于观察单条进度，适合调试
        for i, case in enumerate(cases, 1):
            try:
                results.append(run_case(case, i))
            except KeyboardInterrupt:
                print("\n[中断] 用户取消")
                break
            except Exception as e:
                results.append(_error_result(case, e))
    else:
        # 并发：用线程池。每条用例是独立 HTTP 请求 + 独立 thread_id，
        # 服务端按 thread 隔离状态，并发安全。
        from concurrent.futures import ThreadPoolExecutor, as_completed

        done = 0
        with ThreadPoolExecutor(max_workers=conc) as pool:
            futures = {
                pool.submit(run_case, case, i): case
                for i, case in enumerate(cases, 1)
            }
            try:
                for fut in as_completed(futures):
                    case = futures[fut]
                    done += 1
                    try:
                        results.append(fut.result())
                    except Exception as e:
                        print(f"    EXCEPTION [{case['id']}] "
                              f"{type(e).__name__}: {e}")
                        results.append(_error_result(case, e))
                    print(f"  --- 进度 {done}/{len(cases)} ---")
            except KeyboardInterrupt:
                print("\n[中断] 用户取消（等待已提交任务结束）")
                pool.shutdown(wait=False, cancel_futures=True)

        # 按原用例顺序排序，保证报表可复现
        order = {c["id"]: i for i, c in enumerate(cases)}
        results.sort(key=lambda r: order.get(r["id"], 999))

    elapsed = time.time() - t0
    report = build_report(results, elapsed)
    report["case_timeout_s"] = CASE_TIMEOUT
    report["concurrency"] = conc
    md, js = write_report(report, results, Path(args.out))

    print(f"\n{'=' * 60}")
    print(f"任务完成率     {report['completion_rate']:.1%} "
          f"({report['passed']}/{report['total']})")
    tsr = report["tool_success_rate"]
    if tsr is None:
        print(f"工具调用成功率 N/A（本次无工具调用）")
    else:
        print(f"工具调用成功率 {tsr:.1%} "
              f"({report['tool_calls_ok']}/{report['tool_calls_total']})")
    print(f"实体级幻觉率   {report['hallucination_rate']:.1%} "
          f"({report['hallucination_cases']}/{report['total']})")
    print(f"首 token P95   {report['latency']['ttft']['p95']:.0f}ms")
    print(f"完整响应 P95   {report['latency']['total']['p95']:.0f}ms")
    print(f"\n报表: {md}")
    print(f"      {js}")

    return 0 if report["completion_rate"] >= 0.8 else 1


if __name__ == "__main__":
    sys.exit(main())

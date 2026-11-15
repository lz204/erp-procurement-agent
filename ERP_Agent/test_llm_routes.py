"""S5 模型路由 + token 成本 单测

验证：
1. 路由表解析（含环境变量覆盖）
2. 成本估算计算正确
3. Callback 能从不同 provider 的响应结构里提取 usage
4. CostTracker 聚合正确
5. EVAL_MODE 下 temperature 归零
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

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


def test_routes() -> None:
    print("\n[1] 路由表")
    from src.agent.llm_routes import (
        DEFAULT_ROUTES,
        FALLBACK_ROUTE,
        describe_routes,
        resolve_route,
    )

    ok("5 个角色", len(DEFAULT_ROUTES) == 5, str(list(DEFAULT_ROUTES)))
    for role in ("planner", "reviewer", "executor", "extractor", "summarizer"):
        ok(f"存在角色 {role}", role in DEFAULT_ROUTES)

    ok("executor 用 qwen-plus",
       resolve_route("executor").model == "qwen-plus",
       resolve_route("executor").model)
    ok("extractor 用 qwen-turbo",
       resolve_route("extractor").model == "qwen-turbo",
       resolve_route("extractor").model)

    # 未知角色回退
    r = resolve_route("nonexistent_role")
    ok("未知角色回退", r.model == FALLBACK_ROUTE.model, r.model)

    # 环境变量覆盖
    os.environ["LLM_ROUTE_EXTRACTOR"] = "qwen-max"
    try:
        r = resolve_route("extractor")
        ok("环境变量覆盖生效", r.model == "qwen-max", r.model)
        ok("覆盖后保留原单价", r.input_price_per_1k > 0)
    finally:
        del os.environ["LLM_ROUTE_EXTRACTOR"]

    # 覆盖失效后恢复
    ok("移除覆盖后恢复", resolve_route("extractor").model == "qwen-turbo")

    desc = describe_routes()
    ok("路由说明含所有角色",
       all(r in desc for r in DEFAULT_ROUTES), desc[:100])


def test_cost() -> None:
    print("\n[2] 成本估算")
    from src.agent.llm_routes import estimate_cost

    # qwen-plus: 0.0008/千 input, 0.002/千 output
    c = estimate_cost("qwen-plus", 1000, 500)
    expect = 1000 / 1000 * 0.0008 + 500 / 1000 * 0.002
    ok("plus 1000/500 成本正确", abs(c - expect) < 1e-9, f"{c} vs {expect}")

    # qwen-turbo 更便宜
    c_plus = estimate_cost("qwen-plus", 10000, 5000)
    c_turbo = estimate_cost("qwen-turbo", 10000, 5000)
    ok("turbo 比 plus 便宜", c_turbo < c_plus, f"turbo={c_turbo} plus={c_plus}")

    # 0 token
    ok("0 token 成本为 0", estimate_cost("qwen-plus", 0, 0) == 0.0)

    # 未知模型回退
    ok("未知模型不崩", estimate_cost("unknown-model", 100, 100) >= 0)


def test_callback_usage() -> None:
    print("\n[3] Callback 解析 usage（三种 provider 结构）")
    from src.agent.token_cost import TokenCostCallback

    # 结构 1：usage_metadata（LangChain 标准）
    msg = SimpleNamespace(
        usage_metadata={"input_tokens": 120, "output_tokens": 80},
        response_metadata={"model_name": "qwen-plus"},
    )
    resp = SimpleNamespace(
        generations=[[SimpleNamespace(message=msg)]],
        llm_output={},
    )
    p, c, m = TokenCostCallback._extract_usage(resp)
    ok("usage_metadata: prompt=120", p == 120, str(p))
    ok("usage_metadata: completion=80", c == 80, str(c))
    ok("usage_metadata: model=qwen-plus", m == "qwen-plus", m)

    # 结构 2：llm_output.token_usage（OpenAI 兼容）
    resp2 = SimpleNamespace(
        generations=[],
        llm_output={
            "token_usage": {"prompt_tokens": 200, "completion_tokens": 100},
            "model_name": "qwen-turbo",
        },
    )
    p, c, m = TokenCostCallback._extract_usage(resp2)
    ok("token_usage: prompt=200", p == 200, str(p))
    ok("token_usage: completion=100", c == 100, str(c))
    ok("token_usage: model=qwen-turbo", m == "qwen-turbo", m)

    # 结构 3：无 usage（不崩，记 0）
    resp3 = SimpleNamespace(generations=[], llm_output={})
    p, c, m = TokenCostCallback._extract_usage(resp3)
    ok("无 usage 记 0", p == 0 and c == 0, f"{p}/{c}")

    # 结构 4：None 不崩
    resp4 = SimpleNamespace(generations=None, llm_output=None)
    p, c, m = TokenCostCallback._extract_usage(resp4)
    ok("None 不崩", p == 0 and c == 0)


def test_callback_record() -> None:
    print("\n[4] Callback 采集与聚合")
    from src.agent.token_cost import CostTracker, TokenCostCallback

    tracker = CostTracker()   # 不传 mongo_uri，纯内存

    # 模拟 executor 调用
    cb = TokenCostCallback(role="executor", tracker=tracker, thread_id="t-1")
    cb.on_chat_model_start({}, [], run_id="run-1")
    msg = SimpleNamespace(
        usage_metadata={"input_tokens": 1000, "output_tokens": 500},
        response_metadata={"model_name": "qwen-plus"},
    )
    resp = SimpleNamespace(generations=[[SimpleNamespace(message=msg)]],
                           llm_output={})
    cb.on_llm_end(resp, run_id="run-1")

    # 模拟 reviewer 调用
    cb2 = TokenCostCallback(role="reviewer", tracker=tracker, thread_id="t-1")
    cb2.on_chat_model_start({}, [], run_id="run-2")
    msg2 = SimpleNamespace(
        usage_metadata={"input_tokens": 2000, "output_tokens": 300},
        response_metadata={"model_name": "qwen-plus"},
    )
    resp2 = SimpleNamespace(generations=[[SimpleNamespace(message=msg2)]],
                            llm_output={})
    cb2.on_llm_end(resp2, run_id="run-2")

    s = tracker.summary("t-1")
    ok("聚合 2 次调用", s["calls"] == 2, str(s["calls"]))
    ok("prompt 合计 3000", s["promptTokens"] == 3000, str(s["promptTokens"]))
    ok("completion 合计 800", s["completionTokens"] == 800,
       str(s["completionTokens"]))
    ok("按角色拆分", set(s["byRole"]) == {"executor", "reviewer"},
       str(list(s["byRole"])))
    ok("executor 记录正确",
       s["byRole"]["executor"]["promptTokens"] == 1000)
    ok("reviewer 记录正确",
       s["byRole"]["reviewer"]["promptTokens"] == 2000)
    ok("成本累加正确", s["cost"] > 0, str(s["cost"]))

    # 不同会话隔离
    ok("不同 thread 隔离",
       tracker.summary("t-2")["calls"] == 0,
       str(tracker.summary("t-2")))


def test_eval_mode() -> None:
    print("\n[5] EVAL_MODE 温度控制")
    from src.agent.llm_routes import DEFAULT_TEMPERATURE

    # 当前进程若设了 EVAL_MODE=1，温度应为 0
    if os.getenv("EVAL_MODE") == "1":
        ok("EVAL_MODE 下温度为 0", DEFAULT_TEMPERATURE == 0.0,
           str(DEFAULT_TEMPERATURE))
    else:
        ok("非 EVAL_MODE 温度非 0", DEFAULT_TEMPERATURE > 0,
           str(DEFAULT_TEMPERATURE))
    print(f"    当前 EVAL_MODE={os.getenv('EVAL_MODE', '未设置')}, "
          f"temperature={DEFAULT_TEMPERATURE}")


def test_config_integration() -> None:
    print("\n[6] config.get_llm 集成")
    from src.agent.config import get_llm

    llm_exec = get_llm("executor")
    ok("executor 模型名", llm_exec.model_name == "qwen-plus",
       llm_exec.model_name)

    llm_ext = get_llm("extractor")
    ok("extractor 模型名", llm_ext.model_name == "qwen-turbo",
       llm_ext.model_name)

    # 默认参数是 executor
    llm_default = get_llm()
    ok("默认角色为 executor", llm_default.model_name == "qwen-plus",
       llm_default.model_name)


def main() -> int:
    test_routes()
    test_cost()
    test_callback_usage()
    test_callback_record()
    test_eval_mode()
    test_config_integration()

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if ISSUES:
        print("\n失败详情:")
        for i in ISSUES:
            print(f"  [FAIL] {i}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

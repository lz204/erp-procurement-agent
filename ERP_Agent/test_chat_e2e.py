"""端到端对话测试 —— 真实调用 LLM + MCP 工具

验证完整链路：
    用户请求 → Agent(Harness 四阶段) → MCP 工具 → Mock ERP → 真实数据 → SSE 流式返回

用法：
    python test_chat_e2e.py
    python test_chat_e2e.py "自定义问题"
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except Exception:
    pass

BASE = "http://127.0.0.1:8000"

# 测试用例：覆盖各业务域 + 关键校验
CASES = [
    {
        "name": "物料查询",
        "query": "查一下当前有哪些 EOL（停产）状态的物料，列出来",
        "expect_any": ["EOL", "GRM", "停产"],
    },
    {
        "name": "替代料推荐（核心）",
        "query": "GRM188R71C104KA01D 停产了，有什么能顶上的？请给出通过校验的替代料",
        "expect_any": ["alt_verify", "校验", "替代"],
    },
    {
        "name": "库存预警",
        "query": "现在有多少物料低于安全库存？",
        "expect_any": ["预警", "库存", "低于"],
    },
    {
        "name": "供应商分层",
        "query": "帮我看看供应商分几层，各层有多少家",
        "expect_any": ["授权代理", "原厂", "分销商"],
    },
]


def stream_chat(query: str, thread_id: str, timeout: int = 180) -> dict:
    """调用 SSE 流式接口，收集所有事件。"""
    body = json.dumps({
        "message": query,
        "thread_id": thread_id,
    }).encode()

    req = urllib.request.Request(
        f"{BASE}/api/chat/stream", data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    token = (os.environ.get("AGENT_AUTH_TOKEN") or "").strip()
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
            ) as r:
                token = (json.loads(r.read().decode()) or {}).get("token", "")
        except Exception:
            token = ""
    if token:
        req.add_header("Authorization", f"Bearer {token}")

    events: list[dict] = []
    text_parts: list[str] = []
    tool_calls: list[str] = []

    with urllib.request.urlopen(req, timeout=timeout) as resp:
        buf = ""
        for raw in resp:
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
                data = {"_raw": data_str}

            events.append({"event": evt_type, "data": data})

            if evt_type == "token":
                text_parts.append(data.get("content", ""))
            elif evt_type == "tool_start":
                tool_calls.append(data.get("name", "?"))
            elif evt_type == "error":
                return {
                    "error": data.get("message", "unknown"),
                    "events": events,
                    "text": "".join(text_parts),
                    "tools": tool_calls,
                }

    return {
        "events": events,
        "text": "".join(text_parts),
        "tools": tool_calls,
        "error": None,
    }


def main() -> int:
    PASS = 0
    FAIL = 0
    ISSUES: list[str] = []

    def ok(name: str, cond: bool, detail: str = "") -> None:
        nonlocal PASS, FAIL
        if cond:
            PASS += 1
            print(f"    OK   {name}")
        else:
            FAIL += 1
            ISSUES.append(f"{name} {detail}")
            print(f"    FAIL {name} {detail}")

    cases = CASES
    if len(sys.argv) > 1:
        cases = [{"name": "自定义", "query": sys.argv[1],
                  "expect_any": []}]

    for i, case in enumerate(cases, 1):
        print(f"\n{'=' * 60}")
        print(f"[{i}/{len(cases)}] {case['name']}")
        print(f"Q: {case['query']}")
        print("-" * 60)

        try:
            r = stream_chat(case["query"], f"e2e-{i}")
        except Exception as e:
            print(f"    ERROR {type(e).__name__}: {e}")
            FAIL += 1
            ISSUES.append(f"{case['name']} 请求失败: {e}")
            continue

        if r["error"]:
            print(f"    ERROR {r['error']}")
            FAIL += 1
            ISSUES.append(f"{case['name']} 服务端错误: {r['error']}")
            continue

        text = r["text"]
        tools = r["tools"]
        evt_types = [e["event"] for e in r["events"]]

        print(f"    事件类型: {sorted(set(evt_types))}")
        print(f"    工具调用: {tools if tools else '(无)'}")
        print(f"    回答长度: {len(text)} 字")
        if text:
            preview = text[:400].replace("\n", " ")
            print(f"    回答预览: {preview}{'...' if len(text) > 400 else ''}")

        ok("返回了回答文本", len(text) > 20, f"len={len(text)}")
        ok("调用了 MCP 工具", len(tools) > 0, f"tools={tools}")
        ok("有 done 事件", "done" in evt_types, f"events={set(evt_types)}")

        if case["expect_any"]:
            hit = any(k in text for k in case["expect_any"])
            ok(f"回答含关键词 {case['expect_any']}", hit)

        # 幻觉检查：回答里不应出现明显不属于 3C 元器件的词
        for bad in ("摩托车", "火花塞", "刹车片"):
            ok(f"无旧业务域词「{bad}」", bad not in text)

    print(f"\n{'=' * 60}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if ISSUES:
        print("\n问题:")
        for x in ISSUES:
            print(f"  [FAIL] {x}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

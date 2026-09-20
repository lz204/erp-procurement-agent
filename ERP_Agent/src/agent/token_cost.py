"""
Token 成本采集

两层设计：
1. TokenCostCallback —— LangChain callback，挂在 LLM 实例上采集每次调用的 token
2. CostTracker       —— 按会话聚合，落 MongoDB，供前端/报表读取

为什么用 callback 而不是中间件：
    中间件（AgentMiddleware）能拦截模型调用，但拿不到 usage_metadata
    的细粒度字段（prompt_tokens / completion_tokens 分开的值）。
    LangChain 的 on_llm_end 回调里 response.llm_output 和
    generations[].message.usage_metadata 才有完整数据。

⚠️ 诚实边界：
    - 采集的是 LLM 返回的 usage，如果模型不返回 usage 则记为 0（不估算）
    - 成本是【估算值】（单价按公开价目表量级），不是账单
    - 项目二用的是直接 HTTP 客户端，采集路径不同，但字段定义一致
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler

from .llm_routes import estimate_cost
from .log_utils import agent_logger


# ============================================================
# 单次调用记录
# ============================================================
@dataclass
class TokenUsage:
    model: str
    role: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: float
    cost: float
    thread_id: str = ""
    user_id: str = ""
    ts: str = ""

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "role": self.role,
            "promptTokens": self.prompt_tokens,
            "completionTokens": self.completion_tokens,
            "totalTokens": self.total_tokens,
            "latencyMs": round(self.latency_ms, 1),
            "cost": self.cost,
            "threadId": self.thread_id,
            "userId": self.user_id,
            "ts": self.ts or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }


# ============================================================
# Callback
# ============================================================
class TokenCostCallback(BaseCallbackHandler):
    """采集每次 LLM 调用的 token 与延迟。

    用法：
        cb = TokenCostCallback(role="executor", tracker=tracker)
        llm = ChatOpenAI(..., callbacks=[cb])
    """

    def __init__(self, role: str, tracker: "CostTracker | None" = None,
                 thread_id: str = "", user_id: str = ""):
        self.role = role
        self.tracker = tracker
        self.thread_id = thread_id
        self.user_id = user_id
        self._starts: dict[str, float] = {}
        self._lock = threading.Lock()

    # --- 生命周期 ---
    def on_llm_start(self, serialized: dict, prompts: list[str],
                     *, run_id: Any = None, **kwargs: Any) -> None:
        with self._lock:
            self._starts[str(run_id)] = time.time()

    def on_chat_model_start(self, serialized: dict, messages: list,
                            *, run_id: Any = None, **kwargs: Any) -> None:
        with self._lock:
            self._starts[str(run_id)] = time.time()

    def on_llm_end(self, response: Any, *, run_id: Any = None,
                   **kwargs: Any) -> None:
        started = self._starts.pop(str(run_id), None)
        latency_ms = (time.time() - started) * 1000 if started else 0.0

        # Agent 实例按用户复用，但同一用户会有多个 thread。线程身份在
        # 每次请求的 contextvar 中；回调执行时动态读取，避免把成本全部
        # 记到 user_id 名下导致 /api/cost/{thread_id} 查不到数据。
        user_id = self.user_id
        thread_id = self.thread_id
        if not thread_id or not user_id:
            try:
                from .request_context import get_thread_id, get_user_id
                thread_id = thread_id or get_thread_id()
                user_id = user_id or get_user_id()
            except Exception:
                pass

        prompt_t, completion_t, model = self._extract_usage(response)
        total = prompt_t + completion_t
        cost = estimate_cost(model, prompt_t, completion_t)

        usage = TokenUsage(
            model=model or "unknown",
            role=self.role,
            prompt_tokens=prompt_t,
            completion_tokens=completion_t,
            total_tokens=total,
            latency_ms=latency_ms,
            cost=cost,
            thread_id=thread_id,
            # P0：记录用户，用于按用户隔离成本查询
            user_id=user_id or "",
        )

        agent_logger.debug(
            f"LLM usage [{self.role}/{usage.model}] "
            f"in={prompt_t} out={completion_t} {latency_ms:.0f}ms "
            f"¥{cost:.6f}"
        )

        if self.tracker is not None:
            self.tracker.record(usage)

    def on_llm_error(self, error: BaseException, *, run_id: Any = None,
                     **kwargs: Any) -> None:
        self._starts.pop(str(run_id), None)

    # --- 解析 usage ---
    @staticmethod
    def _extract_usage(response: Any) -> tuple[int, int, str]:
        """从 LLMResult 中提取 (prompt_tokens, completion_tokens, model)。

        不同 provider 放置 usage 的位置不同，按优先级尝试：
        1. generations[].message.usage_metadata（LangChain 标准）
        2. llm_output.token_usage（OpenAI 兼容）
        3. llm_output.usage
        """
        prompt_t = completion_t = 0
        model = ""

        # 1) usage_metadata
        try:
            gens = getattr(response, "generations", None) or []
            if gens and gens[0]:
                msg = getattr(gens[0][0], "message", None)
                um = getattr(msg, "usage_metadata", None)
                if um:
                    prompt_t = int(um.get("input_tokens", 0) or 0)
                    completion_t = int(um.get("output_tokens", 0) or 0)
                    model = getattr(msg, "response_metadata", {}).get(
                        "model_name", "") or ""
        except Exception:
            pass

        # 2) llm_output.token_usage
        if prompt_t == 0 and completion_t == 0:
            out = getattr(response, "llm_output", None) or {}
            tu = out.get("token_usage") or out.get("usage") or {}
            if isinstance(tu, dict):
                prompt_t = int(tu.get("prompt_tokens", 0) or 0)
                completion_t = int(tu.get("completion_tokens", 0) or 0)
            model = model or (out.get("model_name", "") or "")

        return prompt_t, completion_t, model


# ============================================================
# 聚合与存储
# ============================================================
class CostTracker:
    """按会话聚合 token 与成本，可落 MongoDB。

    MongoDB 不可用时降级为内存聚合（不阻塞主流程）。
    """

    def __init__(self, mongo_uri: str = "", db_name: str = "erp_agent",
                 collection: str = "llm_usage"):
        self._mem: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._collection = None

        if mongo_uri:
            try:
                from pymongo import MongoClient
                client = MongoClient(mongo_uri, serverSelectionTimeoutMS=3000)
                client.admin.command("ping")
                self._collection = client[db_name][collection]
                agent_logger.info(
                    f"CostTracker: MongoDB collection {db_name}.{collection}"
                )
            except Exception as e:
                agent_logger.warning(
                    f"CostTracker: MongoDB 不可用，降级为内存聚合 ({e})"
                )

    def record(self, usage: TokenUsage) -> None:
        key = self._key(usage.thread_id, usage.user_id)
        with self._lock:
            agg = self._mem.setdefault(key, {
                "threadId": usage.thread_id or "_global",
                "userId": usage.user_id or "",
                "calls": 0,
                "promptTokens": 0,
                "completionTokens": 0,
                "cost": 0.0,
                "byRole": {},
            })
            if usage.user_id and not agg.get("userId"):
                agg["userId"] = usage.user_id
            agg["calls"] += 1
            agg["promptTokens"] += usage.prompt_tokens
            agg["completionTokens"] += usage.completion_tokens
            agg["cost"] = round(agg["cost"] + usage.cost, 6)

            role_agg = agg["byRole"].setdefault(usage.role, {
                "calls": 0, "promptTokens": 0,
                "completionTokens": 0, "cost": 0.0, "model": usage.model,
            })
            role_agg["calls"] += 1
            role_agg["promptTokens"] += usage.prompt_tokens
            role_agg["completionTokens"] += usage.completion_tokens
            role_agg["cost"] = round(role_agg["cost"] + usage.cost, 6)

        if self._collection is not None:
            try:
                self._collection.insert_one(usage.to_dict())
            except Exception as e:
                agent_logger.warning(f"CostTracker 写入失败（不影响主流程）: {e}")

    @staticmethod
    def _key(thread_id: str, user_id: str | None) -> str:
        """内存聚合键：用户 + 线程，避免不同用户误用同一 thread_id 时串账。"""
        tid = thread_id or "_global"
        if user_id:
            return f"{user_id}::{tid}"
        return tid

    def summary(self, thread_id: str = "",
                user_id: str | None = None) -> dict:
        """读取某会话的聚合结果（传入 user_id 时只返回该用户的记录）。"""
        key = self._key(thread_id, user_id)
        with self._lock:
            agg = self._mem.get(key)
            # 兼容升级前的内存记录（没有用户前缀）。
            if agg is None and user_id:
                legacy = self._mem.get(thread_id or "_global")
                if legacy and legacy.get("userId") in ("", user_id):
                    agg = legacy
            return dict(agg) if agg else {
                "threadId": thread_id or "_global",
                "userId": user_id or "", "calls": 0,
                "promptTokens": 0,
                "completionTokens": 0, "cost": 0.0, "byRole": {},
            }

    def all_summaries(self, user_id: str | None = None) -> list[dict]:
        """读取全部聚合结果；传 user_id 时只返回该用户的（P0 隔离）。"""
        with self._lock:
            items = [dict(v) for v in self._mem.values()]
        if user_id is None:
            return items
        return [v for v in items if v.get("userId") == user_id]


# 全局单例（Agent 与 API 层共享）
_tracker: CostTracker | None = None


def get_tracker() -> CostTracker:
    global _tracker
    if _tracker is None:
        from .config import MONGODB_DB_NAME, MONGODB_URI
        _tracker = CostTracker(MONGODB_URI, MONGODB_DB_NAME)
    return _tracker


def make_callback(role: str, thread_id: str = "",
                  user_id: str = "") -> TokenCostCallback:
    """创建绑定了全局 tracker 的 callback。"""
    return TokenCostCallback(role=role, tracker=get_tracker(),
                             thread_id=thread_id, user_id=user_id)

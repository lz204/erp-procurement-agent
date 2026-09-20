"""
AgentLoader 单例（多租户隔离版）

P0 变更：
1. 按用户隔离 Agent —— 每个 user_id 有独立的 Agent 实例，
   上下文（ProcurementContext）绑定真实用户，不再是固定 default_user
2. 会话归属查询 —— get_thread_owner(thread_id) 用于接口的资源归属校验
3. 已移除全局兼容 Agent 访问器，get_agent 必须传 user_id

设计说明：
    - checkpointer 和 store 是共享的（按 thread_id / namespace 隔离数据）
    - 每个用户的 Agent 有自己的上下文注入中间件实例，
      避免"全局单例串用户"
    - Agent 实例按用户懒加载、缓存
"""
import asyncio
import uuid
from typing import Optional
from datetime import datetime

from ..agent.log_utils import web_logger
from ..agent.schema import ProcurementContext
from .web_config import get_db


class AgentLoader:
    """Agent 加载器单例 - 管理 Agent 生命周期（按用户隔离）."""

    _instance: Optional['AgentLoader'] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True
        self._agents: dict[str, object] = {}   # user_id → Agent
        self._checkpointer = None
        self._store = None
        self._mongo_client = None
        web_logger.info("AgentLoader initialized (multi-tenant)")

    async def initialize(self):
        """初始化共享存储（checkpointer / store），不创建具体用户的 Agent。"""
        if self._checkpointer is not None:
            return

        web_logger.info("Initializing shared storage...")
        try:
            from langgraph.checkpoint.mongodb import MongoDBSaver
            from .mongodb_store import MongoDBStore
            from .web_config import MONGODB_URI, MONGODB_DB_NAME

            from pymongo import MongoClient
            self._mongo_client = MongoClient(MONGODB_URI)
            self._checkpointer = MongoDBSaver(self._mongo_client)
            self._store = MongoDBStore(
                uri=MONGODB_URI,
                db_name=MONGODB_DB_NAME,
                collection_name="langgraph_store",
            )
            # 线程归属依赖 conversations.thread_id 唯一：先到先得，防止同一
            # thread_id 被插入两条不同 user_id 的记录（归属校验被绕过）。
            try:
                from .web_config import get_db
                await get_db().conversations.create_index(
                    "thread_id", unique=True)
            except Exception as index_err:
                web_logger.warning(
                    f"Could not create unique conversation index: {index_err}")
            web_logger.info("Shared storage initialized")
        except Exception as e:
            web_logger.error(f"Failed to initialize storage: {e}")
            raise

    async def get_agent(self, user_id: str, username: str = ""):
        """获取（或创建）指定用户的 Agent 实例。"""
        if not user_id:
            raise ValueError("get_agent requires an authenticated user_id")
        await self.initialize()
        if user_id in self._agents:
            return self._agents[user_id]

        # 每次创建 Agent 时只加载该 user_id 命名空间下的偏好与记忆。
        from ..agent.main_agent import create_main_agent, precompute_agent_context
        try:
            context = await precompute_agent_context(
                user_id=user_id,
                username=username or user_id,
                store=self._store,
            )
        except Exception as e:
            web_logger.warning(
                f"Failed to load preferences for {user_id}: {e}")
            context = ProcurementContext(
                user_id=user_id,
                username=username or user_id,
            )
        agent = create_main_agent(
            user_context=context,
            checkpointer=self._checkpointer,
            store=self._store,
        )
        self._agents[user_id] = agent
        web_logger.info(f"Agent created for user: {user_id}")
        return agent

    def create_config(self, thread_id: str) -> dict:
        """创建 LangGraph 运行配置"""
        return {
            "configurable": {
                "thread_id": thread_id,
            }
        }

    def generate_thread_id(self) -> str:
        """生成新的会话线程ID"""
        return str(uuid.uuid4())

    async def get_thread_owner(self, thread_id: str) -> Optional[str]:
        """查询会话归属用户（用于资源归属校验）。"""
        db = get_db()
        doc = await db.conversations.find_one({"thread_id": thread_id})
        if doc is None:
            return None
        return doc.get("user_id")

    async def claim_conversation(self, thread_id: str, user_id: str,
                                 title: str = "新对话") -> bool:
        """原子地绑定 thread_id → user_id；已被别人占用返回 False。

        - 新线程第一次请求时立刻落库，不能等到流结束或中断后才保存，
          否则会话在中断期间没有归属，恢复接口无法校验，甚至可能被
          知道 thread_id 的其他用户读到 display_messages。
        - conversations.thread_id 上有唯一索引；并发抢占时只有一个成功。
        - 新抢占的 thread_id 如果残留旧的孤立展示消息/checkpoint，先清理，
          防止历史数据串到新用户。
        """
        db = get_db()
        existing = await db.conversations.find_one({"thread_id": thread_id})
        if existing is not None:
            return existing.get("user_id") == user_id

        now = datetime.now().isoformat()
        try:
            await db.conversations.insert_one({
                "thread_id": thread_id,
                "user_id": user_id,
                "title": title or "新对话",
                "created_at": now,
                "updated_at": now,
            })
        except Exception as e:
            if e.__class__.__name__ == "DuplicateKeyError":
                return await self.get_thread_owner(thread_id) == user_id
            raise

        # 该 thread_id 此前没有归属记录：清理可能存在的孤立数据。
        await db.display_messages.delete_many({"thread_id": thread_id})
        await db.harness_traces.delete_many({"thread_id": thread_id})
        if self._checkpointer is not None:
            try:
                await asyncio.to_thread(
                    self._checkpointer.delete_thread, thread_id)
            except Exception as e:
                web_logger.warning(
                    f"Failed to clear orphan checkpoints for {thread_id}: {e}")
        return True

    async def save_display_messages(self, thread_id: str, messages: list,
                                    user_id: Optional[str] = None) -> bool:
        """保存前端展示消息到 MongoDB（传入 user_id 时校验归属）。"""
        db = get_db()
        if user_id is not None:
            owner = await self.get_thread_owner(thread_id)
            if owner != user_id:
                web_logger.warning(
                    f"Refusing to save messages for unowned thread {thread_id}")
                return False
        await db.display_messages.update_one(
            {"thread_id": thread_id},
            {"$set": {"messages": messages, "user_id": user_id or "",
                      "updated_at": datetime.now().isoformat()}},
            upsert=True,
        )
        return True

    async def get_display_messages(self, thread_id: str,
                                   user_id: Optional[str] = None) -> list:
        """获取前端展示消息（传入 user_id 时校验归属）。"""
        db = get_db()
        if user_id is not None:
            owner = await self.get_thread_owner(thread_id)
            if owner != user_id:
                return []
        doc = await db.display_messages.find_one({"thread_id": thread_id})
        return doc.get("messages", []) if doc else []

    async def save_conversation(self, thread_id: str, user_id: str, title: str = "新对话"):
        """更新已归属会话的标题（绝不改变 user_id 归属）。"""
        db = get_db()
        await db.conversations.update_one(
            {"thread_id": thread_id, "user_id": user_id},
            {"$set": {"title": title, "updated_at": datetime.now().isoformat()}},
        )

    async def get_conversations(self, user_id: str) -> list:
        """获取用户的会话列表"""
        db = get_db()
        cursor = db.conversations.find({"user_id": user_id}).sort("updated_at", -1)
        conversations = []
        async for doc in cursor:
            doc["_id"] = str(doc["_id"])
            conversations.append(doc)
        return conversations

    async def delete_conversation(self, thread_id: str,
                                  user_id: Optional[str] = None) -> bool:
        """删除会话及其 checkpoint（调用方必须先做归属校验）。"""
        db = get_db()
        if user_id is not None:
            owner = await self.get_thread_owner(thread_id)
            if owner != user_id:
                return False
        await db.conversations.delete_one({"thread_id": thread_id})
        await db.display_messages.delete_one({"thread_id": thread_id})
        await db.harness_traces.delete_one({"thread_id": thread_id})
        # 仅删展示消息不够：LangGraph checkpoint 里仍有旧对话，重新使用
        # 同一个 thread_id 会继续旧上下文。必须同时清理。
        if self._checkpointer is None:
            try:
                await self.initialize()
            except Exception as e:
                web_logger.warning(
                    f"Cannot initialize checkpointer before delete: {e}")
        if self._checkpointer is not None:
            try:
                await asyncio.to_thread(
                    self._checkpointer.delete_thread, thread_id)
            except Exception as e:
                web_logger.warning(
                    f"Failed to delete checkpoints for {thread_id}: {e}")
        return True

    async def save_harness_trace(self, thread_id: str, trace: list,
                                 user_id: Optional[str] = None):
        """保存 Harness 阶段流转 trace 到 MongoDB（可观测/审计）"""
        db = get_db()
        if user_id is not None:
            owner = await self.get_thread_owner(thread_id)
            if owner != user_id:
                return False
        await db.harness_traces.update_one(
            {"thread_id": thread_id},
            {"$set": {"trace": trace, "user_id": user_id or "",
                      "updated_at": datetime.now().isoformat()}},
            upsert=True,
        )
        return True


# 全局单例
agent_loader = AgentLoader()

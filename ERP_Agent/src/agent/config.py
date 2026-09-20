"""
全局配置模块
LLM、Store、Checkpointer、沙箱连接参数
"""
import os
from langchain_openai import ChatOpenAI
from .env_utils import get_env, get_env_int
from .llm_routes import (
    DEFAULT_TEMPERATURE,
    EVAL_MODE,
    describe_routes,
    resolve_route,
)

# ============ LLM 配置 ============
LLM_MODEL = get_env("LLM_MODEL", "qwen-plus")
LLM_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
LLM_API_KEY = get_env("DASHSCOPE_API_KEY", "")
LLM_TEMPERATURE = DEFAULT_TEMPERATURE
LLM_MAX_TOKENS = 4096


def get_llm(role: str = "executor") -> ChatOpenAI:
    """获取 LLM 实例（通义千问 OpenAI 兼容接口）。

    Args:
        role: 任务角色，决定用哪个模型（见 llm_routes.DEFAULT_ROUTES）
              planner / reviewer / executor / extractor / summarizer

    ⚠️ 这是【按任务类型路由】，不是智能路由：
       规划/评审用强模型，抽取/摘要用便宜的。规则明确、可预测。

    ⚠️ 不要对同一个 role 反复调用创建实例 —— 虽然 ChatOpenAI 无状态，
       但每次创建都会新建 httpx 连接池。Agent 侧应在组装时创建一次并复用。
    """
    route = resolve_route(role)
    return ChatOpenAI(
        model=route.model,
        base_url=LLM_BASE_URL,
        api_key=LLM_API_KEY,
        temperature=LLM_TEMPERATURE,
        max_tokens=LLM_MAX_TOKENS,
    )


# ============ MongoDB 配置 ============
MONGODB_URI = get_env("MONGODB_URI", "mongodb://localhost:27017")
MONGODB_DB_NAME = get_env("MONGODB_DB_NAME", "erp_agent")

# ============ MCP Server 配置 ============
MCP_SERVER_URL = get_env("MCP_SERVER_URL", "http://localhost:9000")
MCP_SSE_URL = f"{MCP_SERVER_URL}/sse"

# ============ 自建 Mock ERP 配置 ============
# 本地推荐编排工具 alternative_recommend 直接调 mock-erp 的 /api/alternatives/recommend
ERP_BASE_URL = get_env("ERP_BASE_URL", "http://127.0.0.1:8081")

# ============ 沙箱配置 ============
SANDBOX_IMAGE = get_env("SANDBOX_IMAGE", "python:3.11-slim")#Docker 镜像名称，具体是 Python 3.11 的 slim（精简）版本
SANDBOX_WORK_DIR = "/workspace"
SANDBOX_SKILLS_DIR = "/skills"
SANDBOX_MEMORIES_DIR = "/memories"

# ============ Store 命名空间 ============
SKILLS_STORE_NAMESPACE = ("persisted-skills",)
PREFERENCES_STORE_NAMESPACE = ("user-preferences",)

# ============ Agent 配置 ============
MAX_MODEL_CALLS = get_env_int("MAX_MODEL_CALLS", 50)
MAX_TOOL_CALLS = get_env_int("MAX_TOOL_CALLS", 30)
SUMMARIZATION_THRESHOLD = 0.85  # 85% 上下文窗口时触发摘要

# ============ 中断配置 ============
# P0：所有写操作都必须经 HITL 审批，不能只拦订单创建/更新。
# 这些工具在真正执行前会被 LangGraph 暂停，等用户批准后才继续。
# 同时 mock-erp 侧对写接口强制校验 X-Approval-Id，
# 这样直接调 MCP/REST 也无法绕过审批。
INTERRUPT_ON_TOOLS = {
    # 订单域
    "order_create": {"allowed_decisions": ["approve", "reject"]},
    "order_update": {"allowed_decisions": ["approve", "reject"]},
    "order_update_status": {"allowed_decisions": ["approve", "reject"]},
    # 替代料域
    "alt_save": {"allowed_decisions": ["approve", "reject"]},
    # 库存域
    "inventory_inbound": {"allowed_decisions": ["approve", "reject"]},
    "inventory_outbound": {"allowed_decisions": ["approve", "reject"]},
    # 供应商域
    "supplier_create": {"allowed_decisions": ["approve", "reject"]},
    "supplier_update_status": {"allowed_decisions": ["approve", "reject"]},
    # 物料域
    "part_create": {"allowed_decisions": ["approve", "reject"]},
}

# 写操作工具集合（供中间件/测试复用）
WRITE_TOOLS = set(INTERRUPT_ON_TOOLS.keys())

# 服务间认证 token（agent 后端 → mock-erp 登记审批）
SERVICE_TOKEN = (
    get_env("SERVICE_TOKEN", "dev-service-token") or "dev-service-token"
)

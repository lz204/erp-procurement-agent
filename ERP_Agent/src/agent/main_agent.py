"""
主入口：create_main_agent() + precompute_agent_context()
DeepAgent 核心组装 — 严格遵循 Harness Engineering 架构
"""
import os
import fnmatch
from typing import Optional
from pathlib import Path

from deepagents import create_deep_agent, RubricMiddleware
from deepagents.backends import CompositeBackend, StoreBackend
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
)

from .backends.custom_opensandbox import DockerSandboxBackend
from .backends.no_code_backend import NoCodeExecutionBackend
from .backends.sandbox_holder import (
    sandbox_labels_for_user,
    sandbox_name_for_user,
)

from .config import (
    get_llm, MONGODB_URI, MONGODB_DB_NAME,
    SKILLS_STORE_NAMESPACE, INTERRUPT_ON_TOOLS,
    MAX_MODEL_CALLS, MAX_TOOL_CALLS,
)
from .schema import ProcurementContext
from .log_utils import agent_logger
from .memory.prompts import MAIN_SYSTEM_PROMPT
from .path_safety import UnsafePathError, user_skills_dir

# 项目路径
PROJECT_ROOT = Path(__file__).parent.parent.parent
SKILLS_DIR = PROJECT_ROOT / "src" / "skills"
MEMORY_DIR = Path(__file__).parent / "memory"

# 已创建的按用户沙箱（user_id → backend），避免重复创建容器
_USER_SANDBOXES: dict[str, object] = {}


def _user_sandbox_name(user_id: str) -> str:
    """按用户生成容器名（净化前缀 + user_id 哈希，避免碰撞/串沙箱）。"""
    return sandbox_name_for_user(user_id)


def _ensure_user_sandbox(user_id: str):
    """获取或创建该用户的加固沙箱容器（P0：按用户隔离 + 加固）。

    - 容器名：erp-sandbox-<safe>-<user_hash>
    - 加固配置来自 SandboxConfig（read_only / cap_drop ALL /
      network none / mem/cpu/pids 限制 / seccomp / no-new-privileges）
    - 安全创建失败直接抛错（不回退到未加固容器）
    """
    if user_id in _USER_SANDBOXES:
        return _USER_SANDBOXES[user_id]

    from .backends.sandbox_setup import SandboxConfig, create_secure_sandbox

    name = _user_sandbox_name(user_id)
    cfg = SandboxConfig(
        name=name,
        runtimes=[],
        labels=sandbox_labels_for_user(user_id),
    )
    sandbox = create_secure_sandbox(cfg)
    _USER_SANDBOXES[user_id] = sandbox
    agent_logger.info(f"Per-user sandbox ready: {name} (user={user_id})")
    return sandbox


def _upload_project_to_sandbox(sandbox):
    """
    将项目文件上传到沙箱 /workspace/src/ 目录，搭建 1:1 开发环境。
    跳过 node_modules / .git / __pycache__ / .next 等无关目录。

    P0 安全：同时排除密钥与敏感数据文件 ——
    绝不能把 .env（含 API Key）、数据库、日志、报告、密钥文件上传到沙箱。
    """
    skip_patterns = [
        ".git", "__pycache__", "node_modules", ".next", ".venv",
        ".eggs", "*.pyc", "*.pyo", ".DS_Store", ".docker",
        "*.png", "*.jpg", "*.jpeg", "*.gif",  # 生成物不传
        # ---- P0：敏感文件/目录（绝不上传沙箱）----
        ".env", ".env.*", ".dev_token", ".download_secret",
        ".service_token", ".envrc", ".netrc", ".ssh", ".aws",
        "*.db", "*.sqlite", "*.sqlite3",
        "*.log", "*.out.log", "*.err.log",
        "*.pem", "*.key", "*.p12", "*.pfx", "*.crt", "*.der",
        "id_rsa", "id_rsa.*", "id_ed25519", "id_ed25519.*",
        "*_history", ".bash_history", "credentials", "credentials.*",
        "secrets", "secrets.*",
        "reports", "download", "mock-erp", "eval", "docs",
        "large_tool_results", "var", "_tmp",
    ]

    def _should_skip(rel_path: str) -> bool:
        # 白名单：沙箱只需要源码与依赖清单，其他文件一律不传。
        if rel_path != "requirements.txt" and not rel_path.startswith(
            ("src/agent/", "src/mcp_server/", "src/skills/",
             "src/api_view/")
        ) and rel_path != "src/__init__.py":
            return True
        for pattern in skip_patterns:
            if fnmatch.fnmatch(rel_path, pattern):
                return True
            parts = rel_path.replace("\\", "/").split("/")
            for part in parts:
                if fnmatch.fnmatch(part, pattern):
                    return True
        return False

    remote_dir = "/workspace/src"
    try:
        sandbox.execute(f"mkdir -p '{remote_dir}'")

        # 逐文件写入：只读根 + tmpfs 的沙箱里 Docker put_archive 不能可靠工作，
        # 而且逐文件路径可控，避免归档内路径穿越。
        file_count = 0
        total_bytes = 0
        # 只遍历源码白名单目录，避免扫描 frontend/node_modules、.next 等
        # 巨大目录（之前一次上传会扫描几十秒），也杜绝把其他目录带进沙箱。
        candidates = []
        for rel_dir in ("src/agent", "src/mcp_server",
                        "src/skills", "src/api_view"):
            dir_path = PROJECT_ROOT / rel_dir
            if dir_path.exists():
                candidates.extend(dir_path.rglob("*"))
        for rel_file in ("src/__init__.py", "requirements.txt"):
            file_path = PROJECT_ROOT / rel_file
            if file_path.is_file():
                candidates.append(file_path)

        for file_path in sorted(candidates):
            if not file_path.is_file() or file_path.is_symlink():
                continue
            rel = str(file_path.relative_to(PROJECT_ROOT)).replace("\\", "/")
            if _should_skip(rel):
                continue
            data = file_path.read_bytes()
            sandbox.write_file(f"{remote_dir}/{rel}", data)
            file_count += 1
            total_bytes += len(data)

        agent_logger.info(
            f"Project uploaded to sandbox: {remote_dir} "
            f"({file_count} files, {total_bytes} bytes)"
        )
        return True
    except Exception as e:
        agent_logger.warning(f"Project upload to sandbox failed (non-fatal): {e}")
        return False


def _load_skills_prompt(skills_dir: Path,
                        extra_dirs: list[Path] | None = None) -> str:
    """
    手动加载所有 SKILL.md 文件内容，拼接为提示词段落。
    解决框架内置 skills 加载器无法解析含中文/空格路径的问题。
    """
    skill_sections = []
    for root in [skills_dir, *(extra_dirs or [])]:
        if not root.exists():
            continue
        for skill_md in sorted(root.rglob("SKILL.md")):
            try:
                content = skill_md.read_text(encoding="utf-8").strip()
                if content:
                    # 用相对路径作为技能标识
                    rel_path = str(skill_md.relative_to(root))
                    skill_sections.append(f"### Skill: {rel_path}\n{content}")
            except Exception as e:
                agent_logger.warning(f"Failed to load skill {skill_md}: {e}")

        # 也加载独立的 .md 技能文件（非 SKILL.md）
        for md_file in sorted(root.rglob("*.md")):
            if md_file.name == "SKILL.md":
                continue  # 已处理
            try:
                content = md_file.read_text(encoding="utf-8").strip()
                if content and len(content) > 20:
                    rel_path = str(md_file.relative_to(root))
                    skill_sections.append(f"### Skill: {rel_path}\n{content}")
            except Exception:
                pass

    if not skill_sections:
        return ""

    # 构建技能摘要列表（name + description）
    import re as _re
    skill_summary = []
    for section in skill_sections:
        name_match = _re.search(r"name: (\S+)", section)
        desc_match = _re.search(r"description: (.+)", section)
        name = name_match.group(1) if name_match else "?"
        desc = desc_match.group(1) if desc_match else ""
        if name not in ("skill-name", "str", "?"):
            skill_summary.append(f"- **{name}**: {desc}")

    summary_block = "\n".join(skill_summary) if skill_summary else ""

    return (
        "\n\n---\n\n"
        "## 可用技能 (Skills)\n\n"
        "以下技能已加载到当前用户的沙箱 **/skills/** 目录，可通过沙箱执行：\n\n"
        + (summary_block + "\n\n---\n\n" if summary_block else "")
        + "\n\n".join(skill_sections)
    )


def _load_memory_prompt(memory_dir: Path) -> str:
    """从宿主机读取 AGENTS.md 并注入系统提示词。

    不能把宿主机绝对路径交给 deepagents 的 ``memory=[...]``：
    MemoryMiddleware 会通过 agent backend（当前是 Docker 沙箱）读取该路径，
    宿主机路径在沙箱里不可见，启动后会报 permission_denied。
    """
    agents_md = memory_dir / "AGENTS.md"
    if not agents_md.exists():
        return ""
    try:
        content = agents_md.read_text(encoding="utf-8").strip()
    except Exception as e:
        agent_logger.warning(f"Failed to load memory {agents_md}: {e}")
        return ""
    if not content:
        return ""
    return f"\n\n<agent_memory>\n{content}\n</agent_memory>\n"


async def precompute_agent_context(
    user_id: str = "default_user",
    username: str = "用户",
    store=None,
) -> ProcurementContext:
    """
    预计算 Agent 上下文

    从 Store 加载用户历史偏好，构造完整的 ProcurementContext。
    如果 Store 不可用则使用默认值。
    """
    preferences = {}

    if store is not None:
        try:
            namespace = ("user-preferences", user_id)
            items = store.search(namespace)
            for item in items:
                if item.key == "preferences" and isinstance(item.value, dict):
                    preferences.update(item.value)
            if preferences:
                agent_logger.info(f"Loaded preferences for {user_id}: {list(preferences.keys())}")
        except Exception as e:
            agent_logger.warning(f"Failed to load preferences: {e}")

    return ProcurementContext(
        user_id=user_id,
        username=username,
        preferences=preferences,
    )


def create_main_agent(
    user_context: Optional[ProcurementContext] = None,
    checkpointer=None,
    store=None,
):
    """
    创建主 Agent 实例

    组装顺序（严格遵循文档）：
    1. LLM（通义千问 qwen-plus）
    2. CompositeBackend 三层路由（default=sandbox, /memories/=Store, /persisted-skills/=Store）
    3. 工具加载（MCP + chart + web_search + hitl）
    4. 子Agent配置（YAML声明式）
    5. 中间件栈（7自定义 + 框架内置）
    6. 创建 Agent

    Args:
        user_context: 用户上下文（含偏好）
        checkpointer: LangGraph checkpointer（会话持久化）
        store: LangGraph store（跨会话存储）

    Returns:
        CompiledStateGraph - 可执行的 Agent 图
    """
    if user_context is None:
        user_context = ProcurementContext()

    agent_logger.info(f"Creating main agent for user: {user_context.user_id}")

    # ===== 1. LLM（按角色路由 + token 成本采集）=====
    # executor 是主执行链路；reviewer 是评审 grader。
    # 两个角色的 token 都会经 TokenCostCallback 记到同一会话下。
    from .token_cost import make_callback

    llm = get_llm("executor")
    llm.callbacks = [make_callback("executor",
                                   user_id=user_context.user_id)]
    reviewer_llm = get_llm("reviewer")
    reviewer_llm.callbacks = [
        make_callback("reviewer", user_id=user_context.user_id)
    ]
    agent_logger.info("LLM routing: executor=qwen-plus, reviewer=qwen-plus")

    # ===== 2. Backend - CompositeBackend 三层路由 =====
    # 默认后端：Docker 沙箱（代码执行隔离）
    #
    # P0：
    # 1. 不再使用共享的固定容器 erp-sandbox —— 改为按用户创建的加固容器
    #    （read_only / cap_drop ALL / network none / 资源限制 / seccomp）。
    #    多个用户共用一个容器会互相看到文件、互相影响。
    # 2. 沙箱不可用时【不再回退到 LocalShellBackend】。
    #    改为 NoCodeExecutionBackend：代码执行类工具直接失败，
    #    Agent 仍可对话和用 MCP 工具读 ERP 数据。
    user_skill_dir = None
    try:
        user_skill_dir = user_skills_dir(user_context.user_id, create=True)
    except UnsafePathError as e:
        agent_logger.warning(f"Cannot resolve user skills dir: {e}")

    try:
        sandbox_backend = _ensure_user_sandbox(user_context.user_id)
        agent_logger.info(
            f"Using per-user Docker sandbox: {sandbox_backend.container_name}")

        # ===== 沙箱初始化：创建目录 + 上传项目文件 =====
        try:
            sandbox_backend.execute(
                "mkdir -p /workspace/charts /workspace/output /workspace/data /skills"
            )
            agent_logger.info("Sandbox directories created")

            # 上传整个项目文件到沙箱 /workspace/src/（已排除密钥/数据库/日志）
            _upload_project_to_sandbox(sandbox_backend)

            # 用户自己安装的技能只恢复到该用户的容器（不写公共技能库）。
            if user_skill_dir is not None and any(user_skill_dir.iterdir()):
                sandbox_backend.upload_directory(
                    str(user_skill_dir), "/skills")
                agent_logger.info(
                    f"User skills restored to sandbox /skills for "
                    f"{user_context.user_id}")
        except Exception as init_err:
            agent_logger.warning(f"Sandbox initialization error (non-fatal): {init_err}")

        # 注册沙箱到持有器（P0：按用户隔离）
        from .backends.sandbox_holder import set_sandbox
        set_sandbox(sandbox_backend, user_id=user_context.user_id)
    except Exception as e:
        agent_logger.warning(
            f"Docker sandbox unavailable ({e}); code execution disabled "
            f"(NOT falling back to LocalShell for security)")
        sandbox_backend = NoCodeExecutionBackend()
        from .backends.sandbox_holder import clear_sandbox
        clear_sandbox(user_id=user_context.user_id)

    def backend_factory(rt):
        """后端工厂：根据路径路由到不同后端"""
        routes = {}
        if store is not None:
            routes["/memories/"] = StoreBackend(
                namespace=lambda _rt: (user_context.user_id,),
            )
            routes["/persisted-skills/"] = StoreBackend(
                namespace=lambda _rt: (
                    *SKILLS_STORE_NAMESPACE, user_context.user_id),
            )
        return CompositeBackend(
            default=sandbox_backend,
            routes=routes,
        )

    # ===== 3. 加载工具 =====
    from .tools.mcp_client import load_mcp_tools_sync
    from .tools.chart_generator import generate_chart
    from .tools.web_search import web_search
    from .tools.web_fetch import web_fetch, install_skill
    from .tools.hitl_tools import request_order_info
    from .tools.download_sandbox_file import download_sandbox_file, list_sandbox_files
    from .tools.document_generator import generate_document, generate_table_report
    from .tools.alternative_recommend import alternative_recommend

    mcp_tools = load_mcp_tools_sync()
    custom_tools = [generate_chart, web_search, web_fetch, install_skill, request_order_info,
                    download_sandbox_file, list_sandbox_files,
                    generate_document, generate_table_report, alternative_recommend]
    all_tools = mcp_tools + custom_tools

    agent_logger.info(
        f"Tools loaded: {len(mcp_tools)} MCP + {len(custom_tools)} custom = {len(all_tools)} total"
    )

    # ===== 4. 加载子Agent配置 =====
    from .subagents.loader import load_subagent_configs, resolve_subagent_tools, get_delegation_context_prompt
    subagent_configs = load_subagent_configs()
    subagents = resolve_subagent_tools(subagent_configs, all_tools)
    # 生成委派上下文协议（注入主 Agent 提示词）
    delegation_prompt = get_delegation_context_prompt(subagent_configs)

    # ===== 5. 组装中间件栈 =====
    # 自定义中间件
    from .middlewares.sandbox_health import SandboxHealthMiddleware
    from .middlewares.context_injection import ContextInjectionMiddleware
    from .middlewares.skills_sync import SkillsSyncMiddleware
    from .middlewares.user_skills_restore import UserSkillsRestoreMiddleware
    from .middlewares.tools_summarization import ToolsSummarizationMiddleware
    from .middlewares.memory_update import MemoryUpdateMiddleware
    from .middlewares.sandbox_breaker import SandboxCircuitBreakerMiddleware
    # Harness 阶段状态机 + 评审器（真 Harness 架构核心）
    from .harness import HarnessPhaseMiddleware, load_harness_config

    # 读取 Harness DSL 配置中的评审迭代上限
    _harness_config = load_harness_config()
    _review_cfg = _harness_config.get("review", {}) if isinstance(_harness_config, dict) else {}
    _review_max_iterations = _review_cfg.get("max_iterations", 3)

    # 注意：create_deep_agent 内部已自动添加：
    # - SummarizationMiddleware（自动摘要 + compact_conversation 工具）
    # - FilesystemMiddleware, SkillsMiddleware, SubAgentMiddleware
    # - TodoListMiddleware, PatchToolCallsMiddleware, MemoryMiddleware
    # 我们只需添加自定义中间件 + 调用限制
    middlewares = [
        # --- 自定义中间件（执行顺序 1→7）---
        SandboxHealthMiddleware(),                                    # 1. 沙箱健康检查
        HarnessPhaseMiddleware(),                                     # 2. 阶段状态机 + rubric 注入
        ContextInjectionMiddleware(user_context=user_context),        # 3. 用户上下文注入
        SkillsSyncMiddleware(skills_dir=SKILLS_DIR, sandbox_backend=sandbox_backend),  # 4. 技能同步
        UserSkillsRestoreMiddleware(store=store, user_id=user_context.user_id),  # 5. 技能恢复
        ToolsSummarizationMiddleware(),                               # 6. 摘要监控
        MemoryUpdateMiddleware(store=store, user_id=user_context.user_id),      # 7. 偏好提取
        SandboxCircuitBreakerMiddleware(failure_threshold=3, recovery_timeout=60),  # 8. 熔断器
        # --- Harness 评审器（RubricMiddleware）---
        # 收到 rubric 后，grader 子Agent 结构化产出 satisfied/needs_revision/failed，
        # needs_revision 时自动打回模型重做，形成真实 Review 回路（非 prompt 软约束）
        # 用 reviewer_llm（独立的 callback，token 单独统计到 reviewer 角色）
        RubricMiddleware(model=reviewer_llm, max_iterations=_review_max_iterations),
        # --- 框架内置中间件（调用限制）---
        ModelCallLimitMiddleware(run_limit=MAX_MODEL_CALLS),          # 模型调用上限
        ToolCallLimitMiddleware(run_limit=MAX_TOOL_CALLS),            # 工具调用上限
    ]

    # ===== 6. 构建系统提示词 =====
    system_prompt = MAIN_SYSTEM_PROMPT.format(
        user_id=user_context.user_id,
        username=user_context.username,
        preferences=str(user_context.preferences) if user_context.preferences else "无特殊偏好",
    )
    # 注入子Agent委派上下文协议
    if delegation_prompt:
        system_prompt += delegation_prompt

    # ===== 6.5 手动加载 Skill 内容注入提示词 =====
    # 框架内置 skills 加载器无法解析含中文/空格的路径，改为手动加载
    skills_prompt = _load_skills_prompt(
        SKILLS_DIR,
        extra_dirs=[user_skill_dir] if user_skill_dir is not None else None,
    )
    if skills_prompt:
        system_prompt += skills_prompt
        agent_logger.info(f"Skills loaded into prompt from {SKILLS_DIR}")

    # ===== 6.6 从宿主机注入 AGENTS.md 长期记忆 =====
    memory_prompt = _load_memory_prompt(MEMORY_DIR)
    if memory_prompt:
        system_prompt += memory_prompt
        agent_logger.info(f"Memory loaded into prompt from {MEMORY_DIR / 'AGENTS.md'}")

    # ===== 7. 创建 Agent =====
    # ❌ 不传 skills 参数（框架内置 SkillsMiddleware 无法处理含中文路径）
    # ✅ Skills 通过 _load_skills_prompt 注入 system_prompt + SkillsSyncMiddleware 同步到沙箱
    agent = create_deep_agent(
        model=llm,
        tools=all_tools,
        system_prompt=system_prompt,
        middleware=middlewares,
        subagents=subagents if subagents else None,
        skills=None,
        # 不传宿主机绝对路径给框架的 memory 参数（它会经沙箱 backend 读取导致
        # permission_denied）；AGENTS.md 已在上方注入 system_prompt。
        backend=backend_factory,
        interrupt_on=INTERRUPT_ON_TOOLS,
        checkpointer=checkpointer,
        store=store,
        name="procurement-main-agent",
    )

    agent_logger.info(
        f"Main agent created: {len(all_tools)} tools, "
        f"{len(subagents)} subagents, {len(middlewares)} middlewares"
    )
    return agent

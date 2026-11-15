"""Agent 侧依赖完整性检查

区分【必需】和【可选】，只对必需项判定失败。
"""
import importlib
import sys

REQUIRED = {
    "fastmcp": "MCP Server",
    "langchain": "Agent 框架",
    "langchain_core": "LangChain 核心",
    "langchain_openai": "LLM 接入",
    "langgraph": "状态图引擎",
    "deepagents": "DeepAgent 框架",
    "fastapi": "Web 层",
    "uvicorn": "ASGI 服务器",
    "httpx": "HTTP 客户端",
    "motor": "MongoDB 异步驱动",
    "pymongo": "MongoDB 驱动",
    "dotenv": "环境变量",
    "yaml": "配置解析",
    "pydantic": "数据模型",
}

OPTIONAL = {
    "docker": "Docker 沙箱",
    "matplotlib": "图表生成",
    "pandas": "数据分析",
    "sse_starlette": "SSE 流式",
    "langchain_mcp_adapters": "MCP 工具适配",
}

print(f"Python {sys.version.split()[0]}\n")
print("=== 必需 ===")
missing = []
for mod, desc in REQUIRED.items():
    try:
        m = importlib.import_module(mod)
        ver = getattr(m, "__version__", "?")
        print(f"  OK   {mod:24s} {ver:12s} {desc}")
    except Exception as e:
        print(f"  FAIL {mod:24s} {'':12s} {desc}  ({type(e).__name__})")
        missing.append(mod)

print("\n=== 可选 ===")
for mod, desc in OPTIONAL.items():
    try:
        m = importlib.import_module(mod)
        ver = getattr(m, "__version__", "?")
        print(f"  OK   {mod:24s} {ver:12s} {desc}")
    except Exception:
        print(f"  --   {mod:24s} {'':12s} {desc} (未安装)")

print()
if missing:
    print(f"缺失必需依赖: {missing}")
    print("安装: python -m pip install -r requirements.txt")
    sys.exit(1)
print("必需依赖全部就绪")

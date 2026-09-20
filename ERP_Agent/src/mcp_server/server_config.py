"""
MCP Server 配置模块
ERP 后端地址 + MCP 监听配置
"""
import os
from dotenv import load_dotenv

# 加载项目根目录 .env # 加载项目根目录 .env（MCP Server 独立运行，需要自己加载）
load_dotenv(os.path.join(os.path.dirname(__file__), '..', '..', '.env'))

# Java ERP 后端地址
ERP_BASE_URL = os.getenv("ERP_BASE_URL", "http://127.0.0.1:8081")

# MCP Server 监听配置
# P0：默认只绑定 127.0.0.1 —— 9000 端口不应直接对外暴露。
# 需要跨主机访问时显式设置 MCP_HOST，并配合 MCP_AUTH_TOKEN 做服务间认证。
MCP_HOST = os.getenv("MCP_HOST", "127.0.0.1")
MCP_PORT = int(os.getenv("MCP_PORT", "9000"))

# 服务间认证令牌（agent 后端连接 MCP 时携带 Authorization: Bearer <token>）
# 为空表示不启用认证（仅本机回环访问时可用）
MCP_AUTH_TOKEN = os.getenv("MCP_AUTH_TOKEN", "")

# HTTP 客户端配置
HTTP_TIMEOUT = int(os.getenv("HTTP_TIMEOUT", "30"))
HTTP_MAX_CONNECTIONS = int(os.getenv("HTTP_MAX_CONNECTIONS", "20"))

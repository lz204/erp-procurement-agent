# ============================================================
# ERP Agent 后端镜像
# 同一镜像承载两个服务（由 compose command 区分）：
#   - MCP Server : python -m src.mcp_server.server_main  (:9000)
#   - Backend API: python -m src.api_view.web_main        (:8000)
# ============================================================
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# curl: 容器健康检查
# fonts-wqy-microhei: matplotlib 图表中文渲染兜底字体
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl \
        fonts-wqy-microhei \
    && rm -rf /var/lib/apt/lists/*

# 先装依赖以利用构建缓存；pip 缓存用 BuildKit cache mount 加速重复构建
ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/
COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -i ${PIP_INDEX_URL} -r requirements.txt

# 业务代码（.dockerignore 已排除 .env / frontend / __pycache__）
COPY src ./src

# 图表与文档产物目录（web_main.py 会挂载卷到此路径）
RUN mkdir -p /app/src/download

EXPOSE 8000 9000

CMD ["python", "-m", "src.api_view.web_main"]

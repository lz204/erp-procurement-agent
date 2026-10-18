# ============================================================
# ERP Agent 前端镜像（Next.js 16 + React 19）
# 构建上下文为 frontend/ 目录
# ============================================================

# ---------- 依赖安装 ----------
FROM node:22-alpine AS deps
WORKDIR /app
ARG NPM_REGISTRY=https://registry.npmmirror.com
COPY package.json package-lock.json ./
RUN npm config set registry ${NPM_REGISTRY} \
    && npm ci --no-audit --no-fund

# ---------- 构建 ----------
FROM node:22-alpine AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . ./
RUN npm run build

# ---------- 运行 ----------
FROM node:22-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000

COPY --from=build /app ./

EXPOSE 3000

# 显式绑定 0.0.0.0，否则容器外无法访问
CMD ["./node_modules/.bin/next", "start", "-H", "0.0.0.0", "-p", "3000"]

# 安全加固说明（P0）

本文档记录 ERP 采购 Agent 已经落地的访问控制、HITL 审批与多租户隔离措施，
以及部署时必须显式配置的安全项。所有限制都在代码中强制，而不是提示词约束。

## 1. 文件下载与路径边界

- `/api/download/{filename}` 只允许访问**当前登录用户**自己的目录：
  `src/download/users/<user_scope>/`。文件名先做 basename + 字符净化，再 `resolve()`
  并确认仍在用户目录内；旧的共享 `src/download/*` 文件不再对外提供。
- 浏览器直接点击下载链接不会带 `Authorization` 头，因此工具返回**短期签名 URL**：
  `/api/download/<file>?exp=<unix秒>&uid=<user_id>&sig=<HMAC>`。签名绑定
  user_id + 文件名 + 过期时间，默认 300 秒（`DOWNLOAD_URL_TTL_SECONDS`，上限 3600）；
  篡改或过期即失效。`Authorization: Bearer` 的 API 下载路径仍保留。
- `download_sandbox_file` 已移除“读取宿主机任意路径”的回退：
  1. 必须存在已认证用户；
  2. 只读取当前用户自己的 Docker 沙箱，并核对容器归属标签；
  3. 沙箱路径只允许 `/workspace/`、`/tmp/`；读取前用 `realpath` 防止符号链接逃逸；
  4. 拒绝超大文件（默认 50 MiB，`MAX_DOWNLOAD_BYTES` 可调）；
  5. 只能落盘到当前用户的专属下载目录。
- `generate_document`、`generate_table_report`、`install_skill` 的落盘路径都经过
  `path_safety` 校验；`install_skill` 安装到当前用户专属技能目录。

## 2. 认证、资源归属与网络暴露

- 除 `/health`、`/` 和开发模式 `/api/auth/dev-token` 外，所有 API 都需要
  `Authorization: Bearer <token>`。token 由环境变量 `AUTH_TOKENS` 配置；
  身份只来自服务端解析出的 `AuthUser`，请求体里的 `user_id` / `username` 被忽略。
- 会话列表/消息/删除/恢复/状态/下载/成本查询都做资源归属校验，非本人一律 404。
- 新建会话在**首次请求进入流之前**通过 `agent_loader.claim_conversation` 原子绑定用户；
  `conversations.thread_id` 唯一索引防止并发抢占；删除会话同时删除 LangGraph
  checkpoint，避免残留上下文被重新使用。
- 读取开发 token 的接口只接受回环客户端；未配置 `AUTH_TOKENS` 且监听非回环地址时，
  后端拒绝启动。
- CORS 只允许 `CORS_ORIGINS` 白名单，禁止 `*`；默认仅允许
  `http://localhost:3000,http://127.0.0.1:3000`。
- 开发监听默认 `HOST=127.0.0.1`。Docker Compose 只在容器内监听 `0.0.0.0`，
  宿主机端口仍只绑定 `127.0.0.1`。
- 前端不再硬编码 `user-001`；生产环境由 `AuthGate` 输入管理员发放的登录 token，
  仅存于 `sessionStorage`。

### 必须配置的环境变量

```bash
# 随机生成示例：
# python -c "import secrets; print(secrets.token_urlsafe(32))"
AUTH_TOKENS=<token1>:<user_id1>:<显示名>;<token2>:<user_id2>:<显示名>
MCP_AUTH_TOKEN=<至少 16 字符的随机串>
SERVICE_TOKEN=<随机串；mock-erp 侧必须使用同一个值>
DOWNLOAD_URL_SECRET=<随机串；留空时后端生成 .download_secret（已 gitignore）>
PUBLIC_BASE_URL=http://localhost:8000
CORS_ORIGINS=http://localhost:3000,http://127.0.0.1:3000
```

`SERVICE_TOKEN` 的源码默认值 `dev-service-token` 只允许本机回环开发使用；
mock-erp 在非回环客户端或非回环监听下会拒绝使用默认令牌签发审批。

## 3. HITL 审批与 ERP 写校验

- `config.INTERRUPT_ON_TOOLS` 覆盖全部 9 个写工具：
  `order_create`、`order_update`、`order_update_status`、`alt_save`、
  `inventory_inbound`、`inventory_outbound`、`supplier_create`、
  `supplier_update_status`、`part_create`。
- 审批令牌只能在服务端 `resume` 流程中、依据服务端 pending 的
  `action_requests` 签发；签发记录包含 `approver`（登录用户）和 `decision`。
  拒绝决策也会登记审计记录但不签发可用令牌。
- 写操作执行时，审批令牌从请求上下文注入 MCP 参数，LLM 无法传入或覆盖；
  mock-erp 所有写接口都强制 `X-Approval-Id`，令牌绑定工具名、一次性、10 分钟过期。
- 直接调 REST/MCP 写接口没有有效审批令牌一律 403；`/api/approvals/issue`
  要求 `X-Service-Token`，且只允许登记白名单里的写工具。
- 订单创建/更新由服务端校验物料存在、EOL 禁止、NRND 警告、数量/价格合法性、
  Decimal 金额重算、合法状态流转。客户端传入的 `totalAmount`、`status`、
  `approvedBy` 一律不作为依据（`order_update` 不传明细时也不能改总额）。

## 4. 多租户隔离

- 每个 `user_id` 拥有独立 Agent 实例、`ProcurementContext` 和用户偏好；
  `/memories/`、`/persisted-skills/`、`user-preferences` 都按用户命名空间读写。
- 修复了 MongoDBStore 对数组型 namespace 建唯一索引导致多用户写入同名
  `preferences` 冲突的问题，并把 namespace 前缀查询改为逐级数组下标匹配。
- Agent 只加载当前用户命名空间的偏好与技能。`install_skill` 写入
  `var/user_skills/<user_scope>/`，不会再改公共 `src/skills` 让其他用户加载。
- 沙箱按用户独立创建，容器名带 user_id 哈希，并带归属标签；工具层不会回退到
  其他用户或 `default` 沙箱。下载产物按用户目录存放。
- Token 成本按 `user_id + thread_id` 聚合，`/api/cost` 只返回当前用户数据。
- 线程归属与用户绑定，见上节。

## 5. 沙箱与密钥边界

- 上传到沙箱的项目文件采用**源码白名单**（`src/agent`、`src/mcp_server`、
  `src/skills`、`src/api_view`、`requirements.txt`），并额外排除
  `.env` / `.env.*` / `.dev_token` / 数据库 / 日志 / 报告 / 下载 / 密钥 / 历史命令等。
- 沙箱不可用时使用 `NoCodeExecutionBackend`，**不回退 LocalShellBackend**。
- 按用户创建的容器配置：
  - `read_only=True` 根文件系统，仅 `/workspace`、`/tmp`、`/skills` 挂载受限 tmpfs；
  - 以 `1000:1000` 非 root 运行，`cap_drop: ALL` 且不添加 capability；
  - 默认 `network_mode=none`（`SANDBOX_NETWORK_MODE` 可显式覆盖）；
  - 内存、CPU、pids 限制；`no-new-privileges`；
  - seccomp 白名单以内联 JSON 传给 Docker Engine（避免 daemon 读不到宿主机路径，
    也兼容 Windows Docker Desktop）。
- Compose 不再启动固定共享的 `erp-sandbox`；只构建 `erp-agent-sandbox` 镜像，
  沙箱由 backend 通过 Docker SDK 按用户创建。MCP Server 不发布 9000 端口，
  位于独立 `mcp-net`，并强制 `MCP_AUTH_TOKEN`；mock-erp 也作为仅 `mcp-net`
  可见的容器服务运行，与 backend/mcp-server 共用 `.env` 中的 `SERVICE_TOKEN`，
  不依赖 Linux 宿主机的 host-gateway/8081 端口映射。

## 6. 验证

```bash
cd ERP_Agent
python test_p0_security.py
```

`test_p0_security.py` 覆盖路径穿越、认证/归属、审批令牌、沙箱边界、多租户隔离、
接口认证覆盖与前端身份清理；新增断言覆盖用户下载目录隔离、短期签名下载 URL、
技能命名空间、订单 EOL/NRND/金额校验、修复后的 HITL 上下文与沙箱加固配置。

## 7. 仍未覆盖 / 部署注意

- 本项目没有实现完整的账号密码登录/SSO，生产环境使用管理员发放的静态 Bearer token；
  请通过 TLS 反向代理保护传输。静态 token 轮换需要更新 `AUTH_TOKENS` 并重启后端。
- mock-erp 是演示后端，读接口没有用户级授权，只应在受信内网运行（默认绑定回环）。
- backend 容器需要挂载 `/var/run/docker.sock` 来创建兄弟沙箱，这等价于宿主机
  root 级权限；该容器本身必须只运行可信代码、仅绑定回环，不能暴露给不可信用户。
- 未实现速率限制、审计日志长期存储和密钥管理服务（Vault/KMS）集成。

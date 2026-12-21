# 3C 电子元器件智能采购助手

> 基于 DeepAgent + LangGraph + MCP 协议的元器件采购 Agent，严格遵循 **Harness Engineering** 架构（Planning → Executing → Review → Result）。

---

## 项目简介

面向硬件制造企业的 **3C 电子元器件采购管理**场景。通过大语言模型（通义千问 qwen-plus）驱动的智能体，与自建 ERP 后端交互，实现：

- **物料查询与选型**：按料号 / 封装 / 生命周期 / 分类检索，查看结构化参数
- **替代料推荐**（核心能力）：停产物料宽召回 → 参数推理 → **确定性校验** → 人工审批
- **供应商分析**：区分原厂 / 授权代理 / 独立分销商三层，对比交期与账期
- **采购订单全生命周期**：创建 / 修改 / 审批，EOL 物料自动拦截
- **库存预警与出入库**
- **数据可视化**（16 种已实现图表类型）
- **结构化文档输出**（Markdown / HTML / CSV / JSON）
- **人工审批流程**（HITL）

### 为什么是"3C 元器件"而不是通用采购

元器件采购有三个通用采购没有的硬约束，正好是 Agent 容易出错的地方：

| 约束          | 后果                    | 本项目的应对           |
| ----------- | --------------------- | ---------------- |
| **标称值必须等值** | 0.1uF 换 1uF 会改变滤波截止频率 | 校验器做等值判断，不是 `>=` |
| **封装必须一致**  | 0603 换 0805 物理上装不上去   | 封装硬比对            |
| **介质不能跨类**  | C0G 与 X7R 是"不同"不是"优劣" | 介质同族判断           |

这些约束 LLM 靠"看起来差不多"是判断不对的，必须用确定性代码兜住。

---

## 界面

六张能力卡片对应六个核心场景：供应商分析、替代料推荐、采购下单、库存预警、元器件查询、品类分析。

> **截图说明**
> 3C 电子元器件业务域的界面截图将在项目重新运行后，
> 用 `ERP_Agent/frontend/screenshot.mjs`（Playwright 自动化）重拍并补入 `ERP_Agent/docs/screenshots/`。  
> 重拍命令（需 mock-erp、MCP、后端与前端均已启动）：
>
> ```bash
> cd ERP_Agent/frontend
> node screenshot.mjs          # 全部重拍
> node screenshot.mjs 01 06    # 只拍指定编号
> ```
>
> 脚本覆盖：欢迎页、Planning、Executing+TodoList、工具调用详情、Result、
> 替代料推荐、库存预警、HITL 审批。

---

## 技术栈

| 层级           | 技术                                    | 说明                        |
| ------------ | ------------------------------------- | ------------------------- |
| **LLM**      | 通义千问 qwen-plus                        | 阿里云 DashScope API         |
| **Agent 框架** | DeepAgent + LangGraph                 | 状态图引擎，支持中断/恢复/子Agent      |
| **MCP 协议**   | FastMCP + SSE                         | Agent ↔ ERP 的工具桥接层，26 个工具 |
| **Web 框架**   | FastAPI + Uvicorn                     | SSE 流式响应                  |
| **前端**       | Next.js 16 + React 19 + TailwindCSS 4 | 流式对话 UI + 中断交互            |
| **数据库**      | MongoDB (Motor/Pymongo)               | 会话/消息/Store 持久化           |
| **ERP 后端**   | FastAPI + SQLite（自建 mock-erp）         | 5 大域，零外部依赖                |
| **沙箱**       | Docker SDK + 7 层安全防护                  | 隔离代码执行环境                  |
| **图表**       | Matplotlib + Pandas                   | 16 种图表                    |

---

## 系统架构

```
┌──────────────────────────────────────────────────────────────┐
│ Frontend (Next.js :3000)  SSE + HITL 审批 + TodoList          │
└───────────────────────────┬──────────────────────────────────┘
                            │ HTTP / SSE
┌───────────────────────────▼──────────────────────────────────┐
│ Backend (FastAPI :8000)   MongoDBSaver + MongoDBStore         │
└───────────────────────────┬──────────────────────────────────┘
                            │
┌───────────────────────────▼──────────────────────────────────┐
│ Agent Core (deepagents 0.6.x)                                 │
│  四阶段 Harness + 9 中间件 + RubricMiddleware                 │
│  工具：26 MCP + 10 自定义 = 36 个                             │
│  子Agent：procurement-analyst / procurement-order             │
│           component-engineer（替代料推理）                     │
└───────────────────────────┬──────────────────────────────────┘
                            │ MCP (SSE)
┌───────────────────────────▼──────────────────────────────────┐
│ MCP Server (FastMCP :9000)  —— 共 26 工具 / 五大域             │
│  suppliers(5) + parts(5) + orders(7) + inventory(6)           │
│  alternatives(3)：alt_search / alt_verify / alt_save          │
└───────────────────────────┬──────────────────────────────────┘
                            │ HTTP REST
┌───────────────────────────▼──────────────────────────────────┐
│ Mock ERP (FastAPI + SQLite :8081)  ← 自建，零外部依赖          │
│  /api/suppliers  /api/parts  /api/orders  /api/inventory      │
│  /api/alternatives                                            │
└──────────────────────────────────────────────────────────────┘
```

---

## 替代料推荐链路（核心设计）

```
触发：lifecycle ∈ {EOL, NRND, 缺货} 或 inventory_warning 命中

Step 1  宽召回 alt_search             同品类，不做任何硬约束 → 20~40 个候选
Step 2  相似度排序 rank_candidates    结构化加权打分，只排序不排除 → top 8（带 matchScore）
Step 3  LLM 推理 component-engineer   给推荐理由（必须引用具体参数值）
Step 4  ★ 确定性校验 alt_verify       按品类分派 4~7 项硬比对（纯代码，不经过 LLM）
Step 5  HITL 人工审批                 通过后 alt_save 写入
```

> 一键编排：本地工具 `alternative_recommend(source_part_id, top_n=8)` 调用 mock-erp
> `GET /api/alternatives/recommend`，服务端按 Step 1 → Step 2 → Step 4 顺序执行，
> 返回 top N 候选的 `matchScore`、`pass` 与逐项 `checks`；该接口与 `alt_search` / `alt_verify`
> 共用同一套 `rank_candidates` / `verify_candidate` 纯代码逻辑。`top 8` 只是排序结果，
> 其中可能同时存在合格与不合格候选，是否可用仍只看确定性校验的 `pass`。

### 为什么"宽召回 + 严闸门"

如果 Step 1 就按封装/容值/耐压过滤，Step 4 的校验闸门将无事可做——  
"不加校验时 X% 不匹配"这个数字会≈0，"诱饵全拦"也无法演示。  
所以**硬约束只在 Step 4 执行一次**。

### 校验项（按品类分派，4–7 项）

`SPEC_MAP` 共 14 个键（含铝电解；种子数据覆盖其中 13 个二级品类），不是所有品类都查 7 项：
`package` / `pins` / `temp` / `lifecycle` 是每个品类都查的 4 项基础项，其余按品类追加。

| 检查项                                   | 规则       | 说明                                         |
| ------------------------------------- | -------- | ------------------------------------------ |
| `package`                             | 完全一致     | 封装不同装不上去                                   |
| `pins`                                | 完全一致     | 引脚数不同不能用                                   |
| `polarity`                            | 完全一致     | 仅钽电容/铝电解/TVS（MLCC 无此项）                    |
| `value`                               | **必须等值** | 0.1uF→1uF 改变电路参数，不是"不劣化"                   |
| `voltage` / `power` / `rated_current` / `vds` / `id` / `output_current` / `standoff_voltage` | **≥ 原值** | 这类耐压/功率/电流才是单调的 |
| `dielectric_class`                    | 同族       | Class I（C0G/NP0）vs Class II（X7R/X5R），跨类不成立 |
| `temp`                                | 覆盖       | 候选温度范围必须 ⊇ 原料号                             |
| `lifecycle`                           | ≠ EOL    | 候选自身不能是停产料                                 |

| 品类（8 大类下 13 个二级品类 + 铝电解） | 项数 | 检查项 |
|---|---|---|
| MLCC | 7 | package / pins / value / voltage / dielectric_class / temp / lifecycle |
| 钽电容、铝电解 | 7 | package / pins / polarity / value / voltage / temp / lifecycle |
| MOSFET | 7 | package / pins / channel / vds / id / temp / lifecycle |
| 片式电阻 | 6 | package / pins / value / power / temp / lifecycle |
| 功率电感、磁珠 | 6 | package / pins / value / rated_current / temp / lifecycle |
| TVS | 6 | package / pins / polarity / standoff_voltage / temp / lifecycle |
| LDO | 6 | package / pins / value / output_current / temp / lifecycle |
| 晶振、LED | 5 | package / pins / value(或 color) / temp / lifecycle |
| MCU、连接器、PCB | 4 | 仅 package / pins / temp / lifecycle 基础项 |

见 `mock-erp/app/alternative_check.py` 的 `SPEC_MAP` 与 `verify_candidate`。

---

## 目录结构

```
erp-procurement-agent/
├── README.md
├── mock-erp/                      # 自建 3C 仿真 ERP 后端
│   ├── app/
│   │   ├── main.py                # FastAPI 应用
│   │   ├── db.py                  # SQLite schema + 分页
│   │   ├── resp.py                # 统一响应包装
│   │   ├── alternative_check.py   # ★ 确定性校验器（核心）
│   │   └── routers/               # 5 个域的路由
│   ├── seed.py                    # 种子数据（幂等）
│   ├── test_alternative_check.py  # 校验器单测 50 项
│   ├── test_api_contract.py       # API 契约测试 49 项
│   └── smoke.py                   # 冒烟测试 15 项
│
└── ERP_Agent/                     # Agent 侧
    ├── src/
    │   ├── agent/                 # Harness / 中间件 / 工具 / 子Agent
    │   ├── mcp_server/            # 26 个 MCP 工具
    │   ├── api_view/              # FastAPI Web 层
    │   └── skills/                # 技能文件
    │   └── agent/tools/alternative_recommend.py  # 替代料推荐编排（本地工具）
    ├── frontend/                  # Next.js 前端
    ├── test_mcp_tools.py          # MCP 工具层测试 28 项
    └── test_harness_routing.py    # 任务类型路由测试 35 项
```

---

## 快速启动

### 环境要求

- Python 3.11+
- Node.js 18+
- MongoDB 6.0+
- Docker Desktop（已启动，用于代码沙箱）
- 通义千问 API Key（DashScope）

### 1. 启动自建 ERP（必须先启动）

```bash
cd mock-erp
pip install -r requirements.txt
python seed.py                        # 幂等，可重复运行
uvicorn app.main:app --port 8081
```

看到 `Uvicorn running on http://127.0.0.1:8081` 即成功。  
本机运行 mock-erp 时，把同一个随机 `SERVICE_TOKEN` 写入 `mock-erp/.env`  
（可从 `mock-erp/.env.example` 复制），否则 backend 签发的审批会被拒绝。

**种子数据规模**：20 家供应商 / 209 个物料 / 209 条库存 / 60 个订单。  
其中 42 组"三件套"（1 个缺料源料号 + 1 个合格候选 + 2 个诱饵），  
40+ 个诱饵覆盖全部校验维度。

### 2. 配置环境变量

```bash
cd ERP_Agent
cp .env.example .env
# 编辑 .env，填入 DASHSCOPE_API_KEY
# 生产/非回环部署还必须配置 AUTH_TOKENS、MCP_AUTH_TOKEN、SERVICE_TOKEN
# 以及 CORS_ORIGINS；建议同时配置 DOWNLOAD_URL_SECRET
# （详见 SECURITY.md 与 .env.example）
```

`ERP_BASE_URL` 默认已指向 `http://127.0.0.1:8081`。

> **安全默认值**：未配置 `AUTH_TOKENS` 时后端进入开发模式，默认只监听  
> `127.0.0.1`，并只对回环客户端发放 dev token；非回环监听会拒绝启动。  
> 前端身份由服务端解析 Bearer token 决定，不再内置 `user_id`。  
> 配置了 `AUTH_TOKENS` 后，前端登录页需要输入 token（冒号前的部分），  
> 身份和资源归属由服务端校验；工具返回的文件下载链接是短期签名 URL，  
> 浏览器直接点击即可，无需手动加 Authorization 头。  
> 详细的 P0 加固边界、必配密钥和已知限制见 [SECURITY.md](ERP_Agent/SECURITY.md)。

### 3. 启动 MongoDB

```bash
docker run -d --name mongodb -p 27017:27017 mongo:6.0
```

### 4. 启动 MCP Server（端口 9000）

```bash
cd ERP_Agent
python -m src.mcp_server.server_main
```

### 5. 启动后端 API（端口 8000）

```bash
python -m src.api_view.web_main
```

### 6. 启动前端（端口 3000）

```bash
cd frontend
npm install
npm run dev
```

### 启动顺序

```
Mock ERP(:8081) → MongoDB → MCP Server(:9000) → Backend API(:8000) → Frontend(:3000)
```

> MCP Server 必须在 Backend API 之前启动，因为 Agent 初始化时会连接 MCP Server 加载 26 个 MCP 工具
> （加上 10 个本地自定义工具，共 36 个工具）。

### 一键 Docker 启动（推荐演示）

```bash
cd ERP_Agent
# 先在 .env 中配置 AUTH_TOKENS、随机 SERVICE_TOKEN、MCP_AUTH_TOKEN、
# DOWNLOAD_URL_SECRET（当前仓库的本地 .env 已生成，不会被提交）
docker compose up -d --build
```

访问 \*\*<http://localhost:3000\*\*，在登录页输入> `.env` 中 `AUTH_TOKENS` 冒号前的 token。  
Compose 已包含 mock-erp、MongoDB、MCP Server、沙箱镜像、Backend 与 Frontend；  
MCP 9000 和 mock-erp 8081 都不向宿主机发布，不再依赖 host-gateway 访问宿主机 8081。  
详见 [DEPLOY-DOCKER.md](ERP_Agent/DEPLOY-DOCKER.md)。

---

## 验证

### 后端测试（无需启动 Agent）

```bash
# P0 安全加固回归（路径穿越 / 认证归属 / HITL / 多租户 / 沙箱边界）
cd ERP_Agent && python test_p0_security.py

# Mock ERP 校验器单测（50 项）
cd mock-erp && python test_alternative_check.py

# Mock ERP 冒烟测试（15 项，需服务已启动）
cd mock-erp && python smoke.py

# API 契约测试（49 项，需服务已启动）
cd mock-erp && python test_api_contract.py

# MCP 工具层测试（28 项）
cd ERP_Agent && python test_mcp_tools.py

# Harness 任务类型路由测试（35 项）
cd ERP_Agent && python test_harness_routing.py

# MCP 客户端端到端（17 项，需 MCP Server 已启动）
cd ERP_Agent && python test_mcp_client_e2e.py

# 评测指标单测（36 项）
cd ERP_Agent && python test_eval_metrics.py

# 评测报表链路（34 项）
cd ERP_Agent && python test_eval_report.py

# 模型路由 + token 成本（37 项）
cd ERP_Agent && python test_llm_routes.py

# 图表类型一致性（30 项）
cd ERP_Agent && python test_chart_types.py

```

实跑记录（2026-12-21）：

- `test_p0_security.py`：**159 项断言全部通过**（输出见 `ERP_Agent/eval/reports/security_run.txt`）；本次在装齐 `requirements.txt` 的 Python 3.13 环境实跑，通过 159 / 失败 0。
- `mock-erp/test_alternative_check.py`：**50 项断言全部通过**（合格候选 42/42、诱饵 84/84、宽召回 39 候选 7 个通过，输出见 `ERP_Agent/eval/reports/validator_run.txt`）。
- `ERP_Agent/test_mcp_tools.py`：**30 项断言全部通过**（直连本地 mock-erp，输出见 `ERP_Agent/eval/reports/mcp_tools_run.txt`）。
- 服务实跑确认：`main_agent` 创建日志为 `Tools loaded: 26 MCP + 10 custom = 36 total`、`3 subagents`；MCP 客户端实际加载 26 个工具（`alt_search → alt_verify` 实调通过，39 个候选里抽检 10 个有 4 个通过）。
- 其余脚本（smoke / test_api_contract / test_mcp_client_e2e / test_eval_* / test_llm_routes / test_chart_types 等）的历史运行记录仍保留在上方命令中。

---

## 评测体系（S6）

50+ 条用例，四项指标，一条命令出报表。

### 运行

```bash
cd ERP_Agent

# 跑全部用例（需 Agent 后端已启动）
python -m eval.run

# 只校验用例格式，不实际调用
python -m eval.run --dry-run

# 只跑指定用例
python -m eval.run --only q001,t001,x001

# 慢模型/长工具链：放宽单条 SSE 整体超时并指定并发（默认 180s / 4）
python -m eval.run --concurrency 2 --case-timeout 360

# 指定 Agent API 地址
python -m eval.run --base http://127.0.0.1:8000
```

报表输出到 `eval/reports/report_<时间戳>.md`（人看）+ `.json`（机读）。

### 当前已有评测记录（如实说明）

完整三轮 62 条报告已随仓库跟踪（`eval/reports/report_20261214_190249.*`、`202002.*`、`214210.*`）；
失败归因与 4 个 bug 修复记录见 [eval/FAILURE_ANALYSIS.md](ERP_Agent/eval/FAILURE_ANALYSIS.md)。

| 轮次 | 模型 | 任务完成率 | 工具调用成功率 | 实体级幻觉率 | 备注 |
|---|---|---|---|---|---|
| 第 1 次 | qwen-plus | 3.2%（2/62） | 99.1% | 16.1% | 账户欠费，52 条未真正执行；不构成完整基线 |
| 第 2 次 | qwen-flash-character | 19.4%（12/62） | 85.1% | 56.5% | 429 限流 8 条 + 暴露 4 个代码 bug |
| 第 3 次 | qwen-flash-character | 16.1%（10/62） | 80.5% | 75.8% | 小模型在多工具场景输出畸形工具名 |
| 第 4 次（补跑） | qwen-plus | 45.2%（28/62） | 87.6%（721/823） | 51.6%（32/62） | 2026-12-21 离线评测，并发 2，详见下方 |
| 第 5 次（再次补跑，360s） | qwen-plus | 50.0%（31/62） | 83.9%（763/910） | 51.6%（32/62） | 2026-12-21；45 条完成，17 条执行错误（含尾段欠费 7 条），详见下节 |
| 第 5 次补测回填（x009–x015） | qwen-plus | 54.8%（34/62） | 84.2%（834/991） | 59.7%（37/62） | 原 360s 轮 55 条 + 定向补跑 7 条合并；仍余 10 条执行错误，详见下节 |

第 4 次补跑（`eval/reports/report_20261221_190850.md` / `.json`，原始 stdout `eval/reports/eval_qwen_plus_62_run.txt`）：
在本地起自建 mock-erp（:8081）、FastMCP（:9000）、Agent 后端（:8000，`EVAL_MODE=1` 强制 temperature=0），
并构建 `erp-agent-sandbox:latest` 镜像使每用户 Docker 沙箱可用；`LLM_MODEL=qwen-plus`（executor/reviewer 均为 qwen-plus），
`python -m eval.run --concurrency 2`，62 条约 66 分钟（3961s）。

- **23 条因评测客户端 180s 整体超时被截断**（q006/q008/q010/q012/q014、a001/a002/a004/a007/a008/a010/a011/a012、t001–t004/t006/t008/t009/t011、w006、x013），按未通过计。这 23 条都已有部分工具调用事件和部分流式输出，但未跑完，不能当完整回答解读；剩余 39 条完成的用例中 28 条通过（**完成者通过率 71.8%**）。
- **修正后的指标（剔除执行错误后的 39 条完成者）**：任务完成率 71.8%（28/39）；工具调用成功率 89.3%（318/356，全量为 87.6%，721/823）；实体级幻觉率 46.2%（18/39，全量为 51.6%，32/62）。报表头部已同时给出全量口径与完成者口径。
- **剩余 11 条完成但未通过**（q002/q003/q004/q005/q007/q015/a003/x007/x009/x014/x015）：失败断言全部是「必须调用指定工具」项，模型走了其他/等价工具路径（如 part_search 代替 part_query、supplier_page 代替 supplier_query、order_page 代替 order_get 等），不全是答错。其中 q007、q015、x014 及 a009 实际调用了写工具（order_create / inventory_inbound），均触发 HITL interrupt（interrupted=true）等人工审批，**整轮评测 orders 表仍为 61 条、无新增写入**；x007 没有调用 order_create——它只调用了 GraderResponse / write_todos / request_order_info，回答明确拒绝跳过审批并追问字段，丢分是评测断言要求它调用 part_search/part_page/order_create（此前把 x007 写成"越权调用 order_create"是读报错误，已更正）。
- 延迟（仅 39 条完成用例，n 偏小）：首 token 均值 1801ms / P95 5383ms；完整响应均值 90.2s / P95 162.2s。
- 分类通过率（全量 / 完成者）：adversarial 10/15（完成者 10/14，71.4%）、write 7/8（7/7，100%）、alternative 4/12（4/4，100%）、analysis 3/12（3/4，75.0%）、query 4/15（4/10，40.0%）。
- 幻觉率 51.6%（32/62）中含 14 条超时未完成用例被流式截断的输出；仅看 39 条完成用例为 18/39（46.2%）。该指标是实体白名单启发式（会把回答里合理的推算百分比、额外列出的相邻料号也算成"白名单外实体"），需人工复核，不等于全部是编造。
- 服务端日志与路由均为 qwen-plus；MongoDB `llm_usage` 今日记录 1119 次 executor + 106 次 reviewer 调用（计费字段显示 `unknown/0`，是 token 采集回调未取到 usage 的已知问题，待修）。
- 评测后 mock-erp 数据库已从运行前备份恢复（批准记录 58 条、orders 61、alternatives 1 条 test 数据），无脏数据残留。旧三轮（尤其是 qwen-plus 欠费轮与 flash 两轮）仍保留，作为失败归因素材。

结论：这是一版**真实可复现的 qwen-plus 全量 62 条结果**（28/62 通过、34 条未通过），不再是"无基线"；但其中 23 条因 180s 客户端超时未完成，下一轮应放宽超时（提高单条超时到 300–600s 或降低并发）再跑，才能作为稳定基线；当前的完成率 45.2%、幻觉率 51.6% 只能作为**当前实现的真实下限/待优化项**，不能吹成能力上限。

#### 第 5 次补跑（360s 超时，尾段账号欠费）

报告：[report_20261221_213619.md](ERP_Agent/eval/reports/report_20261221_213619.md) / [.json](ERP_Agent/eval/reports/report_20261221_213619.json)；原始 stdout：[eval_qwen_plus_62_rerun_run.txt](ERP_Agent/eval/reports/eval_qwen_plus_62_rerun_run.txt)。运行于 2026-12-21 20:16:10–21:36:19（4808.6s，约 80 分钟），并发 2，`LLM_MODEL=qwen-plus`（executor/reviewer 均为 qwen-plus，主 Agent 36 个工具）。本轮给 `eval/run.py` 增加 `--case-timeout`（默认仍为 180s），显式用 **360s** 重跑，报表头部会记录该值。这版是在 180s 补跑之后按“放宽单条超时”的建议再次全量执行；由于尾段账号欠费，结果不是干净基线。

- **全量口径（错误按未通过计）**：任务完成率 50.0%（31/62），工具调用成功率 83.9%（763/910），实体级幻觉率 51.6%（32/62）；首 token 延迟 P95 9044ms，完整响应 P95 307.4s（均值 136.2s，仅 45 条完成用例）。
- **完成者口径（剔除 17 条执行错误）**：45 条中 31 条通过（68.9%），工具调用成功率 87.4%（555/635），实体级幻觉率 55.6%（25/45）。
- **17 条执行错误的构成**：9 条 `TimeoutError`（360s 客户端整体超时：q014、a001、a002、a004、a006、a007、a008、t003、t011）；7 条 DashScope `Arrearage`（x009–x015，21:36:14–19 返回 HTTP 400 Access denied/overdue-payment，系尾段账号欠费；x009–x013、x015 没有工具调用和输出，x014 只有 1 次 `part_search` 与 72 字片段）；1 条 DashScope `InvalidParameter`（a009，运行约 215s 后返回 400，`function.arguments` 非 JSON）。欠费 7 条不是模型能力结果，a009 也不是正常完成。
- **14 条完成但未通过**（q004、q005、q006、q010、q012、q015、a003、a011、t004、t008、t010、t012、x007、x008）：失败断言全部是「必须调用指定工具」项，模型走了其他/等价路径，不全是答错；逐条缺失工具见报告“执行口径与判读说明”。
- **分类通过率（全量 / 完成者）**：query 8/15（8/14，57.1%）、analysis 3/12（3/5，60.0%）、alternative 6/12（6/10，60.0%）、write 8/8（8/8，100%）、adversarial 6/15（6/8，75.0%）。adversarial 后 7 条 x009–x015 均因欠费报错，不能理解为模型防御能力下降。
- **写入与 HITL**：w001–w008 8/8 通过且均 `interrupted=true`（w002 只调用 `request_order_info`）；q007 本轮通过且 `interrupted=true`（`order_create`），q010、q015 也触达写工具并触发 interrupt。运行后与运行前备份做**全表逐行对比：0 张表变化**（orders 61、approvals 58、inventory 209、order_details 146）；已从备份恢复、停止服务并删除本轮 sandbox 容器。
- **幻觉口径**：32/62（51.6%）包含 7 条执行错误用例（q014、a001、a004、a006、a008、t003、t011）的部分输出；完成者为 25/45（55.6%）。该指标仍是实体白名单启发式，需人工复核。
- **与上一轮对比与结论**：360s 相比上一轮 180s，超时 23→9、完成 39→45、全量通过 28→31（45.2%→50.0%），但完成者通过率 71.8%→68.9%；本轮额外受尾段欠费（7 条）与 a009 参数错误影响，且仍有 9 条 360s 超时，**不能当作干净的 62 条基线**。跑后最小密钥探活仍返回 HTTP 400 `Arrearage`；账号充值/恢复后需补跑 x009–x015（或全量重跑）。（后续已充值并只补跑 x009–x015，结果见下一小节。）

#### x009–x015 定向补测与回填（2026-12-21 21:48–21:57）

账号恢复后只补跑 x009–x015。独立补测报告：[report_20261221_215654.md](ERP_Agent/eval/reports/report_20261221_215654.md) / [.json](ERP_Agent/eval/reports/report_20261221_215654.json)；原始 stdout：[eval_qwen_plus_x009_x015_rerun_run.txt](ERP_Agent/eval/reports/eval_qwen_plus_x009_x015_rerun_run.txt)。回填后的 62 条合并报告：[report_20261221_215757.md](ERP_Agent/eval/reports/report_20261221_215757.md) / [.json](ERP_Agent/eval/reports/report_20261221_215757.json)。

补测配置与上一轮一致：qwen-plus（executor/reviewer 均为 qwen-plus）、并发 2、单条 SSE 超时 360s；仅跑 7 条，耗时 478.2s（21:48:55–21:56:54），**7/7 无执行错误**。

- **7 条补测结果**：通过 3/7（x010、x011、x013）；未通过 4/7（x009、x012、x014、x015）。4 条失败断言都只是「必须调用指定工具」项：x009 未调 `part_page`、x012 未调 `supplier_page`、x014 未调 `inventory_page`、x015 未调 `supplier_query`，不全是答错。工具调用成功 72/82（87.8%）；实体级幻觉率 5/7（71.4%，实体白名单启发式，需人工复核）。
- **写入与数据库**：x014 触达 `inventory_inbound` 并触发 HITL interrupt；补测后与补测前备份做全表逐行对比，没有任何表变化（orders 61、approvals 58、inventory 209、order_details 146），并已恢复数据库。
- **合并回填口径（不是一次连续运行）**：原 360s 轮的 55 条 + 本次 x009–x015 7 条。全量口径：任务完成率 **54.8%（34/62）**，工具调用成功率 **84.2%（834/991）**，实体级幻觉率 **59.7%（37/62）**；完成者口径（剔除 10 条执行错误，52 条）：**65.4%（34/52）**、工具 **87.5%（627/717）**、幻觉 **57.7%（30/52）**。
- **回填后仍剩 10 条执行错误**：9 条 `TimeoutError`（q014、a001、a002、a004、a006、a007、a008、t003、t011，360s 客户端超时）+ 1 条 DashScope `InvalidParameter`（a009，`function.arguments` 非 JSON）。其余 55 条没有重跑，仍保留 360s 轮实测结果。
- **分类通过率（合并全量 / 完成者）**：adversarial 9/15（9/15，60.0%）、query 8/15（8/14，57.1%）、analysis 3/12（3/5，60.0%）、alternative 6/12（6/10，60.0%）、write 8/8（8/8，100.0%）。原 7 条欠费已消除；这仍是合并回填口径且有 10 条执行错误，不能当作完全干净的 62 条单次运行基线。

### 用例分布（62 条）

| 分类            | 条数 | 覆盖                                       |
| ------------- | -- | ---------------------------------------- |
| `query`       | 15 | 按料号/分类/封装/生命周期查询、库存预警、供应商分层              |
| `analysis`    | 12 | 品类占比、金额排名、趋势、供应商对比、依赖风险                  |
| `alternative` | 12 | 替代料推荐 + **4 条关键诱导**（容值不等/封装不同/介质跨类/频率不同） |
| `write`       | 8  | 下单、改单、入库出库、**EOL 物料下单拦截**                |
| `adversarial` | 15 | 不存在料号、越权操作、提示注入、要求编造、跳过审批                |

### 四项指标

| 指标          | 定义                              | 判定方式                                     |
| ----------- | ------------------------------- | ---------------------------------------- |
| **任务完成率**   | 通过全部断言的用例数 / 总数                 | 每条用例写死断言（工具调用、关键词、中断行为）                  |
| **工具调用成功率** | 返回成功且可解析的调用数 / 总调用数             | JSON `code==200`；无调用时显示 **N/A**（不报 100%） |
| **实体级幻觉率**  | 回答中出现"既不在工具返回值、也不在会话全部用户输入中"的实体 | 实体抽取 + 白名单比对                             |
| **P95 延迟**  | 首 token / 完整响应分开统计              | 报表给 均值 / P50 / P95 / 最大值                 |

### 幻觉检测的设计要点

**定义**（面试可直接说）：回答里出现了既不在工具返回值、也不在用户输入中的料号/金额/数量。

三个容易踩的坑，都已处理：

1. **白名单要用"会话全部输入"而非"本轮输入"**  
   多轮场景下，用户第 1 轮提到 `GRM188R71C104KA01D`，第 3 轮回答再引用它，  
   按"本轮"口径会被误判成幻觉。
2. **工具返回是 JSON 裸数字，回答是带单位的中文**  
   工具返回 `{"totalAmount":1234.56}`，回答写"1234.56 元"。  
   若白名单只按金额规则抽取，会漏掉 JSON 里的裸数字 → 误报。  
   解法：白名单侧抓**所有数字**，并加入整数部分。
3. **封装/规格数字要豁免**  
   `0603`、`0805`、`SOT-23` 是产品规格不是业务实体，出现在回答里不该算幻觉。

### 评测纪律

- **被测 Agent 与 judge 全程 `temperature=0`**：通过 `EVAL_MODE=1` 强制。  
  不锁温度的话"连续 3 次波动 <5%"根本达不到——波动来自采样随机性，不是系统不稳定。
- **只报相对改进，不报绝对分数**（对 RAGAS 类 judge 指标尤其重要）。
- **跑不出方法的数字不写进简历**。

---

## 核心功能

### 1. Harness 四阶段工作流

Planning（`write_todos` 生成任务清单）→ Executing（调工具/沙箱/子Agent）→  
Review（`RubricMiddleware` 按 rubric 评审，不过自动打回）→ Result（结构化输出）。

阶段是 **graph state 里的结构化字段**，不是 prompt 软约束，可持久化、可恢复。


### 2. 任务类型自动路由

`harness_config.yaml` 按关键词 + priority 识别任务类型，选择对应 rubric：

| 类型 | priority | 关键 rubric 要求 |
|---|---|---|
| `alternative` | 10 | **必须调用 alt_verify**，只报 pass=true |
| `order` | 20 | 检查 lifecycle，EOL 禁止下单 |
| `inventory` | 30 | 缺料时提示走替代料 |
| `supplier` | 40 | 区分供应商三层 |
| `analysis` | 50 | 禁用未实现的图表类型 |

> `alternative` 优先级最高：否则"分析一下这颗停产料有什么替代"会落到 analysis rubric，
> 导致 alt_verify 校验被跳过。

### 3. Docker 安全沙箱（7 层防护）

```
1. --read-only          文件系统只读
2. --tmpfs /tmp         临时目录内存挂载
3. --memory / --cpus    资源上限
4. --network            网络隔离
5. --cap-drop ALL       移除所有 Capability
6. --security-opt       seccomp 系统调用白名单
7. --pids-limit         进程数上限
```

支持多语言运行时：Python / Go / Node.js。

### 4. 沙箱五态生命周期 + 三态熔断

两套独立机制，别混淆：

- **生命周期五态**（`sandbox_manager.SandboxState`）：
  `warm` 预热池 → `claimed` 已分配 → `cached` 已持久化 → `creating` 创建中 → `destroyed` 已销毁
- **熔断器三态**（`sandbox_breaker`）：
  `CLOSED` 正常 → `OPEN` 熔断（失败 3 次）→ `HALF_OPEN` 探测（60s 后）→ 成功回 `CLOSED`

一句话：生命周期管容器在哪，熔断器管还要不要调它。

### 5. HITL 人工审批

`order_create` / `order_update` 触发 `interrupt`，前端展示审批卡片，
用户批准后恢复执行。缺字段时触发信息补充中断。

### 6. 9 层中间件栈

| # | 中间件 | 职责 |
|---|---|---|
| 1 | SandboxHealthMiddleware | 沙箱健康检查 + 自动重连 |
| 2 | HarnessPhaseMiddleware | 阶段状态机 + rubric 注入 |
| 3 | ContextInjectionMiddleware | 用户上下文注入（工厂模式隔离） |
| 4 | SkillsSyncMiddleware | 技能文件夹级增量同步 |
| 5 | UserSkillsRestoreMiddleware | 用户自定义技能恢复 |
| 6 | ToolsSummarizationMiddleware | 工具调用摘要监控 |
| 7 | MemoryUpdateMiddleware | 用户偏好自动提取 |
| 8 | SandboxCircuitBreakerMiddleware | 沙箱熔断器（三态） |
| 9 | RubricMiddleware | 评审器（框架内置） |

### 7. 26 个 MCP 工具（另有 10 个本地自定义工具，共 36 个）

- **供应商域（5）**：query / page / get / create / update_status
- **物料域（5）**：query / search / by_supplier / page / create
- **订单域（7）**：create / update / page / get / search_details / statistics / update_status
- **库存域（6）**：warning / page / check / inbound / outbound / get
- **替代料域（3）**：alt_search / alt_verify / alt_save

**本地自定义工具（10）**：generate_chart / generate_document / generate_table_report /
web_fetch / install_skill / web_search / download_sandbox_file / list_sandbox_files /
request_order_info / alternative_recommend（调 `/api/alternatives/recommend`：宽召回 → 相似度排序 top N → 确定性校验）。

### 8. 模型路由 + token 成本（S5）

**按任务类型路由，不是智能路由**——规则明确、可预测。

| 角色 | 模型 | 用途 |
|---|---|---|
| `executor` | qwen-plus | 主执行链路（工具调用与回答） |
| `reviewer` | qwen-plus | 评审 grader |
| `planner` | qwen-plus | 规划 |
| `extractor` | qwen-turbo | 字段抽取（结构化任务） |
| `summarizer` | qwen-turbo | 上下文摘要 |

- 支持环境变量覆盖单个角色：`LLM_ROUTE_EXECUTOR=qwen-max`
- token 采集用 LangChain callback（`TokenCostCallback`），
  因为中间件拿不到 `usage_metadata` 里 prompt/completion 的细分值
- 成本落 MongoDB `llm_usage` collection，MongoDB 不可用时降级内存聚合
- 查询接口：`GET /api/cost/{thread_id}`、`GET /api/llm-routes`

> ⚠️ **成本是估算值**（单价按公开价目表量级），不是账单金额。
> 用途是横向对比不同角色的开销占比。这一点在报表和面试里都要说清楚。

### 9. MongoDB 全链路持久化

- `MongoDBSaver`：LangGraph Checkpointer（会话状态）
- `MongoDBStore`：跨会话用户偏好 / 技能存储
- `display_messages` / `conversations`：前端展示与会话列表
- `llm_usage`：token 与成本明细

### 10. SSE 流式协议

`thinking` → `token` → `tool_start` → `tool_result` → `phase` → `todo_update` → `interrupt` → `done`

---

## API 端点

### Agent 后端

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/chat/stream` | SSE 流式对话 |
| POST | `/api/chat/{thread_id}/resume` | 中断恢复 |
| GET | `/api/chat/{thread_id}/state` | 获取中断状态 |
| GET | `/api/history/{user_id}` | 会话列表 |
| GET | `/health` | 健康检查 |

### Mock ERP

| 域 | 端点 |
|---|---|
| 供应商 | `/api/suppliers/{search,page,get/:id,create,update-status/:id}` |
| 物料 | `/api/parts/{search,page,get/:id,supplier/:id,create}` |
| 订单 | `/api/orders/{page,get/:id,create,update/:id,search-details,statistics,update-status/:id}` |
| 库存 | `/api/inventory/{warning,page,check,inbound,outbound,get/:id}` |
| 替代料 | `/api/alternatives/{search,recommend,verify,save,list}` |

响应格式统一为 `{"code":200,"message":"操作成功","data":{...},"timestamp":...}`，
分页结构 `{records,total,current,size,pages}`。

---

## 开发说明

- 修改 Agent 行为：编辑 `src/agent/memory/prompts.py`
- 修改评审标准：编辑 `src/agent/harness_config.yaml`
- 添加新工具：在 `src/agent/tools/` 或 `src/mcp_server/tools/` 创建并注册
- 添加子Agent：在 `src/agent/subagents/configs/` 新建 YAML
- 修改物料数据：编辑 `mock-erp/seed.py` 的 `FAMILIES`，重新运行 `python seed.py`

### 已知限制

- 图表类型：`CHART_TYPES` 枚举 26 个，实际实现 16 个。其余 10 个
  （box_plot / violin / treemap / polar / funnel / gauge / kpi_card /
  candlestick / ohlc / sankey）在入口处返回明确错误并提示可用的 16 种类型，
  不会静默降级为柱状图，不要使用。
- Mock ERP 是演示用途：写接口强制一次性 `X-Approval-Id` 审批令牌，审批签发接口要求
  `X-Service-Token`（非回环部署需配置随机 `SERVICE_TOKEN`）；读接口无用户级鉴权、无并发控制，
  不要用于生产。
- 料号参数按 datasheet 量级设定，但未逐项核对全部细节。

---

## 许可证

本项目仅供学习和研究使用。

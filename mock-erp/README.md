# Mock ERP — 3C 电子元器件采购后端

自建 3C 仿真 ERP 后端，为采购 Agent 提供物料、供应商、订单、库存与替代料 5 个域的数据与接口。

**设计目标**：
1. 五大域 REST 接口对齐 `ERP_Agent` 的 MCP 工具层，共支撑 26 个工具调用
2. 数据面向 3C 电子元器件，可自由构造缺料场景与诱饵数据，支撑替代料校验的可复现验证
3. 写接口强制一次性审批令牌，演示人工审批与确定性校验的完整闭环

## 快速启动

```bash
pip install -r requirements.txt
cp .env.example .env                  # 设置与 ERP_Agent/.env 相同的 SERVICE_TOKEN
python seed.py                        # 幂等，可重复运行
uvicorn app.main:app --port 8081
```

或双击 `start_mock_erp.bat`。

- 服务地址：http://127.0.0.1:8081
- 接口文档：http://127.0.0.1:8081/docs
- 写接口必须携带 `X-Approval-Id`（由 Agent 后端在 HITL 批准后签发）；
  审批签发接口 `/api/approvals/issue` 需要 `X-Service-Token`。
  非回环部署必须配置随机且与 `ERP_Agent/.env` 一致的 `SERVICE_TOKEN`。

## 种子数据

| 表 | 条数 | 说明 |
|---|---|---|
| suppliers | 20 | 原厂(5) / 授权代理(8) / 独立分销商(7) |
| parts | 209 | 8 大类，13 个二级分类 |
| inventory | 209 | 其中 75 条低于安全库存 |
| orders | 60 | 覆盖 5 种状态，含历史采购价 |
| order_details | 144 | 15% 标记为替代料采购 |

**42 组三件套**：每组 = 1 个缺料源料号 + 1 个合格候选 + 2 个诱饵，
共 84 个诱饵，覆盖全部校验维度（封装/标称值/耐压/介质/极性/温度/引脚/lifecycle）。

### 数据构造方式

不是手写，而是**按族构造**（`seed.py` 的 `FAMILIES`）：

```python
F("MLCC", "0603", mlcc("100nF", "16V", "X7R", "0603"),
  "多层陶瓷电容 100nF 16V X7R 0603",
  ("GRM188R71C104KA01D", "Murata", 0.012, "EOL"),        # 源料号（缺料）
  [("GRM188R71C104KA01J", "Murata", 0.014), ...],         # 合格候选（参数完全一致）
  [("GRM21BR71C104KA01L", "Murata", 0.020,
    {"package": "0805"}, "package"), ...])                # 诱饵（只破坏一个维度）
```

**这样三件套的自洽性由构造保证**，而不是靠手写碰运气。

> 早期版本手写三件套，36 组里只有 12 组合格候选真正通过校验，
> 还有 5 个"诱饵"其实是合法替代料（如 10uF 25V 对 10uF 10V 是耐压更高，本来就该通过）。
> 改为按族构造后，42/42 合格候选通过、84/84 诱饵被拦截。

## 确定性校验器

`app/alternative_check.py` —— 纯代码，不经过 LLM。

### 校验项（按品类分派 4–7 项）

`SPEC_MAP` 共 14 个键（含铝电解），种子数据覆盖其中 13 个二级品类。
`package` / `pins` / `temp` / `lifecycle` 是每类都查的 4 项基础项，其余按品类追加：

| 品类 | 项数 | 检查项 |
|---|---|---|
| MLCC | 7 | package / pins / value / voltage / dielectric_class / temp / lifecycle |
| 钽电容、铝电解 | 7 | package / pins / polarity / value / voltage / temp / lifecycle |
| MOSFET | 7 | package / pins / channel / vds / id / temp / lifecycle |
| 片式电阻 | 6 | package / pins / value / power / temp / lifecycle |
| 功率电感、磁珠 | 6 | package / pins / value / rated_current / temp / lifecycle |
| TVS | 6 | package / pins / polarity / standoff_voltage / temp / lifecycle |
| LDO | 6 | package / pins / value / output_current / temp / lifecycle |
| 晶振、LED | 5 | package / pins / value（频率/颜色） / temp / lifecycle |
| MCU、连接器、PCB | 4 | 仅 package / pins / temp / lifecycle 基础项 |

### 推荐编排接口 `GET /api/alternatives/recommend`

本地工具 `alternative_recommend(source_part_id, top_n=8)` 调用的就是这个接口：

1. 宽召回：同 `category + subCategory`，不做硬约束过滤（与 `alt_search` 相同）
2. `rank_candidates`：用 `similarity()` 按结构化字段加权打分，**只排序不排除**，取 `top_n`（默认 8）
3. 确定性校验：对 top N 逐个 `verify_candidate()`（与 `alt_verify` 同一套规则）

返回 `recallCount` / `rankedCount` / `passedCount` 与 `results`（每项含 `matchScore`、`pass`、`failedChecks`、逐项 `checks`）。
top N 中可能同时含合格与不合格候选，只有 `pass=true` 才可作为"可用替代"推荐。

### 三条关键规则

1. **标称值必须等值**，不是 `>=`
   0.1uF → 1uF 会改变滤波截止频率和去耦特性，是"改变电路参数"而非"不劣化"。
   唯一例外：明确标注"降额替代"且人工确认。

2. **介质只判同族**，不比高低
   C0G（Class I）温度稳定性好但容值做不大且贵；X7R（Class II）容值大但温漂大。
   两者是"不同"，不是"优劣"。用 `C0G > X7R` 判断，等于把"不同"当成"更好"。

3. **耐压/功率/额定电流可以更大**（这是唯一单调的量）

### 单位归一化

```python
parse_quantity("100nF")   # 1e-7
parse_quantity("0.1uF")   # 1e-7   ← 与上面等值
parse_quantity("4u7")     # 4.7e-6 ← 省略小数点的写法
parse_quantity("10kΩ")    # 10000.0
parse_quantity("8MHz")    # 8e6
parse_quantity("4R7")     # 0.0    ← 不支持 R 简写
```

> **不支持 R 简写**（`4R7` = 4.7Ω）。因为 R 既是欧姆后缀也是小数点占位符，语义冲突。
> 如果无条件 `replace("R","")`，`4R7` 会被解析成 `47Ω`（错 10 倍）且不报错。
> 所以数据约定：阻值一律写全形式（`4.7Ω` / `10kΩ` / `1MΩ`）。

## 测试

```bash
# 校验器单测（50 项）
python test_alternative_check.py

# 冒烟测试（15 项，需服务已启动）
python smoke.py

# API 契约测试（49 项，需服务已启动）
python test_api_contract.py
```

当前全部通过：**50 + 15 + 49 = 114 项断言**。

## API 契约

响应格式与 MCP 工具层、前端的约定保持一致，二者都依赖这个结构：

```json
{"code": 200, "message": "操作成功", "data": {...}, "timestamp": 1797157338435}
```

分页结构：

```json
{"records": [...], "total": 209, "current": 1, "size": 10, "pages": 21}
```

### 端点清单

| 域 | 端点 | 对应 MCP 工具 |
|---|---|---|
| 供应商 | `GET /api/suppliers/search` | supplier_query |
| | `GET /api/suppliers/page` | supplier_page |
| | `GET /api/suppliers/get/:id` | supplier_get |
| | `POST /api/suppliers/create` | supplier_create |
| | `PATCH /api/suppliers/update-status/:id` | supplier_update_status |
| 物料 | `GET /api/parts/search` | part_search |
| | `GET /api/parts/page` | part_page |
| | `GET /api/parts/get/:id` | part_query |
| | `GET /api/parts/supplier/:id` | part_by_supplier |
| | `POST /api/parts/create` | part_create |
| 订单 | `GET /api/orders/page` | order_page |
| | `GET /api/orders/get/:id` | order_get |
| | `POST /api/orders/create` | order_create |
| | `PUT /api/orders/update/:id` | order_update |
| | `GET /api/orders/search-details` | order_search_details |
| | `GET /api/orders/statistics` | order_statistics |
| | `PATCH /api/orders/update-status/:id` | order_update_status |
| 库存 | `GET /api/inventory/warning` | inventory_warning |
| | `GET /api/inventory/page` | inventory_page |
| | `GET /api/inventory/check` | inventory_check |
| | `POST /api/inventory/inbound` | inventory_inbound |
| | `POST /api/inventory/outbound` | inventory_outbound |
| | `GET /api/inventory/get/:id` | inventory_get |
| 替代料 | `GET /api/alternatives/search` | alt_search |
| | `GET /api/alternatives/recommend` | （无同名 MCP 工具；由本地工具 `alternative_recommend` 调用） |
| | `POST /api/alternatives/verify` | alt_verify |
| | `POST /api/alternatives/save` | alt_save |

## 已知限制

- 演示用途，读接口无用户级鉴权；写接口强制一次性 `X-Approval-Id` 审批令牌，
  审批签发接口要求 `X-Service-Token`（非回环部署必须使用随机 `SERVICE_TOKEN`）。
  仍不适合直接暴露公网或用于生产。
- 推荐编排接口 `GET /api/alternatives/recommend` 与 `alt_search` 一样不收取审批令牌（只读计算）；
  真正的写入仍只通过 `alt_save`（`POST /api/alternatives/save`），并且服务端会重算校验。
- 无并发控制
- 料号参数按 datasheet 量级设定，未逐项核对全部细节
- 库存/订单数据由固定随机种子生成，每次 `seed.py` 结果一致

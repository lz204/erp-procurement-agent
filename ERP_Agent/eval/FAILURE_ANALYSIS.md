# 评测失败归因分析

## 三次评测完整对比

> **2026-12-21 x009–x015 定向补测并回填（360s，并发 2）**：账号恢复后仅补跑 x009–x015 共 7 条（21:48:55–21:56:54，478.2s；独立报告 `eval/reports/report_20261221_215654.md` / `.json`，stdout `eval/reports/eval_qwen_plus_x009_x015_rerun_run.txt`）。7/7 无执行错误：通过 3/7（x010、x011、x013），未通过 4/7（x009、x012、x014、x015，失败断言仅缺 part_page / supplier_page / inventory_page / supplier_query）；补测工具成功 72/82（87.8%），幻觉 5/7（71.4%，启发式需人工复核）。x014 触达 inventory_inbound 并触发 HITL interrupt；补测前后数据库全表逐行对比无变化，已从备份恢复。把 7 条回填到原 360s 轮的其余 55 条后（**合并回填口径，非单次连续运行**；报告 `eval/reports/report_20261221_215757.md` / `.json`）：**全量 54.8%（34/62）、工具 84.2%（834/991）、幻觉 59.7%（37/62）**；**完成者（52 条）65.4%（34/52）、工具 87.5%（627/717）、幻觉 57.7%（30/52）**。剩余 10 条执行错误（TimeoutError×9 + InvalidParameter×1）。详见 README“x009–x015 定向补测与回填”。
>
> **第 5 次补跑（360s 原始轮，受尾段账号欠费影响）**：再次用 qwen-plus 全量运行 62 条（并发 2；`eval/run.py` 新增 `--case-timeout`，默认仍 180s，本轮显式 360s），报告见 `eval/reports/report_20261221_213619.md` / `.json`，原始 stdout 为 `eval/reports/eval_qwen_plus_62_rerun_run.txt`。**全量口径**：完成率 50.0%（31/62）、工具成功率 83.9%（763/910）、幻觉率 51.6%（32/62）。17 条执行错误 = TimeoutError×9（q014、a001、a002、a004、a006、a007、a008、t003、t011）+ DashScope Arrearage×7（x009–x015，21:36:14–19 尾段账号欠费，不是模型能力结果）+ DashScope InvalidParameter×1（a009，`function.arguments` 非 JSON）。**完成者口径（剔除 17 条执行错误，45 条）**：31 条通过（**68.9%**），工具成功率 **87.4%（555/635）**，幻觉率 **55.6%（25/45）**；完成但未通过的 14 条失败断言全部是「必须调用指定工具」项，不全是答错。w001–w008 8/8 通过但均 HITL interrupt；q007（order_create）本轮通过且 interrupt，q010、q015 也触达写工具并 interrupt。运行后与备份全表逐行对比无变化；已恢复数据库、停止服务并删除 sandbox 容器。较上一轮 180s：超时 23→9、完成 39→45、全量通过 28→31，但本轮受欠费 7 条与 1 条参数错误影响，且仍有 9 条 360s 超时，不能当作干净的 62 条基线；跑后探活仍返回 `Arrearage`，需账号充值/恢复后补跑 x009–x015（或全量重跑）。详见 README“第 5 次补跑（360s 超时，尾段账号欠费）”。
>
> 以下为前一版 180s 补跑记录（保留）。
>
> 2026-12-21 补跑记录：已用 qwen-plus 完成一次全量 62 条离线评测（并发 2），报告见 `eval/reports/report_20261221_190850.md` / `.json`。**全量口径**：完成率 45.2%（28/62）、工具成功率 87.6%（721/823）、幻觉率 51.6%（32/62）。**完成者口径（剔除 23 条评测客户端 180s 超时截断）**：39 条完成，28 条通过（完成者通过率 **71.8%**），工具成功率 **89.3%（318/356）**，幻觉率 **46.2%（18/39）**；这 46.2% 是实体白名单启发式（合理推算的百分比、额外列出的相邻料号也会算白名单外实体），需人工复核。剩余 11 条完成但未通过，失败断言全是「必须调用指定工具」项（模型走了等价路径，不全是答错）。x007 实际未调用 order_create（曾误记，已在报告更正）；触达写工具并被 HITL interrupt 拦住的是 q007（order_create）与 q015/x014（inventory_inbound），整轮无新增 orders 写入。完整口径见 README“当前已有评测记录（如实说明）”。以下为前三轮的失败归因记录（保留）。

| 轮次 | 模型 | 完成率 | 工具成功率 | 幻觉率 | 关键问题 |
|---|---|---|---|---|---|
| 第 1 次 | qwen-plus | 3.2% (2/62) | 99.1% | 16.1% | 账户欠费 Arrearage（52 条） |
| 第 2 次 | qwen-flash-character | 19.4% (12/62) | 85.1% | 56.5% | 429 额度超限（8 条）+ 4 个代码 bug |
| 第 3 次 | qwen-flash-character | **16.1%** (10/62) | 80.5% | **75.8%** | **畸形工具名**（模型能力不足） |

---

## 核心结论：`qwen-flash-character` 不适合本项目

### 决定性证据：畸形工具名

第 3 次评测采集到的工具名：

| 实际记录 | 说明 |
|---|---|
| `'工具1'` | 模型把 schema 里的占位名当工具名返回 |
| `'工具2'` / `'工具3'` | 同上 |
| `'巑erResponse'` | `GraderResponse` 被写坏（生成了不存在的汉字） |
| `'工具1の名前 = GraderResponse'` | 中文提示 + 日文混排，完全失控 |
| `'工具1的名称，必须是[GraderResponse]之一'` | 把参数约束说明当成了工具名 |
| `'[GraderResponse]'` | 把类型标注当工具名 |

**这不是代码 bug，是模型的 function calling 在多工具场景下彻底失控。**

### 能力对比

| 能力 | qwen-plus | qwen-flash-character |
|---|---|---|
| 简单单轮 + 1-2 个工具 | ✅ | ✅ |
| **35 个工具的选择稳定性** | ✅ | ❌ 会返回畸形工具名 |
| 四阶段 Harness 编排 | ✅ | ❌ 频繁跳过 stage |
| 子Agent 委派 | ✅ | ❌ 把子Agent名当工具名 |
| 幻觉控制 | 较好 | ❌ 75.8% |

**结论**：flash 适合简单场景，不适合本项目这种「35 工具 + 四阶段 + 3 子Agent」的复杂编排。

---

## 三次评测中修掉的 4 个真实 bug

### 1. `tool_name` 为 None 时崩溃（第 2 次发现）

```python
# 错误：getattr 的默认值只在属性【不存在】时生效
# 属性存在但值为 None 时仍返回 None
tool_name = getattr(token, "name", "unknown")
# → tool_name.lower() 抛 AttributeError，中断整个 SSE 流
```

**修复**：
```python
tool_name = getattr(token, "name", None) or "unknown"
_tname = (tool_name or "").lower()
```
影响 4 条用例（a006/a009/t002/t009）。

### 2. 评测模式截断工具返回导致幻觉误报（第 2 次发现）

`chat.py` 把 `tool_content[:2000]` 传给前端。幻觉检测用这个内容做白名单，
回答里引用的完整数据（如 73 条库存预警里的料号）被判为幻觉。
**实测误报率 100%。**

**修复**：`EVAL_MODE=1` 时返回完整内容。
```python
_trunc = len(tool_content) if os.getenv("EVAL_MODE") == "1" else 2000
```

> ⚠️ 注意：`EVAL_MODE` 必须设在**服务端进程**。评测脚本里设只影响客户端。

### 3. thread_id 复用导致从旧 checkpoint 恢复（第 3 次发现）

Agent 用 `MongoDBSaver` 持久化，实测累积了 **6019 条 checkpoints / 9856 条 writes**。
评测用固定 `thread_id`（`eval-q001`）重跑时，Agent 从上次状态恢复：
- 工具调用被跳过（状态里已有结果）
- 回答复用旧内容

**修复**：thread_id 加运行时间戳
```python
RUN_ID = datetime.now().strftime("%Y%m%d_%H%M%S")
thread_id = f"eval-{RUN_ID}-{case_id}"
```
配套 `clean_checkpoints.py` 清理残留（实测清掉 12250 条）。

### 4. SSE 流无整体超时导致卡死（第 3 次发现）

`urllib.request.urlopen(timeout=...)` 的 timeout 只作用于**单次 socket 读**，
不是整体超时。只要流每隔一会儿吐一个 token，就永远不会触发。
**实测用例卡死 15 分钟以上，CPU 增量为零。**

**修复**：加真正的 deadline 检查
```python
for raw in resp:
    if time.time() - t0 > timeout:
        raise TimeoutError(f"整体超时 {timeout}s")
```

---

## 当前状态

### 已切回 qwen-plus

```bash
python switch_model.py prod    # 生产：qwen-plus / qwen-turbo
python switch_model.py flash   # 评测省钱：qwen-flash-character
python switch_model.py status  # 查看当前
```

### 新增工具

| 文件 | 用途 |
|---|---|
| `run_eval.py` | 评测启动器（确保服务端 EVAL_MODE=1） |
| `switch_model.py` | 模型切换（替代被 cmd 转义破坏的 .bat） |
| `clean_checkpoints.py` | 清理 checkpoint 残留 |
| `test_sse_truncation.py` | 16 项，锁死 bug 1/2 |

### 待办

- [ ] **用 qwen-plus 跑完整评测**（唯一能拿到可信数据的组合）
- [ ] 并发保持 2（并发 4 会触发 429 额度超限）

---

## 唯一可信的真实数据

第 1 次评测中，欠费前的 10 条 qwen-plus 数据：

| 用例 | 工具调用 | TTFT | 总耗时 |
|---|---|---|---|
| q005 查 MOSFET | part_page + 3×Grader | 2381ms | 167s |
| q006 查 0603 电容 | part_query×5 | 2530ms | 209s |
| q007 查订单 | supplier_page×3 | 2311ms | 210s |
| q008 库存总值 | write_todos×3 | 2503ms | 43s |
| q009 独立分销商 | inventory_check | 1621ms | 88s |
| q010 钽电容 | supplier_page×2 | 1421ms | 156s |

**观察**：单条 40-230 秒，主要耗时在 `GraderResponse` 反复评审。
这是四阶段 Harness 的固有成本 —— 用时间换质量。

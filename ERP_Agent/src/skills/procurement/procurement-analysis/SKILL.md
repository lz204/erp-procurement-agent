---
name: procurement-analysis
description: 采购分析5步流程 - 供应商/元器件/库存深度数据分析与可视化
scope: procurement
version: 1.0.0
---

# 采购分析操作手册

## 概述
本技能定义了采购分析专家的标准5步分析流程，用于对供应商、元器件、库存数据进行深度分析并生成可视化报告。

## 5步分析流程

### Step 1: 数据采集
- 调用 `supplier_query` / `supplier_page` 获取供应商数据
- 调用 `part_search` / `part_page` 获取元器件数据
- 调用 `inventory_warning` / `inventory_page` 获取库存数据
- 调用 `order_search_details` / `order_statistics` 获取订单数据

### Step 2: 数据清洗与整理
- 使用 pandas DataFrame 整理原始数据
- 处理缺失值、异常值
- 统一数据格式（日期、金额、数量）
- 计算衍生指标（均价、占比、增长率）

### Step 3: 多维度分析
根据用户需求选择分析维度：
- **价格分析**: 同类元器件不同供应商价格对比
- **质量分析**: 供应商信用评级分布、合格率
- **交付分析**: 交货准时率、平均交货周期
- **库存分析**: 安全库存达标率、周转率
- **趋势分析**: 月度采购金额/数量变化趋势

### Step 4: 可视化生成
- 调用 `generate_chart` 工具生成图表
- 参考 `/skills/procurement/chart_params.md` 选择合适图表类型
- **只用已实现的 16 种类型**（box_plot/violin/treemap/polar/funnel/gauge/
  kpi_card/candlestick/ohlc/sankey 未实现，调用会直接返回明确错误提示，不会生成图表）
- 常用图表：
  - 供应商对比 → 分组柱状图 (grouped_bar)
  - 价格趋势 → 折线图 (line)
  - 占比分布 → 饼图 (pie) / 环形图 (donut)
  - 库存预警 → 横向柱状图 (horizontal_bar)
  - 多维评估 → 雷达图 (radar)
  - 单价分布 → 直方图 (histogram)

### Step 5: 报告输出
- 汇总分析结论（Markdown格式）
- 包含关键数据表格
- 附带图表文件路径
- 给出采购建议

## 元器件采购的专属分析维度

除通用维度外，元器件采购还应关注：

| 维度 | 数据来源 | 为什么重要 |
|---|---|---|
| **停产物料影响面** | `part_page(lifecycle="EOL")` + `order_search_details` | EOL 物料还有多少在采购？替代方案是否就绪 |
| **单一供应商依赖度** | `part_by_supplier` 交叉统计 | 某品类只有一家供货，断供风险高 |
| **供应商层级分布** | `supplier_page` 的 tier 字段 | 原厂/代理/分销商占比，反映供应链稳定性 |
| **正品风险敞口** | 独立分销商采购金额占比 | 独立分销商占比过高时需预警 |
| **交期 vs 库存** | `leadTimeDays` + `inventory.currentQuantity` | 交期长的物料需要更高安全库存 |
| **封装标准化程度** | `part_page` 按 package 聚合 | 封装种类过多会增加贴片成本和错料风险 |

## 输出格式模板
```markdown
## 📊 [分析主题] 分析报告

### 数据概览
| 指标 | 数值 |
|------|------|
| ... | ... |

### 分析结论
1. ...
2. ...

### 图表
![图表标题](/path/to/chart.png)

### 采购建议
- ...
```

## 注意事项
- 数据量大时分页获取（每页50条）
- 图表中文显示需设置 matplotlib 字体
- 金额统一保留2位小数
- 分析结果需客观，避免主观臆断

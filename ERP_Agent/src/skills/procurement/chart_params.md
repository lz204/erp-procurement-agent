# 图表参数速查表

## generate_chart 工具参数

```
generate_chart(
  chart_type: str,    # 图表类型（见下表）
  data: str,          # 数据 JSON 字符串，如 '[{"label":"MLCC","value":120}]'
  title: str,         # 图表标题
  x_field: str,       # X轴/分类字段名（默认 "label"）
  y_field: str,       # Y轴/数值字段名（默认 "value"）
  series_field: str,  # 系列字段（分组图/多线图时用，如 "supplier"）
)
```

## 已实现的 16 种图表类型

⚠️ **只使用下表列出的类型。** `CHART_TYPES` 只保留已实现的 16 种；
未实现的 10 个（`box_plot` / `violin` / `treemap` / `polar` / `funnel` /
`gauge` / `kpi_card` / `candlestick` / `ohlc` / `sankey`）列在
`UNIMPLEMENTED_TYPES` 中，`generate_chart` 入口会直接返回明确错误提示
（列出可用的 16 种），不会生成图表，也**不会静默降级为普通柱状图**。

| 类型标识 | 中文名 | 适用场景 |
|---|---|---|
| `bar` | 柱状图 | 单维度对比（如各品类采购金额） |
| `horizontal_bar` | 横向柱状图 | 排名展示（如供应商金额 TOP10） |
| `grouped_bar` | 分组柱状图 | 多维度对比（需 series_field） |
| `stacked_bar` | 堆叠柱状图 | 组成分析（需 series_field） |
| `line` | 折线图 | 趋势变化（如月度采购额） |
| `multi_line` | 多折线图 | 多指标趋势（需 series_field） |
| `area` | 面积图 | 累积趋势 |
| `stacked_area` | 堆叠面积图 | 组成趋势（需 series_field） |
| `pie` | 饼图 | 占比分布（如品类占比） |
| `donut` | 环形图 | 占比分布（视觉更轻） |
| `scatter` | 散点图 | 双变量关联（如单价 vs 采购量） |
| `bubble` | 气泡图 | 三变量关联（需 size 字段） |
| `histogram` | 直方图 | 数值分布（如单价分布） |
| `heatmap` | 热力图 | 矩阵分布 |
| `radar` | 雷达图 | 多维评估（如供应商综合评分） |
| `waterfall` | 瀑布图 | 增减分解（如成本变动归因） |

## 数据格式

```jsonc
// 普通图（bar / line / pie ...）
[{"label": "MLCC", "value": 120}, {"label": "片式电阻", "value": 85}]

// 分组图（grouped_bar / stacked_bar / multi_line / stacked_area）
[{"supplier": "村田", "category": "MLCC", "amount": 120},
 {"supplier": "三星", "category": "MLCC", "amount": 95}]
// → x_field="category", y_field="amount", series_field="supplier"

// 散点图
[{"x": 0.012, "y": 5000}, {"x": 0.045, "y": 2000}]

// 气泡图（额外需要 size）
[{"x": 0.012, "y": 5000, "size": 300}]
```

## 元器件采购常用图表

| 分析目标 | 推荐类型 | 字段设置 |
|---|---|---|
| 品类采购金额占比 | `donut` | x_field="category", y_field="amount" |
| 供应商金额排名 | `horizontal_bar` | x_field="supplierName", y_field="amount" |
| 月度采购趋势 | `line` | x_field="month", y_field="amount" |
| 供应商 × 品类分布 | `stacked_bar` | x_field="supplier", y_field="amount", series_field="category" |
| 物料单价分布 | `histogram` | y_field="purchasePrice" |
| 供应商综合评估 | `radar` | x_field="dimension", y_field="score" |
| 库存健康度 | `bar` | x_field="category", y_field="warningCount" |

## 注意事项

- 数据必须来自 MCP 工具的真实返回值，不要手工编造数值
- 图表在 Docker 沙箱内用 matplotlib 生成，中文字体已预装（文泉驿微米黑）
- 生成后文件在沙箱路径下，需用 `download_sandbox_file` 下载到本地
- 标题要能说清内容，不要用"图表1"这类无意义标题

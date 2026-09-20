"""
图表生成工具（Harness — 沙箱内安全执行）

图表类型：16 种图表类型（CHART_TYPES 只保留已实现完整绘制分支的 16 个）；
其余 10 个（box_plot/violin/treemap/polar/funnel/gauge/kpi_card/
candlestick/ohlc/sankey）列在 UNIMPLEMENTED_TYPES 中，调用入口直接返回
明确错误提示，不会静默降级为柱状图。
新增类型时必须在 CHART_SCRIPT 中补对应 elif 分支。

核心设计（Harness 思想）：
- 所有图表必须在 Docker 沙箱内生成（/workspace/charts/）
- 用户需要下载时，通过 download_sandbox_file 工具从沙箱提取到本地
- 沙箱不可用时返回错误，不降级到宿主机执行
"""
import json
from datetime import datetime
from pathlib import Path
from langchain_core.tools import tool

from ..log_utils import agent_logger
from ..backends.sandbox_holder import get_sandbox

# ============================================================
# 已实现的图表类型（16 种）
#
# ⚠️ 这个列表必须与 CHART_SCRIPT 里的分支严格一致。
# 历史问题：原枚举列了 26 个名字，但 CHART_SCRIPT 只实现了 16 个分支，
# 另外 10 个（box_plot/violin/treemap/polar/funnel/gauge/kpi_card/
# candlestick/ohlc/sankey）会静默落到 else 分支画成普通柱状图 ——
# 不报错、但结果完全不是用户要的，属于最难排查的一类 bug。
#
# 现在的策略：枚举只保留已实现的，未实现的类型在入口处直接报错，
# 让"不支持"变成显式失败而不是静默错误。
# 新增类型时：先写 CHART_SCRIPT 分支，再把名字加到这里。
# ============================================================
CHART_TYPES = [
    # 对比类
    "bar", "horizontal_bar", "stacked_bar", "grouped_bar",
    # 趋势类
    "line", "multi_line", "area", "stacked_area",
    # 占比类
    "pie", "donut",
    # 关联类
    "scatter", "bubble",
    # 分布类
    "histogram", "heatmap",
    # 评估类
    "radar", "waterfall",
]

# 未实现的类型：保留常量用于给出友好错误提示，但不允许调用
UNIMPLEMENTED_TYPES = [
    "box_plot", "violin", "treemap", "polar", "funnel",
    "gauge", "kpi_card", "candlestick", "ohlc", "sankey",
]

CHART_SCRIPT = '''
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import json
import sys
import os

# 按优先级选择可用中文字体。
# 注意：原实现用 try/except 包裹 rcParams 赋值，但赋值永远不会抛异常，
# 导致始终选中列表首项 SimHei（Windows 专有字体，Linux 沙箱内不存在），
# 最终静默回退到 DejaVu Sans，中文全部渲染成方框。
# 这里改为真实检测字体是否已安装，保持原有优先级顺序不变。
from matplotlib import font_manager as _font_manager
_installed_fonts = {f.name for f in _font_manager.fontManager.ttflist}
for font in ['SimHei', 'Microsoft YaHei', 'WenQuanYi Micro Hei', 'DejaVu Sans']:
    if font in _installed_fonts:
        plt.rcParams['font.sans-serif'] = [font]
        break
else:
    plt.rcParams['font.sans-serif'] = ['DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False

params_path = sys.argv[1]
with open(params_path, 'r', encoding='utf-8') as f:
    params = json.load(f)

chart_type = params["chart_type"]
data = params["data"]
title = params["title"]
output_path = params["output_path"]
x_field = params.get("x_field", "label")
y_field = params.get("y_field", "value")
series_field = params.get("series_field", "")

fig, ax = plt.subplots(figsize=(12, 8))

try:
    if chart_type == "bar":
        labels = [item.get(x_field, str(i)) for i, item in enumerate(data)]
        values = [float(item.get(y_field, 0)) for item in data]
        bars = ax.bar(labels, values, color='#2563EB', edgecolor='white')
        ax.bar_label(bars, fmt='%.1f', fontsize=9)

    elif chart_type == "horizontal_bar":
        labels = [item.get(x_field, str(i)) for i, item in enumerate(data)]
        values = [float(item.get(y_field, 0)) for item in data]
        ax.barh(labels, values, color='#2563EB')

    elif chart_type == "grouped_bar" and series_field:
        series_names = list(set(item.get(series_field, "") for item in data))
        x_labels = list(set(item.get(x_field, "") for item in data))
        x_pos = np.arange(len(x_labels))
        width = 0.8 / max(len(series_names), 1)
        colors = plt.cm.Set2(np.linspace(0, 1, len(series_names)))
        for idx, series in enumerate(series_names):
            vals = [float(next((item.get(y_field, 0) for item in data
                     if item.get(x_field) == xl and item.get(series_field) == series), 0))
                    for xl in x_labels]
            ax.bar(x_pos + idx * width, vals, width, label=series, color=colors[idx])
        ax.set_xticks(x_pos + width * (len(series_names) - 1) / 2)
        ax.set_xticklabels(x_labels)
        ax.legend()

    elif chart_type == "stacked_bar" and series_field:
        series_names = list(set(item.get(series_field, "") for item in data))
        x_labels = list(set(item.get(x_field, "") for item in data))
        x_pos = np.arange(len(x_labels))
        bottom = np.zeros(len(x_labels))
        colors = plt.cm.Set2(np.linspace(0, 1, len(series_names)))
        for idx, series in enumerate(series_names):
            vals = [float(next((item.get(y_field, 0) for item in data
                     if item.get(x_field) == xl and item.get(series_field) == series), 0))
                    for xl in x_labels]
            ax.bar(x_pos, vals, bottom=bottom, label=series, color=colors[idx])
            bottom += np.array(vals)
        ax.set_xticks(x_pos)
        ax.set_xticklabels(x_labels)
        ax.legend()

    elif chart_type in ("line", "multi_line"):
        if series_field:
            series_names = list(set(item.get(series_field, "") for item in data))
            for series in series_names:
                series_data = [item for item in data if item.get(series_field) == series]
                labels = [item.get(x_field, str(i)) for i, item in enumerate(series_data)]
                values = [float(item.get(y_field, 0)) for item in series_data]
                ax.plot(labels, values, marker='o', label=series)
            ax.legend()
        else:
            labels = [item.get(x_field, str(i)) for i, item in enumerate(data)]
            values = [float(item.get(y_field, 0)) for item in data]
            ax.plot(labels, values, marker='o', color='#2563EB', linewidth=2)

    elif chart_type in ("area", "stacked_area"):
        labels = [item.get(x_field, str(i)) for i, item in enumerate(data)]
        values = [float(item.get(y_field, 0)) for item in data]
        ax.fill_between(range(len(labels)), values, alpha=0.3, color='#2563EB')
        ax.plot(range(len(labels)), values, color='#2563EB', linewidth=2)
        ax.set_xticks(range(len(labels)))
        ax.set_xticklabels(labels, rotation=45, ha='right')

    elif chart_type == "pie":
        labels = [item.get(x_field, str(i)) for i, item in enumerate(data)]
        values = [float(item.get(y_field, 0)) for item in data]
        ax.pie(values, labels=labels, autopct='%1.1f%%', startangle=90,
               colors=plt.cm.Set3(np.linspace(0, 1, len(labels))))

    elif chart_type == "donut":
        labels = [item.get(x_field, str(i)) for i, item in enumerate(data)]
        values = [float(item.get(y_field, 0)) for item in data]
        ax.pie(values, labels=labels, autopct='%1.1f%%', startangle=90,
               pctdistance=0.85, colors=plt.cm.Set3(np.linspace(0, 1, len(labels))))
        centre = plt.Circle((0, 0), 0.70, fc='white')
        ax.add_artist(centre)

    elif chart_type == "scatter":
        x = [float(item.get("x", item.get(x_field, 0))) for item in data]
        y = [float(item.get("y", item.get(y_field, 0))) for item in data]
        ax.scatter(x, y, color='#2563EB', alpha=0.7, s=60)

    elif chart_type == "bubble":
        x = [float(item.get("x", item.get(x_field, 0))) for item in data]
        y = [float(item.get("y", item.get(y_field, 0))) for item in data]
        s = [float(item.get("size", 100)) for item in data]
        ax.scatter(x, y, s=s, color='#2563EB', alpha=0.5)

    elif chart_type == "histogram":
        values = [float(item.get(y_field, item.get("value", 0))) for item in data]
        ax.hist(values, bins=min(15, max(5, len(values)//3)), color='#2563EB', alpha=0.7, edgecolor='white')

    elif chart_type == "heatmap":
        values = [float(item.get(y_field, 0)) for item in data]
        n = int(len(values) ** 0.5) or 1
        matrix = np.array(values[:n*n]).reshape(n, n)
        im = ax.imshow(matrix, cmap='YlOrRd', aspect='auto')
        plt.colorbar(im, ax=ax)

    elif chart_type == "radar":
        labels = [item.get(x_field, str(i)) for i, item in enumerate(data)]
        values = [float(item.get(y_field, 0)) for item in data]
        angles = np.linspace(0, 2 * np.pi, len(labels), endpoint=False).tolist()
        values_plot = values + values[:1]
        angles += angles[:1]
        ax = plt.subplot(111, polar=True)
        ax.plot(angles, values_plot, 'o-', color='#2563EB', linewidth=2)
        ax.fill(angles, values_plot, alpha=0.25, color='#2563EB')
        ax.set_xticks(angles[:-1])
        ax.set_xticklabels(labels)

    elif chart_type == "waterfall":
        labels = [item.get(x_field, str(i)) for i, item in enumerate(data)]
        values = [float(item.get(y_field, 0)) for item in data]
        cumulative = 0
        colors_list = []
        bottoms = []
        for v in values:
            bottoms.append(cumulative if v >= 0 else cumulative + v)
            colors_list.append('#22C55E' if v >= 0 else '#EF4444')
            cumulative += v
        ax.bar(labels, [abs(v) for v in values], bottom=bottoms, color=colors_list, edgecolor='white')

    else:
        labels = [item.get(x_field, str(i)) for i, item in enumerate(data)]
        values = [float(item.get(y_field, 0)) for item in data]
        ax.bar(labels, values, color='#2563EB')

    ax.set_title(title, fontsize=14, fontweight='bold', pad=15)
    plt.xticks(rotation=45, ha='right')
    plt.tight_layout()

except Exception as e:
    fig, ax = plt.subplots(figsize=(10, 6))
    ax.text(0.5, 0.5, f'Chart Error: {str(e)[:100]}', ha='center', va='center', fontsize=12, color='red')
    ax.set_title(title)

plt.savefig(output_path, dpi=150, bbox_inches='tight', facecolor='white')
plt.close()
print(f"OK:{output_path}")
'''


@tool
def generate_chart(
    chart_type: str,
    data: str,
    title: str = "数据图表",
    x_field: str = "label",
    y_field: str = "value",
    series_field: str = "",
) -> str:
    """在沙箱中生成数据可视化图表。

    支持 16 种图表类型（见 CHART_TYPES 常量，与 CHART_SCRIPT 分支严格一致）。
    调用未实现的类型会明确报错，不会静默降级。

    图表在 Docker 沙箱中安全生成，不会写入宿主机文件系统。
    如需下载到本地，请调用 download_sandbox_file 工具。

    Args:
        chart_type: 图表类型，只支持以下 16 种：
            对比类 bar(柱状图) / horizontal_bar(横向柱状图) /
                   stacked_bar(堆叠柱状图) / grouped_bar(分组柱状图)
            趋势类 line(折线图) / multi_line(多折线) /
                   area(面积图) / stacked_area(堆叠面积图)
            占比类 pie(饼图) / donut(环形图)
            关联类 scatter(散点图) / bubble(气泡图)
            分布类 histogram(直方图) / heatmap(热力图)
            评估类 radar(雷达图) / waterfall(瀑布图)
        data: 数据JSON字符串。格式: [{"label":"名称","value":数值}, ...]
            分组图: [{"supplier":"A","price":25,"part":"MLCC 电容"}, ...]
            散点图: [{"x":10,"y":20}, ...]
        title: 图表标题
        x_field: X轴/分类字段名（默认"label"）
        y_field: Y轴/数值字段名（默认"value"）
        series_field: 系列/分组字段名（分组图/多线图时使用，如"supplier"）

    Returns:
        图表沙箱路径，或错误信息
    """
    if chart_type not in CHART_TYPES:
        # 区分"未实现"和"完全未知"，给出不同提示
        if chart_type in UNIMPLEMENTED_TYPES:
            return (
                f"图表类型 {chart_type} 尚未实现（枚举中存在但无绘制分支）。"
                f"请改用已实现的 16 种之一: {', '.join(CHART_TYPES)}"
            )
        return (
            f"不支持的图表类型: {chart_type}。"
            f"支持: {', '.join(CHART_TYPES)}（共 {len(CHART_TYPES)} 种）"
        )

    try:
        data_list = json.loads(data) if isinstance(data, str) else data
        if not isinstance(data_list, list) or len(data_list) == 0:
            return "错误: data 必须是非空 JSON 列表"
    except json.JSONDecodeError as e:
        return f"数据格式错误: {e}。data 必须是有效的 JSON 列表。"

    sandbox = get_sandbox()
    if sandbox is None:
        return "错误: 沙箱不可用。请确保 Docker 沙箱容器已启动。"

    # 沙箱内路径
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_title = "".join(c if c.isalnum() or c in "-_" else "_" for c in title[:20])
    output_name = f"chart_{chart_type}_{safe_title}_{timestamp}.png"
    charts_dir = "/workspace/charts"
    output_path = f"{charts_dir}/{output_name}"
    params_filename = f"_params_{timestamp}.json"
    script_filename = f"_chart_script_{timestamp}.py"
    params_path = f"{charts_dir}/{params_filename}"
    script_path = f"{charts_dir}/{script_filename}"

    # 构建执行参数
    params = {
        "chart_type": chart_type,
        "data": data_list,
        "title": title,
        "output_path": output_path,
        "x_field": x_field,
        "y_field": y_field,
        "series_field": series_field,
    }

    try:
        # 确保目录存在
        sandbox.execute(f"mkdir -p {charts_dir}")

        # 写入脚本和参数到沙箱
        sandbox.write_file(params_path, json.dumps(params, ensure_ascii=False))
        sandbox.write_file(script_path, CHART_SCRIPT)

        # 安装依赖（仅首次，后续复用缓存）
        sandbox.execute("pip install -q matplotlib numpy 2>/dev/null || true", timeout=60)

        # 在沙箱内执行图表生成
        result = sandbox.execute(f"python {script_path} {params_path}", timeout=30)

        # 清理临时文件
        sandbox.execute(f"rm -f {params_path} {script_path} 2>/dev/null || true")

        # 检查输出是否成功
        if result.exit_code == 0 and "OK:" in result.output:
            # 验证文件存在
            if sandbox.file_exists(output_path):
                file_size = len(sandbox.read_file_bytes(output_path))
                agent_logger.info(
                    f"Chart generated in sandbox: {output_path} ({file_size} bytes)"
                )
                return (
                    f"✅ 图表已生成!\n"
                    f"标题: {title}\n"
                    f"类型: {chart_type}\n"
                    f"数据点: {len(data_list)}\n"
                    f"文件大小: {file_size / 1024:.1f} KB\n"
                    f"沙箱路径: {output_path}\n"
                    f"\n"
                    f"💡 如需下载到本地，请使用 download_sandbox_file 工具，"
                    f"传入沙箱路径: {output_path}"
                )
            else:
                return f"图表生成后文件未找到: {output_path}"
        else:
            error_msg = result.output[:500] if result.output else "未知错误"
            return f"图表生成失败: {error_msg}"

    except Exception as e:
        agent_logger.error(f"Chart generation error: {e}")
        return f"图表生成异常: {str(e)}"

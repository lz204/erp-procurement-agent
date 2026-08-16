"""Mock ERP — 3C 电子元器件采购后端

自建 3C 仿真 ERP，提供物料、供应商、订单、库存与替代料 5 个域的 REST 接口。
契约对齐 ERP_Agent 的 MCP 工具层，并包含 alternatives 替代料域（3 个接口）。

启动：uvicorn app.main:app --port 8081
"""

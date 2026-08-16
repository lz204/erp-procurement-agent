"""SQLite 存储层

设计要点：
1. 用 stdlib sqlite3，零外部依赖 —— clone 下来 pip install fastapi uvicorn 就能跑
2. `spec` 这类品类差异字段用 JSON 文本存，避免为 8 大品类建 8 张表
3. 所有写操作走 upsert（业务主键：supplierCode / partCode / orderNumber），
   seed.py 重复运行不产生重复数据
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable

DB_PATH = Path(__file__).parent.parent / "erp.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS suppliers (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    supplierCode    TEXT UNIQUE NOT NULL,
    name            TEXT NOT NULL,
    tier            TEXT,               -- original / authorized / independent
    authorizedBrands TEXT,              -- JSON array
    authCertExpiry  TEXT,
    contactPerson   TEXT,
    phone           TEXT,
    email           TEXT,
    address         TEXT,
    creditRating    TEXT,               -- A/B/C/D
    paymentTerms    TEXT,
    leadTimeDays    INTEGER,
    minOrderAmount  REAL,
    status          INTEGER DEFAULT 1,  -- 1=合作中 0=已停止
    deleted         INTEGER DEFAULT 0,
    createTime      TEXT,
    updateTime      TEXT
);

CREATE TABLE IF NOT EXISTS parts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    partCode            TEXT UNIQUE NOT NULL,
    name                TEXT NOT NULL,
    category            TEXT,           -- 一级：被动元件/分立半导体/...
    subCategory         TEXT,           -- 二级：MLCC/片式电阻/...
    manufacturer        TEXT,           -- 原厂
    model               TEXT,
    specification       TEXT,
    package             TEXT,           -- 封装，替代料硬约束
    spec                TEXT,           -- JSON：结构化参数
    unit                TEXT,
    purchasePrice       REAL,
    suggestedRetailPrice REAL,
    stockWarningValue   INTEGER,
    supplierId          INTEGER,
    lifecycle           TEXT,           -- 量产/NRND/EOL/缺货
    leadTimeDays        INTEGER,
    moq                 INTEGER,
    rohs                INTEGER DEFAULT 1,
    description         TEXT,
    deleted             INTEGER DEFAULT 0,
    createTime          TEXT,
    updateTime          TEXT
);

CREATE TABLE IF NOT EXISTS orders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    orderNumber TEXT UNIQUE NOT NULL,
    totalAmount REAL,
    status      INTEGER DEFAULT 0,      -- 0待审核 1已审核 2已发货 3已收货 4已完成
    remark      TEXT,
    orderTime   TEXT,
    deleted     INTEGER DEFAULT 0,
    createTime  TEXT,
    updateTime  TEXT
);

CREATE TABLE IF NOT EXISTS order_details (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    orderId   INTEGER NOT NULL,
    partId    INTEGER,
    quantity  INTEGER,
    unitPrice REAL,
    isAlternative INTEGER DEFAULT 0,    -- 本行是否用了替代料
    remark    TEXT
);

CREATE TABLE IF NOT EXISTS inventory (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    partId            INTEGER UNIQUE NOT NULL,
    currentQuantity   INTEGER DEFAULT 0,
    reservedQty       INTEGER DEFAULT 0,
    inTransitQty      INTEGER DEFAULT 0,
    safetyStock       INTEGER DEFAULT 0,
    warehouseLocation TEXT,
    updateTime        TEXT
);

CREATE TABLE IF NOT EXISTS alternatives (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sourcePartId    INTEGER NOT NULL,
    candidatePartId INTEGER NOT NULL,
    relationType    TEXT,
    matchScore      REAL,
    source          TEXT,               -- original/authorized/llm/manual
    verification    TEXT,               -- JSON：逐项校验结果
    llmReason       TEXT,
    riskNote        TEXT,
    status          TEXT DEFAULT 'pending',
    approvedBy      TEXT,
    createTime      TEXT,
    updateTime      TEXT,
    UNIQUE(sourcePartId, candidatePartId)
);

CREATE INDEX IF NOT EXISTS idx_parts_category  ON parts(category, subCategory);
CREATE INDEX IF NOT EXISTS idx_parts_supplier  ON parts(supplierId);
CREATE INDEX IF NOT EXISTS idx_parts_lifecycle ON parts(lifecycle);
CREATE INDEX IF NOT EXISTS idx_od_order        ON order_details(orderId);
CREATE INDEX IF NOT EXISTS idx_od_part         ON order_details(partId);
CREATE INDEX IF NOT EXISTS idx_alt_source      ON alternatives(sourcePartId);

-- 审批令牌：写操作必须携带 approval_id，防止绕过 HITL 直接调 REST
CREATE TABLE IF NOT EXISTS approvals (
    approval_id  TEXT PRIMARY KEY,
    tool_name    TEXT NOT NULL,
    approver     TEXT NOT NULL,           -- 审批人 user_id（服务端记录）
    decision     TEXT NOT NULL,           -- approved / rejected
    thread_id    TEXT,
    args_digest  TEXT,                    -- 审批时参数的摘要，防偷换参数
    used         INTEGER DEFAULT 0,
    used_at      TEXT,
    created_at   TEXT,
    expires_at   TEXT
);
"""


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    conn = get_conn()
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def row_to_dict(row: sqlite3.Row, json_fields: Iterable[str] = ()) -> dict[str, Any]:
    """把 sqlite3.Row 转 dict，并解析指定 JSON 字段。"""
    d = dict(row)
    for f in json_fields:
        if f in d and isinstance(d[f], str) and d[f]:
            try:
                d[f] = json.loads(d[f])
            except (json.JSONDecodeError, TypeError):
                pass
    return d


def paginate(records: list, current: int, size: int) -> dict:
    """统一分页结构 —— 必须与前端/MCP 期望的字段名一致。"""
    total = len(records)
    pages = (total + size - 1) // size if size > 0 else 0
    start = (current - 1) * size
    return {
        "records": records[start:start + size],
        "total": total,
        "current": current,
        "size": size,
        "pages": pages,
    }

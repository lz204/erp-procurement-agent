"""清理评测产生的 checkpoint 残留

Agent 用 MongoDBSaver 做 checkpointer，每次评测都会写入大量 checkpoint。
历史残留会：
1. 占用 MongoDB 空间（实测已 6019 条 checkpoints / 9856 条 writes）
2. 若 thread_id 重复，导致 Agent 从旧状态恢复

用法：
    python clean_checkpoints.py            # 只统计
    python clean_checkpoints.py --delete   # 删除 eval-* / diag-* 的
"""
from __future__ import annotations

import asyncio
import sys

from motor.motor_asyncio import AsyncIOMotorClient

DB = "checkpointing_db"
PATTERNS = ("^eval-", "^diag-")


async def main(do_delete: bool) -> None:
    client = AsyncIOMotorClient("mongodb://localhost:27017",
                                serverSelectionTimeoutMS=5000)
    db = client[DB]

    cols = await db.list_collection_names()
    print(f"=== {DB} 集合 ===")
    for c in sorted(cols):
        n = await db[c].count_documents({})
        print(f"  {c}: {n}")

    print("\n=== 评测/诊断 thread 统计 ===")
    total_to_delete = 0
    for col in cols:
        for pat in PATTERNS:
            n = await db[col].count_documents({"thread_id": {"$regex": pat}})
            if n:
                print(f"  {col} / {pat}: {n}")
                total_to_delete += n

    if total_to_delete == 0:
        print("  无残留")
        client.close()
        return

    print(f"\n合计 {total_to_delete} 条")

    if not do_delete:
        print("\n（只统计。加 --delete 才会真正删除）")
        client.close()
        return

    print("\n删除中…")
    deleted = 0
    for col in cols:
        for pat in PATTERNS:
            r = await db[col].delete_many({"thread_id": {"$regex": pat}})
            deleted += r.deleted_count
    print(f"已删除 {deleted} 条")

    print("\n=== 删除后 ===")
    for c in sorted(cols):
        n = await db[c].count_documents({})
        print(f"  {c}: {n}")

    client.close()


if __name__ == "__main__":
    asyncio.run(main("--delete" in sys.argv))

"""替代料域（新增）—— alt_search / alt_verify / alt_save 三个接口。

这是项目一的核心加料：宽召回 + 严闸门。
- search：宽召回，只按同品类粗筛，不施加任何硬约束（否则闸门无事可做）
- recommend：推荐编排（宽召回 → 相似度排序取 top N → 确定性校验）
- verify：纯确定性校验，按品类分派校验项
- save：  写入 alternatives 表（由 Agent 在 HITL 审批通过后调用）
"""
from __future__ import annotations

import json
from datetime import datetime

from fastapi import APIRouter, Header

from ..alternative_check import rank_candidates, verify_candidate
from ..approvals import require_approval
from ..db import get_conn, row_to_dict
from ..resp import err, not_found, ok

router = APIRouter(prefix="/api/alternatives", tags=["alternatives"])

_PART_JSON = ("spec",)


@router.get("/search")
def search(
    sourcePartId: int,
    limit: int = 40,
    sameManufacturer: bool = False,
):
    """宽召回：同 category + subCategory，不做任何硬约束过滤。

    设计说明（面试要点）：
    如果这里就按封装/容值/耐压过滤，下游的 verify 闸门将无事可做，
    "不加校验时 X% 不匹配"和"诱饵全拦"两个指标都无法测出。
    所以硬约束只在 verify 阶段执行一次。
    """
    conn = get_conn()
    try:
        src = conn.execute(
            "SELECT * FROM parts WHERE id=? AND deleted=0", (sourcePartId,)
        ).fetchone()
        if src is None:
            return not_found("零部件", sourcePartId)
        src = row_to_dict(src, _PART_JSON)

        sql = """SELECT * FROM parts
                 WHERE deleted=0 AND id != ?
                   AND category = ? AND subCategory = ?"""
        args: list = [sourcePartId, src["category"], src["subCategory"]]
        if sameManufacturer:
            sql += " AND manufacturer = ?"
            args.append(src["manufacturer"])
        sql += f" LIMIT {int(limit)}"

        cands = [row_to_dict(r, _PART_JSON) for r in conn.execute(sql, args).fetchall()]
        return ok({
            "source": src,
            "candidates": cands,
            "candidateCount": len(cands),
            "note": "宽召回结果，未施加硬约束；需经 /verify 校验",
        })
    finally:
        conn.close()


@router.get("/recommend")
def recommend(sourcePartId: int, top_n: int = 8):
    """替代料推荐编排：宽召回 → 相似度排序 → 确定性校验（alt_verify）。

    与分步调用的对应关系：
      1. 宽召回：同 category + subCategory，不做硬约束过滤（等价 alt_search）
      2. 排序：  rank_candidates 按结构化相似度打分，只排序不排除，取 top_n（默认 8）
      3. 校验：  对 top_n 逐个执行 verify_candidate（等价 alt_verify），返回逐项 checks

    注意：top_n 中可能同时含 pass=true / pass=false 的候选；
    只有 pass=true 才可作为"可用替代"推荐。硬约束仍只在确定性校验阶段执行。
    """
    if top_n < 1:
        return err("top_n 必须 >= 1", code=400)
    if top_n > 40:
        return err("top_n 不能超过 40", code=400)

    conn = get_conn()
    try:
        src_row = conn.execute(
            "SELECT * FROM parts WHERE id=? AND deleted=0", (sourcePartId,)
        ).fetchone()
        if src_row is None:
            return not_found("零部件", sourcePartId)
        src = row_to_dict(src_row, _PART_JSON)

        # Step 1 宽召回：与 alt_search 相同的粗筛条件（不按封装/参数/生命周期过滤）
        recall_sql = """SELECT * FROM parts
                        WHERE deleted=0 AND id != ?
                          AND category = ? AND subCategory = ?"""
        recall_args: list = [sourcePartId, src["category"], src["subCategory"]]
        recall_rows = conn.execute(recall_sql, recall_args).fetchall()
        candidates = [row_to_dict(r, _PART_JSON) for r in recall_rows]

        # Step 2 相似度排序：只排序不排除，取 top_n
        ranked = rank_candidates(src, candidates, top_n=top_n)

        # Step 3 确定性校验：等价 alt_verify；只在这里判定 pass
        results = []
        for cand in ranked:
            vr = verify_candidate(src, cand)
            failed = [k for k, v in vr["checks"].items() if not v["pass"]]
            results.append({
                "candidatePartId": cand["id"],
                "partCode": cand["partCode"],
                "name": cand["name"],
                "manufacturer": cand.get("manufacturer"),
                "package": cand.get("package"),
                "lifecycle": cand.get("lifecycle"),
                "matchScore": cand["matchScore"],
                "pass": vr["pass"],
                "failedChecks": failed,
                "checks": vr["checks"],
            })

        passed = [r for r in results if r["pass"]]
        return ok({
            "sourcePartId": sourcePartId,
            "sourcePartCode": src["partCode"],
            "sourcePackage": src.get("package"),
            "sourceLifecycle": src.get("lifecycle"),
            "topN": top_n,
            "recallCount": len(candidates),
            "rankedCount": len(results),
            "passedCount": len(passed),
            "results": results,
            "note": (
                "已按宽召回 → 相似度排序(top N) → 确定性校验编排；"
                "仅 pass=true 的候选可作为可用替代推荐，"
                "失败候选请在 failedChecks/checks 中说明失败项"
            ),
        })
    finally:
        conn.close()


@router.post("/verify")
def verify(payload: dict):
    """确定性校验：对给定候选逐个执行 7（或 6）项硬比对。

    入参：{"sourcePartId": 101, "candidatePartIds": [205, 206]}
    返回：每个候选的 pass + 逐项 checks
    """
    source_id = payload.get("sourcePartId")
    cand_ids = payload.get("candidatePartIds") or []
    if not source_id:
        return err("sourcePartId 为必填", code=400)
    if not cand_ids:
        return err("candidatePartIds 不能为空", code=400)

    conn = get_conn()
    try:
        src_row = conn.execute(
            "SELECT * FROM parts WHERE id=? AND deleted=0", (source_id,)
        ).fetchone()
        if src_row is None:
            return not_found("零部件", source_id)
        src = row_to_dict(src_row, _PART_JSON)

        results = []
        for cid in cand_ids:
            cand_row = conn.execute(
                "SELECT * FROM parts WHERE id=? AND deleted=0", (cid,)
            ).fetchone()
            if cand_row is None:
                results.append({
                    "candidatePartId": cid,
                    "pass": False,
                    "error": "候选物料不存在",
                })
                continue
            cand = row_to_dict(cand_row, _PART_JSON)
            vr = verify_candidate(src, cand)
            results.append({
                "candidatePartId": cid,
                "partCode": cand["partCode"],
                "name": cand["name"],
                "pass": vr["pass"],
                "checks": vr["checks"],
            })

        return ok({
            "sourcePartId": source_id,
            "sourcePartCode": src["partCode"],
            "results": results,
            "passedCount": sum(1 for r in results if r["pass"]),
            "totalCount": len(results),
        })
    finally:
        conn.close()


@router.post("/save")
def save(payload: dict,
         x_approval_id: str | None = Header(default=None, alias="X-Approval-Id")):
    """写入替代料关系（HITL 审批通过后调用）。"""
    src = payload.get("sourcePartId")
    cand = payload.get("candidatePartId")
    if not src or not cand:
        return err("sourcePartId / candidatePartId 为必填", code=400)
    if src == cand:
        return err("原料号与候选料号不能相同", code=400)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        # P0：替代料写入是写操作，必须经审批（原实现完全没有校验）
        approval = require_approval(conn, x_approval_id, "alt_save")
        if "code" in approval:
            return approval

        for pid in (src, cand):
            if not conn.execute(
                "SELECT id FROM parts WHERE id=? AND deleted=0", (pid,)
            ).fetchone():
                return not_found("零部件", pid)

        # 服务端重算一次校验结果，不信任客户端传入的 verification
        s_row = row_to_dict(
            conn.execute("SELECT * FROM parts WHERE id=?", (src,)).fetchone(), _PART_JSON
        )
        c_row = row_to_dict(
            conn.execute("SELECT * FROM parts WHERE id=?", (cand,)).fetchone(), _PART_JSON
        )
        vr = verify_candidate(s_row, c_row)
        if not vr["pass"]:
            failed = [k for k, v in vr["checks"].items() if not v["pass"]]
            return err(f"校验未通过，拒绝写入。失败项: {', '.join(failed)}", code=400)

        conn.execute(
            """INSERT INTO alternatives
               (sourcePartId,candidatePartId,relationType,matchScore,source,
                verification,llmReason,riskNote,status,approvedBy,createTime,updateTime)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(sourcePartId,candidatePartId) DO UPDATE SET
                 relationType=excluded.relationType,
                 matchScore=excluded.matchScore,
                 verification=excluded.verification,
                 llmReason=excluded.llmReason,
                 riskNote=excluded.riskNote,
                 status=excluded.status,
                 approvedBy=excluded.approvedBy,
                 updateTime=excluded.updateTime""",
            (
                src, cand,
                payload.get("relationType", "参数等价"),
                payload.get("matchScore"),
                payload.get("source", "llm"),
                json.dumps(vr["checks"], ensure_ascii=False),
                payload.get("llmReason"),
                payload.get("riskNote"),
                # P0：状态与审批人由服务端审批记录决定，不信任请求体
                "approved",
                approval["approver"],
                now, now,
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM alternatives WHERE sourcePartId=? AND candidatePartId=?",
            (src, cand),
        ).fetchone()
        return ok(row_to_dict(row, ("verification",)), "替代料关系已保存")
    finally:
        conn.close()


@router.get("/list")
def list_alternatives(sourcePartId: int | None = None, status: str | None = None):
    sql = "SELECT * FROM alternatives WHERE 1=1"
    args: list = []
    if sourcePartId is not None:
        sql += " AND sourcePartId = ?"
        args.append(sourcePartId)
    if status:
        sql += " AND status = ?"
        args.append(status)
    sql += " ORDER BY id DESC"

    conn = get_conn()
    try:
        rows = [row_to_dict(r, ("verification",)) for r in conn.execute(sql, args).fetchall()]
        return ok(rows)
    finally:
        conn.close()

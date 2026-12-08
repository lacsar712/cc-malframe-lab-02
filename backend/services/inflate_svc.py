# -*- coding: utf-8 -*-
"""畸形字节流对抗编解码台 · 压缩层解压。

FRM-TRUNC 收口：
* ``create_item`` 是解压写口唯一入口——帧未进入定长集合时整笔拒绝（不插主行、
  不写挂靠边）；定长帧在同一 ``BEGIN IMMEDIATE`` 事务内完成
  ``frame_claim``（frame_no 主键排他）+ ``inflate_job`` + ``inflate_edge(bound)``，
  同帧并发只有一个赢家；
* ``update_status(..., "正式")`` 对截断帧同样拒绝，影子解压条不得晋升正式；
  定长帧上的影子条晋升时原子补认领/补挂靠，保证帧主行 ↔ 解压边账实一致。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from db import audit, connect, now_iso
from services import ledger
from services.policy import validate_status


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM inflate_job ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    items = [dict(r) for r in rows]
    return ledger.enrich_inflate_rows(items)


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM inflate_job WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def _normalize_algo(data: dict[str, Any]) -> None:
    # 兼容基线脚手架里 algo 列的历史 float 尝试；'zlib' 等算法名保持字符串
    if "algo" in data and data["algo"] != "fixture_path":
        try:
            if data["algo"] not in ("", None):
                data["algo"] = float(data["algo"])
        except (TypeError, ValueError):
            pass


def _insert_job_atomic(conn: sqlite3.Connection, data: dict[str, Any], actor: str, ts: str) -> int:
    """在已开启的 IMMEDIATE 事务内插入解压主行 + 排他认领 + 正式挂靠边。"""
    cols = ['job_no', 'frame_no', 'algo', 'ratio', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    ph = ", ".join("?" for _ in cols)
    cur = conn.execute(
        "INSERT INTO inflate_job (" + ", ".join(cols) + ") VALUES (" + ph + ")",
        values,
    )
    item_id = int(cur.lastrowid)
    job_no = str(data["job_no"])
    frame_no = str(data["frame_no"])
    conn.execute(
        "INSERT INTO frame_claim(frame_no, job_no, actor, created_at) VALUES (?,?,?,?)",
        (frame_no, job_no, actor, ts),
    )
    conn.execute(
        "INSERT INTO inflate_edge(frame_no, job_no, edge_state, edge_torn, note, actor, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (frame_no, job_no, ledger.EDGE_BOUND, 0,
         "定长帧正式解压挂靠（FRM-TRUNC 闸门通过后写入）", actor, ts, ts),
    )
    return item_id


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", "草稿")
    data.setdefault("note", "")
    for key in ['job_no', 'frame_no', 'algo', 'ratio']:
        if data.get(key) in (None, ""):
            raise ValueError(f"{key}不能为空")
    _normalize_algo(data)

    frame_no = str(data["frame_no"])
    # 1) 写口闸门：帧仍截断（或缺失）→ 整笔拒绝，消息含 FRM-TRUNC 与“截断”
    verdict = ledger.assert_frame_fixed(frame_no)

    ts = now_iso()
    data["created_at"] = ts
    data["updated_at"] = ts
    data["actor"] = actor or "system"

    # 2) 排他事务：BEGIN IMMEDIATE 立即拿写锁；frame_claim 主键是最后一道硬保证
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        # 事务内再读一次裁决，防止预检后帧状态变化
        row = conn.execute("SELECT * FROM frame_parse WHERE frame_no=? ORDER BY id DESC LIMIT 1",
                           (frame_no,)).fetchone()
        if row is None:
            raise ledger.FrameGateError(f"帧主行 {frame_no} 不存在，解压写口整笔拒绝", "FRAME-MISSING")
        v = ledger.frame_verdict(dict(row))
        if v.get("locked"):
            raise ledger.FrameGateError(str(v.get("lock_reason") or f"帧 {frame_no} 未定型"),
                                        str(v.get("lock_code") or ledger.TRUNC_CODE))
        claimed = conn.execute("SELECT job_no FROM frame_claim WHERE frame_no=?", (frame_no,)).fetchone()
        if claimed is not None:
            raise ledger.FrameGateError(
                f"帧 {frame_no} 已有排他正式解压占用：{claimed['job_no']}（FRAME-CLAIM）；"
                "同帧并发双解整笔拒绝，不得出现双成功行与账实撕裂",
                "FRAME-CLAIM",
            )
        try:
            item_id = _insert_job_atomic(conn, data, data["actor"], ts)
        except sqlite3.IntegrityError as exc:
            # 并发下唯一索引/主键冲突 → 输家整笔回滚
            raise ledger.FrameGateError(
                f"帧 {frame_no} 并发抢解排他冲突（FRAME-CLAIM/EDGE 唯一约束）：{exc}；仅允许单胜",
                "FRAME-CLAIM",
            ) from exc
        conn.commit()
    except ledger.FrameGateError:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    audit("inflate_job", item_id, "create",
          f"FRM-TRUNC闸门通过：帧{frame_no}定长({verdict.get('observed_len')}/{verdict.get('declared_len')})，"
          f"排他挂靠 {data['job_no']}", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def run_for_frame(frame_no: str, actor: str, job_no: str | None = None) -> dict[str, Any]:
    """帧册/解压详情两路共用的“点开解压写口”入口（同一闸门、同一排他）。"""
    frame_no = str(frame_no or "").strip()
    if not frame_no:
        raise ValueError("frame_no不能为空")
    if not job_no:
        job_no = f"INF-AUTO-{frame_no}"
    return create_item(
        {"job_no": str(job_no), "frame_no": frame_no, "algo": "zlib", "ratio": 1.0, "status": ledger.FORMAL_STATUS},
        actor,
    )


def _promote_and_bind(item_id: int, old: dict[str, Any], status: str, actor: str) -> None:
    """定长帧上的影子条晋升正式：事务内 UPDATE 主行 + 认领 + 补 bound 边。"""
    frame_no = str(old["frame_no"])
    job_no = str(old["job_no"])
    ts = now_iso()
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM frame_parse WHERE frame_no=? ORDER BY id DESC LIMIT 1",
                           (frame_no,)).fetchone()
        if row is None:
            raise ledger.FrameGateError(f"帧主行 {frame_no} 不存在，晋升拒绝", "FRAME-MISSING")
        v = ledger.frame_verdict(dict(row))
        if v.get("locked"):
            raise ledger.FrameGateError(str(v.get("lock_reason") or f"帧 {frame_no} 未定型"),
                                        str(v.get("lock_code") or ledger.TRUNC_CODE))
        claim = conn.execute("SELECT job_no FROM frame_claim WHERE frame_no=?", (frame_no,)).fetchone()
        if claim is not None and str(claim["job_no"]) != job_no:
            raise ledger.FrameGateError(
                f"帧 {frame_no} 已被正式解压 {claim['job_no']} 排他占用，影子条 {job_no} 不得晋升（FRAME-CLAIM）",
                "FRAME-CLAIM",
            )
        conn.execute("UPDATE inflate_job SET status=?, updated_at=? WHERE id=?", (status, ts, item_id))
        if claim is None:
            conn.execute(
                "INSERT INTO frame_claim(frame_no, job_no, actor, created_at) VALUES (?,?,?,?)",
                (frame_no, job_no, actor, ts),
            )
        edge = conn.execute("SELECT id FROM inflate_edge WHERE frame_no=?", (frame_no,)).fetchone()
        if edge is None:
            conn.execute(
                "INSERT INTO inflate_edge(frame_no, job_no, edge_state, edge_torn, note, actor, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (frame_no, job_no, ledger.EDGE_BOUND, 0, "影子条晋升正式时补绑定长帧", actor, ts, ts),
            )
        else:
            conn.execute(
                "UPDATE inflate_edge SET job_no=?, edge_state='bound', edge_torn=0, updated_at=? WHERE id=?",
                (job_no, ts, edge["id"]),
            )
        conn.commit()
    except ledger.FrameGateError:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    validate_status("inflate_job", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")

    # 晋升“正式”是账实口径动作：截断帧整笔拒绝（失败测丁），定长帧原子补排他/边
    if status == ledger.FORMAL_STATUS and str(old.get("status") or "") != ledger.FORMAL_STATUS:
        _promote_and_bind(item_id, old, status, actor)
    else:
        with connect() as conn:
            conn.execute(
                "UPDATE inflate_job SET status=?, updated_at=? WHERE id=?",
                (status, now_iso(), item_id),
            )
            conn.commit()
    audit("inflate_job", item_id, "status", str(old.get("status")) + " -> " + status, actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
    locked = sum(1 for r in rows if r.get("frame_truncated"))
    shadow = sum(1 for r in rows if r.get("is_shadow"))
    return {
        "title": "压缩层解压",
        "total": len(rows),
        "by_status": by,
        "truncated_locked": locked,
        "shadow_rows": shadow,
        "formal_bound": sum(1 for r in rows if r.get("bound") and r.get("formal")),
    }


def page_bundle() -> dict[str, Any]:
    return {
        "service": "inflate_svc",
        "title": "压缩层解压",
        "table": "inflate_job",
        "summary": summarize(),
        "note": "压缩层解压写口服务本工序；FRM-TRUNC 闸门与帧/归档同锁，并发单胜。",
        "key_field": "job_no",
    }

def infl_check_01() -> str:
    """值班核对 1：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对1|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_02() -> str:
    """值班核对 2：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对2|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_03() -> str:
    """值班核对 3：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对3|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_04() -> str:
    """值班核对 4：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对4|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_05() -> str:
    """值班核对 5：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对5|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_06() -> str:
    """值班核对 6：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对6|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_07() -> str:
    """值班核对 7：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对7|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_08() -> str:
    """值班核对 8：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对8|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_09() -> str:
    """值班核对 9：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对9|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_10() -> str:
    """值班核对 10：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对10|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_11() -> str:
    """值班核对 11：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对11|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_12() -> str:
    """值班核对 12：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对12|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_13() -> str:
    """值班核对 13：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对13|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_14() -> str:
    """值班核对 14：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对14|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_15() -> str:
    """值班核对 15：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对15|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_16() -> str:
    """值班核对 16：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对16|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_17() -> str:
    """值班核对 17：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对17|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_18() -> str:
    """值班核对 18：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对18|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_19() -> str:
    """值班核对 19：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对19|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_20() -> str:
    """值班核对 20：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对20|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_21() -> str:
    """值班核对 21：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对21|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_22() -> str:
    """值班核对 22：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对22|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_23() -> str:
    """值班核对 23：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对23|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_24() -> str:
    """值班核对 24：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对24|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_25() -> str:
    """值班核对 25：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对25|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))


def infl_bundle() -> list[str]:
    return [fn() for fn in [infl_check_01, infl_check_02, infl_check_03, infl_check_04, infl_check_05, infl_check_06, infl_check_07, infl_check_08, infl_check_09, infl_check_10, infl_check_11, infl_check_12, infl_check_13, infl_check_14, infl_check_15, infl_check_16, infl_check_17, infl_check_18, infl_check_19, infl_check_20, infl_check_21, infl_check_22, infl_check_23, infl_check_24, infl_check_25]]

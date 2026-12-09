# -*- coding: utf-8 -*-
"""畸形字节流对抗编解码台 · 压缩层解压。"""
from __future__ import annotations
from typing import Any
from db import audit, connect, immediate, now_iso
from services.policy import validate_status
from services import frame_gate


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM inflate_job ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        items = [frame_gate.recheck_inflate_row(conn, dict(r)) for r in rows]
    return items


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM inflate_job WHERE id=?", (item_id,)).fetchone()
        if not r:
            return None
        return frame_gate.recheck_inflate_row(conn, dict(r))


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", "草稿")
    data.setdefault("note", "")
    for key in ['job_no', 'frame_no', 'algo', 'ratio']:
        if data.get(key) in (None, ""):
            raise ValueError(f"{key}不能为空")
    if "algo" in data and "algo" != "fixture_path":
        try:
            if data["algo"] not in ("", None):
                data["algo"] = float(data["algo"])
        except (TypeError, ValueError):
            pass
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or "system"
    cols = ['job_no', 'frame_no', 'algo', 'ratio', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    ph = ", ".join("?" for _ in cols)
    frame_no = str(data.get("frame_no") or "")
    job_no = str(data.get("job_no") or "")
    try:
        with immediate() as conn:
            # 截断锁整笔拒绝 + 同帧并发排他，均在同一 IMMEDIATE 事务内裁决
            frame_gate.guard_inflate_create(conn, frame_no, job_no)
            cur = conn.execute(
                "INSERT INTO inflate_job (" + ", ".join(cols) + ") VALUES (" + ph + ")",
                values,
            )
            item_id = int(cur.lastrowid)
            conn.execute(
                "UPDATE frame_inflate_lease SET job_no=?, actor=? WHERE frame_no=?",
                (job_no, actor or "system", frame_no),
            )
    except frame_gate.GateReject as exc:
        # 正式行零产出；拒因独立留痕，影子条永不晋升
        frame_gate.log_inflate_reject(frame_no, job_no, exc.reason, actor or "system")
        raise
    audit("inflate_job", item_id, "create", "压缩层解压写入（帧截断锁已放行）", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    validate_status("inflate_job", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    # 截断锁行禁止翻绿；拒因态定案后禁止再点推进
    if old.get("trunc_lock") and status not in frame_gate.BLOCK_STATUSES | {"失败"}:
        frame_gate.log_inflate_reject(
            str(old.get("frame_no") or ""), str(old.get("job_no") or ""),
            "截断锁未解，状态推进被拒：" + old.get("lock_reason", ""), actor or "system",
        )
        raise frame_gate.GateReject("截断锁未解，解压行禁止推进到" + status)
    with connect() as conn:
        conn.execute(
            "UPDATE inflate_job SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
        # 终态释放同帧租约，允许后续重放；阻断终态同样释放但仍被截断锁拦
        if status in {"已完成", "正式", "失败", "截断", "坏魔数", "越界"}:
            conn.execute(
                "DELETE FROM frame_inflate_lease WHERE frame_no=? AND job_no=?",
                (str(old.get("frame_no") or ""), str(old.get("job_no") or "")),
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
    return {"title": "压缩层解压", "total": len(rows), "by_status": by}


def page_bundle() -> dict[str, Any]:
    return {
        "service": "inflate_svc",
        "title": "压缩层解压",
        "table": "inflate_job",
        "summary": summarize(),
        "note": "压缩层解压写口服务本工序；下游联读走 mal_gate。",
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


# -*- coding: utf-8 -*-
"""跨工序截断门闩：帧定长才放行解压，解压定态才放行归档；同键并发排他。

择边规则（当班定案，不双边并存）：
- 帧处于阻断态（失败/截断/坏魔数/越界）或未定长收口（非正式/已完成）时，
  解压写口整笔拒绝：不产生 inflate_job 正式行，仅入 inflate_reject_log 拒因流水。
- 同一 frame_no 同时只允许一笔在役解压（frame_inflate_lease 排他租约）。
- 归档展开联读解压边：job 不存在、阻断态或其挂靠帧被截断锁时，整笔拒绝，
  仅入 archive_reject_log，不产生 archive_expand 正式行。
- 影子行（拒因流水/阻断态行）永不晋升为正式。
"""
from __future__ import annotations
from typing import Any

from db import audit, connect, immediate, now_iso

# 阻断态：截断锁徽点亮，一切推进键熄灭
BLOCK_STATUSES = {"失败", "截断", "坏魔数", "越界"}
# 定长收口态：帧长已收口，可点亮推进灯
SEALED_STATUSES = {"正式", "已完成"}
# 解压侧可被归档挂靠的正式态
JOB_SEALED_STATUSES = {"正式", "已完成", "进行中", "试解", "试用", "待展"}
JOB_BLOCK_STATUSES = BLOCK_STATUSES


class GateReject(ValueError):
    """门闩整笔拒绝。http 层据此返回 400。"""

    def __init__(self, reason: str, code: str = "gate_reject"):
        super().__init__(reason)
        self.reason = reason
        self.code = code


class LeaseConflict(GateReject):
    """同键已有在役写口，并发排他命中。http 层据此返回 409。"""

    def __init__(self, reason: str):
        super().__init__(reason, code="lease_conflict")


def latest_frame(conn, frame_no: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM frame_parse WHERE frame_no=? ORDER BY id DESC LIMIT 1",
        (frame_no,),
    ).fetchone()
    return dict(row) if row else None


def latest_job(conn, job_no: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM inflate_job WHERE job_no=? ORDER BY id DESC LIMIT 1",
        (job_no,),
    ).fetchone()
    return dict(row) if row else None


def frame_lock_state(frame: dict[str, Any] | None) -> dict[str, Any]:
    """帧册截断锁判定：trunc_lock 与 inflatable 互斥，绝不并写。"""
    if not frame:
        return {"trunc_lock": True, "inflatable": False,
                "reason": "帧册查无此帧，拒绝解压", "frame_status": None}
    st = str(frame.get("status") or "")
    if st in BLOCK_STATUSES:
        return {"trunc_lock": True, "inflatable": False,
                "reason": f"帧处于{st}态（截断锁），解压写口整笔拒绝", "frame_status": st}
    if st not in SEALED_STATUSES:
        return {"trunc_lock": True, "inflatable": False,
                "reason": f"帧未在定长收口态（当前{st or '空'}），拒绝解压", "frame_status": st}
    return {"trunc_lock": False, "inflatable": True,
            "reason": "帧已定长收口，可推进解压", "frame_status": st}


def job_archive_state(job: dict[str, Any] | None, frame: dict[str, Any] | None) -> dict[str, Any]:
    """归档队列对账：截断解压不得渲成可展开假绿。"""
    if not job:
        return {"trunc_lock": True, "expandable": False,
                "reason": "解压册查无此正式解压键，拒绝归档展开"}
    jst = str(job.get("status") or "")
    if jst in JOB_BLOCK_STATUSES:
        return {"trunc_lock": True, "expandable": False,
                "reason": f"解压单处于{jst}态，归档写口整笔拒绝"}
    fl = frame_lock_state(frame)
    if fl["trunc_lock"]:
        return {"trunc_lock": True, "expandable": False,
                "reason": "挂靠帧截断锁未解除：" + fl["reason"]}
    if jst not in JOB_SEALED_STATUSES:
        return {"trunc_lock": True, "expandable": False,
                "reason": f"解压单未达可展开态（当前{jst or '空'}），拒绝归档"}
    return {"trunc_lock": False, "expandable": True,
            "reason": "解压正式键齐套，可推进归档", "job_status": jst,
            "frame_status": fl["frame_status"]}


# ---------- 拒因留痕（独立连接提交，主写事务回滚也不丢痕） ----------

def log_inflate_reject(frame_no: str, job_no: str, reason: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO inflate_reject_log(frame_no, job_no, reason, actor, created_at) VALUES (?,?,?,?,?)",
            (frame_no, job_no, reason, actor, now_iso()),
        )
        conn.commit()


def log_archive_reject(arc_no: str, job_no: str, reason: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO archive_reject_log(arc_no, job_no, reason, actor, created_at) VALUES (?,?,?,?,?)",
            (arc_no, job_no, reason, actor, now_iso()),
        )
        conn.commit()


def list_inflate_rejects(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM inflate_reject_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def list_archive_rejects(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM archive_reject_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


# ---------- 解压写口门闩 ----------

def guard_inflate_create(conn, frame_no: str, job_no: str) -> dict[str, Any]:
    """在 IMMEDIATE 事务内调用：查截断锁 + 抢同帧排他租约。"""
    frame = latest_frame(conn, frame_no)
    lock = frame_lock_state(frame)
    if lock["trunc_lock"]:
        raise GateReject(lock["reason"])
    existing = latest_job(conn, job_no)
    if existing:
        raise GateReject(f"解压单号{job_no}已存在，同键禁止双边并存")
    lease = conn.execute(
        "SELECT job_no FROM frame_inflate_lease WHERE frame_no=?", (frame_no,)
    ).fetchone()
    if lease:
        raise LeaseConflict(
            f"帧{frame_no}已有在役解压{lease['job_no']}，并发双解排他命中"
        )
    conn.execute(
        "INSERT INTO frame_inflate_lease(frame_no, job_no, actor, created_at) VALUES (?,?,?,?)",
        (frame_no, job_no, "pending", now_iso()),
    )
    return frame


def release_inflate_lease(conn, frame_no: str) -> None:
    conn.execute("DELETE FROM frame_inflate_lease WHERE frame_no=?", (frame_no,))


def guard_archive_create(conn, arc_no: str, job_no: str) -> dict[str, Any]:
    """在 IMMEDIATE 事务内调用：查解压边 + 抢同 job 排他租约。"""
    job = latest_job(conn, job_no)
    frame = latest_frame(conn, str(job.get("frame_no") or "")) if job else None
    state = job_archive_state(job, frame)
    if state["trunc_lock"]:
        raise GateReject(state["reason"])
    dup = conn.execute(
        "SELECT id FROM archive_expand WHERE arc_no=? ORDER BY id DESC LIMIT 1", (arc_no,)
    ).fetchone()
    if dup:
        raise GateReject(f"展档单号{arc_no}已存在，同键禁止双边并存")
    lease = conn.execute(
        "SELECT arc_no FROM archive_expand_lease WHERE job_no=?", (job_no,)
    ).fetchone()
    if lease:
        raise LeaseConflict(
            f"解压单{job_no}已有在役归档{lease['arc_no']}，并发排他命中"
        )
    conn.execute(
        "INSERT INTO archive_expand_lease(job_no, arc_no, actor, created_at) VALUES (?,?,?,?)",
        (job_no, arc_no, "pending", now_iso()),
    )
    return job


def release_archive_lease(conn, job_no: str) -> None:
    conn.execute("DELETE FROM archive_expand_lease WHERE job_no=?", (job_no,))


def recheck_inflate_row(conn, row: dict[str, Any]) -> dict[str, Any]:
    """页面对账：已落解压行回看挂靠帧，帧若被截断锁，影子行不得留可解绿。"""
    frame = latest_frame(conn, str(row.get("frame_no") or ""))
    lock = frame_lock_state(frame)
    out = dict(row)
    out["trunc_lock"] = lock["trunc_lock"]
    out["inflatable"] = not lock["trunc_lock"]
    out["lock_reason"] = lock["reason"]
    return out


def recheck_archive_row(conn, row: dict[str, Any]) -> dict[str, Any]:
    """页面对账：归档行回查解压边与帧边，截断即压红。"""
    job = latest_job(conn, str(row.get("job_no") or ""))
    frame = latest_frame(conn, str(job.get("frame_no") or "")) if job else None
    state = job_archive_state(job, frame)
    out = dict(row)
    out["trunc_lock"] = state["trunc_lock"]
    out["expandable"] = state["expandable"]
    out["lock_reason"] = state["reason"]
    return out


def lock_snapshot() -> dict[str, Any]:
    """供门闩快照接口与三页同锁渲染。"""
    with connect() as conn:
        frames = [dict(r) for r in conn.execute(
            "SELECT * FROM frame_parse ORDER BY id DESC LIMIT 200").fetchall()]
        jobs = [dict(r) for r in conn.execute(
            "SELECT * FROM inflate_job ORDER BY id DESC LIMIT 200").fetchall()]
        archives = [dict(r) for r in conn.execute(
            "SELECT * FROM archive_expand ORDER BY id DESC LIMIT 200").fetchall()]
        inflate_leases = [dict(r) for r in conn.execute(
            "SELECT * FROM frame_inflate_lease").fetchall()]
        archive_leases = [dict(r) for r in conn.execute(
            "SELECT * FROM archive_expand_lease").fetchall()]
        archive_locks = [recheck_archive_row(conn, a) for a in archives]
    frame_locks = {f["frame_no"]: frame_lock_state(f) for f in frames}
    inflate_locks = []
    for j in jobs:
        f = next((x for x in frames if x["frame_no"] == j.get("frame_no")), None)
        st = job_archive_state(j, f)
        inflate_locks.append({"job_no": j["job_no"], "frame_no": j.get("frame_no"),
                              "trunc_lock": st["trunc_lock"], "expandable": st["expandable"],
                              "reason": st["reason"]})
    return {
        "frame_locks": frame_locks,
        "inflate_locks": inflate_locks,
        "archive_locks": archive_locks,
        "inflate_leases": inflate_leases,
        "archive_leases": archive_leases,
        "inflate_rejects": list_inflate_rejects(),
        "archive_rejects": list_archive_rejects(),
    }

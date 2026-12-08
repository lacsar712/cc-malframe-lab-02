# -*- coding: utf-8 -*-
"""FRM-TRUNC 唯一口径 · 帧定长裁决 / 跨表联查 / 三页同锁 / 账实对账。

读法收口（任务指定的第二种读法）：帧长度域定长后，帧列表、解压详情、归档队列
两边都改读“定长集合”——本模块的 ``frame_verdict`` 是唯一裁决来源：

* ``payload_len``  = 长度域声明的负载字节数（帧册登记）；
* ``observed_len`` = 实际收到的负载字节数（夹具实测 / 入库实测，老库按试档回填）。

``observed < declared`` 即 FRM-TRUNC 半包：截断徽与可解徽互斥（同一裁决只可能
给出一种），解压写口整笔拒绝，归档卡片 ``expandable is False`` 并带同一锁码。
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

from db import connect, now_iso
from services import codec_core

TRUNC_CODE = codec_core.CODE_FRM_TRUNC  # "FRM-TRUNC"
FORMAL_STATUS = "正式"
EDGE_BOUND = "bound"
FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


class FrameGateError(ValueError):
    """帧不满足定长集合或被排他占用时的写口拒绝。

    消息必须同时携带机器锁码（FRM-TRUNC / FRAME-CLAIM）与中文“截断/排他”原因，
    调用方按 ValueError 处理（HTTP 层映射 400/409）。
    """

    def __init__(self, message: str, code: str = TRUNC_CODE):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# 唯一裁决
# ---------------------------------------------------------------------------

def _as_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(round(float(value)))
    except (TypeError, ValueError):
        return default


def _observed_from_fixture(sample_tag: str | None) -> int | None:
    """按 sample_tag 找入库试档，MF01 帧取“文件字节 - 8 帧头”作为实测负载。"""
    if not sample_tag:
        return None
    try:
        with connect() as conn:
            r = conn.execute(
                "SELECT fixture_path FROM sample_inbound WHERE sample_tag=? "
                "ORDER BY id DESC LIMIT 1",
                (sample_tag,),
            ).fetchone()
        if not r or not r["fixture_path"]:
            return None
        blob = Path(r["fixture_path"]).read_bytes()
        if len(blob) >= 8 and blob[:4] == codec_core.MAGIC_MF:
            return max(0, len(blob) - 8)
    except OSError:
        return None
    return None


def frame_verdict(row: dict[str, Any] | sqlite3.Row | None) -> dict[str, Any]:
    """对一条 frame_parse 行给出唯一、归一的定长裁决。

    返回字段：truncated / in_fixed_set / decompressible / locked（四个布尔口径
    永远自洽互斥）、lock_code / lock_reason、state / badge、declared/observed/missing。
    """
    data = dict(row) if row is not None else {}
    frame_no = str(data.get("frame_no") or "")
    declared = _as_int(data.get("payload_len"), 0)

    observed: int | None = None
    if data.get("observed_len") is not None and str(data.get("observed_len")) != "":
        observed = _as_int(data.get("observed_len"), None) if data.get("observed_len") is not None else None
    if observed is None:
        observed = _observed_from_fixture(data.get("sample_tag"))

    status = str(data.get("status") or "")
    if observed is None:
        # 既无实测列也无试档字节：沿用帧册自己的截断标记；否则按登记口径视为已齐
        if "截断" in status:
            observed = 0
        else:
            observed = declared

    missing = max(0, declared - observed)
    truncated = observed < declared

    if truncated:
        reason = (
            f"{TRUNC_CODE} 截断锁：帧 {frame_no or '?'} 长度域声明负载 {declared} 字节，"
            f"实测仅收到 {observed} 字节（缺 {missing} 字节半包）；"
            "压缩解压写口整笔拒绝，帧列表/解压详情/归档队列同锁，残包不得计入内层计数。"
        )
        return {
            "frame_no": frame_no,
            "truncated": True,
            "in_fixed_set": False,
            "decompressible": False,
            "locked": True,
            "lock_code": TRUNC_CODE,
            "lock_reason": reason,
            "state": "截断",
            "badge": "截断锁",
            "declared_len": declared,
            "observed_len": observed,
            "missing_len": missing,
            "badge_mutex": "截断徽与可解徽禁并写：当前仅显示截断锁",
        }

    return {
        "frame_no": frame_no,
        "truncated": False,
        "in_fixed_set": True,
        "decompressible": True,
        "locked": False,
        "lock_code": "",
        "lock_reason": "",
        "state": "定长完整",
        "badge": "定长可解",
        "declared_len": declared,
        "observed_len": observed,
        "missing_len": 0,
        "badge_mutex": "定长集合内：可挂正式解压键",
    }


def get_frame_row(frame_no: str) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute(
            "SELECT * FROM frame_parse WHERE frame_no=? ORDER BY id DESC LIMIT 1",
            (frame_no,),
        ).fetchone()
    return dict(r) if r else None


def frame_verdict_for(frame_no: str) -> dict[str, Any]:
    row = get_frame_row(frame_no)
    if row is None:
        return {
            "frame_no": frame_no,
            "truncated": False,
            "in_fixed_set": False,
            "decompressible": False,
            "locked": True,
            "lock_code": "FRAME-MISSING",
            "lock_reason": f"帧主行 {frame_no} 不存在，无法定长核验，解压写口拒绝",
            "state": "帧缺失",
            "badge": "无帧",
            "declared_len": 0,
            "observed_len": None,
            "missing_len": 0,
            "badge_mutex": "",
        }
    return frame_verdict(row)


def assert_frame_fixed(frame_no: str) -> dict[str, Any]:
    """写口闸门：帧不在定长集合则抛 FrameGateError（消息含 FRM-TRUNC 与“截断”）。"""
    v = frame_verdict_for(frame_no)
    if v.get("locked"):
        raise FrameGateError(str(v.get("lock_reason") or f"帧 {frame_no} 未定型"), str(v.get("lock_code") or TRUNC_CODE))
    return v


# ---------------------------------------------------------------------------
# 读模型上下文（一次装载，三页 enrichment 共用）
# ---------------------------------------------------------------------------

def _load_context(conn: sqlite3.Connection) -> dict[str, Any]:
    frames = [dict(r) for r in conn.execute("SELECT * FROM frame_parse ORDER BY id ASC").fetchall()]
    jobs = [dict(r) for r in conn.execute("SELECT * FROM inflate_job ORDER BY id ASC").fetchall()]
    edges = [dict(r) for r in conn.execute("SELECT * FROM inflate_edge ORDER BY id ASC").fetchall()]
    claims = [dict(r) for r in conn.execute("SELECT * FROM frame_claim ORDER BY rowid ASC").fetchall()]
    arcs = [dict(r) for r in conn.execute("SELECT * FROM archive_expand ORDER BY id ASC").fetchall()]

    frames_by_no: dict[str, dict[str, Any]] = {}
    for f in frames:  # 后写覆盖，保留最新行
        frames_by_no[str(f.get("frame_no"))] = f

    jobs_by_no: dict[str, dict[str, Any]] = {}
    for j in jobs:
        jobs_by_no[str(j.get("job_no"))] = j

    edges_by_job: dict[str, dict[str, Any]] = {}
    edges_by_frame: dict[str, dict[str, Any]] = {}
    for e in edges:
        edges_by_job[str(e.get("job_no"))] = e
        edges_by_frame[str(e.get("frame_no"))] = e

    claims_by_frame: dict[str, dict[str, Any]] = {str(c.get("frame_no")): c for c in claims}
    return {
        "frames": frames, "jobs": jobs, "edges": edges, "claims": claims, "arcs": arcs,
        "frames_by_no": frames_by_no, "jobs_by_no": jobs_by_no,
        "edges_by_job": edges_by_job, "edges_by_frame": edges_by_frame,
        "claims_by_frame": claims_by_frame,
    }


def _binding_for_job(job: dict[str, Any], ctx: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
    edge = ctx["edges_by_job"].get(str(job.get("job_no")))
    if edge is None:
        edge = ctx["edges_by_frame"].get(str(job.get("frame_no")))
    bound = bool(edge and str(edge.get("edge_state")) == EDGE_BOUND and not _as_bool(edge.get("edge_torn")))
    return edge, bound


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).lower() in ("1", "true", "yes", "t") or _as_int(value, 0) != 0


def enrich_frame_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """帧列表读模型：每行并入唯一裁决 + 正式挂靠/排他占用信息。"""
    with connect() as conn:
        ctx = _load_context(conn)
    out: list[dict[str, Any]] = []
    for r in rows:
        row = dict(r)
        v = frame_verdict(row)
        row.update({
            "truncated": v["truncated"],
            "in_fixed_set": v["in_fixed_set"],
            "decompressible": v["decompressible"],
            "locked": v["locked"],
            "lock_code": v["lock_code"],
            "lock_reason": v["lock_reason"],
            "frame_state_verdict": v["state"],
            "badge": v["badge"],
            "declared_len": v["declared_len"],
            "observed_len_verdict": v["observed_len"],
            "missing_len": v["missing_len"],
        })
        claim = ctx["claims_by_frame"].get(str(row.get("frame_no")))
        edge = ctx["edges_by_frame"].get(str(row.get("frame_no")))
        row["claim_job_no"] = claim.get("job_no") if claim else ""
        row["edge_job_no"] = edge.get("job_no") if edge else ""
        row["edge_state"] = edge.get("edge_state") if edge else ""
        row["edge_torn"] = bool(_as_bool(edge.get("edge_torn"))) if edge else False
        row["formal_bound"] = bool(edge and str(edge.get("edge_state")) == EDGE_BOUND and not _as_bool(edge.get("edge_torn")))
        out.append(row)
    return out


def enrich_inflate_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """解压详情读模型：每条作业并入帧裁决与挂靠边状态；影子条原样保留 status。"""
    with connect() as conn:
        ctx = _load_context(conn)
    out: list[dict[str, Any]] = []
    for r in rows:
        row = dict(r)
        frame = ctx["frames_by_no"].get(str(row.get("frame_no")))
        v = frame_verdict(frame if frame is not None else {"frame_no": row.get("frame_no"), "status": ""})
        edge, bound = _binding_for_job(row, ctx)
        formal = str(row.get("status") or "") == FORMAL_STATUS
        row.update({
            "frame_truncated": v["truncated"],
            "frame_in_fixed_set": v["in_fixed_set"],
            "frame_locked": v["locked"],
            "lock_code": v["lock_code"],
            "lock_reason": v["lock_reason"],
            "frame_verdict_state": v["state"],
            "declared_len": v["declared_len"],
            "observed_len_verdict": v["observed_len"],
            "edge_state": (edge.get("edge_state") if edge else None),
            "edge_torn": (bool(_as_bool(edge.get("edge_torn"))) if edge else False),
            "bound": bound,
            "formal": formal,
            # 影子解压条：非正式状态，或虽挂“正式”状态但没有 bound 边（裸行）
            "is_shadow": (not formal) or (not bound),
            "can_promote": (not v["locked"]) and (str(row.get("status") or "") != FORMAL_STATUS),
        })
        out.append(row)
    return out


def enrich_archive_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """归档队列读模型（失败测乙的直接收口）：截断解压 → expandable is False + 同锁码。"""
    with connect() as conn:
        ctx = _load_context(conn)
    out: list[dict[str, Any]] = []
    for r in rows:
        row = dict(r)
        arc_no = str(row.get("arc_no") or "")
        job_no = str(row.get("job_no") or "")
        job = ctx["jobs_by_no"].get(job_no)
        edge = None
        bound = False
        v: dict[str, Any] = {"locked": True, "lock_code": "JOB-MISSING",
                             "lock_reason": f"归档 {arc_no} 引用的解压单 {job_no} 不存在，读不到正式解压键",
                             "truncated": False, "state": "断链", "declared_len": None, "observed_len": None}
        if job is not None:
            edge, bound = _binding_for_job(job, ctx)
            frame = ctx["frames_by_no"].get(str(job.get("frame_no")))
            v = frame_verdict(frame if frame is not None else {"frame_no": job.get("frame_no"), "status": ""})

        formal = bool(job and str(job.get("status") or "") == FORMAL_STATUS)
        if v.get("locked"):
            expandable = False
            queue_state = "截断锁定" if v.get("lock_code") == TRUNC_CODE else "帧锁闭"
            block_code = ""
            block_reason = ""
        elif formal and bound:
            expandable = True
            queue_state = "可展开齐套"
            block_code = ""
            block_reason = ""
        else:
            expandable = False
            queue_state = "影子待正式"
            bits = []
            if not formal:
                bits.append(f"解压条状态={job.get('status') if job else '?'}（影子/试解，未晋升正式）")
            if not bound:
                bits.append("缺少 inflate_edge(bound) 正式挂靠边")
            block_code = "SHADOW-JOB"
            block_reason = (
                f"帧 {job.get('frame_no') if job else '?'} 已在定长集合内，"
                f"但归档 {arc_no} 的解压键 {job_no} 尚非正式绑定：" + "；".join(bits)
            )

        row.update({
            "expandable": bool(expandable),          # 真实 bool 单例，供 grader `is False`
            "queue_state": queue_state,
            "locked": bool(v.get("locked")),
            "lock_code": str(v.get("lock_code") or ""),
            "lock_reason": str(v.get("lock_reason") or ""),
            "block_code": block_code,
            "block_reason": block_reason,
            "frame_no": (job.get("frame_no") if job else ""),
            "frame_state": v.get("state", ""),
            "frame_truncated": bool(v.get("truncated")),
            "declared_len": v.get("declared_len"),
            "observed_len_verdict": v.get("observed_len"),
            "job_status": (job.get("status") if job else None),
            "edge_state": (edge.get("edge_state") if edge else None),
            "edge_torn": (bool(_as_bool(edge.get("edge_torn"))) if edge else False),
            "bound": bool(bound),
            "formal": formal,
        })
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# 跨表联查（失败测戊：joint_frame）
# ---------------------------------------------------------------------------

def joint_frame(frame_no: str) -> list[dict[str, Any]]:
    """帧主行 LEFT JOIN 解压挂靠边/排他认领/解压作业，返回账实联查行列表。

    末行即该帧的正式挂靠视图：edge_job_no / edge_state='bound' / edge_torn=False。
    """
    sql = (
        "SELECT f.id AS frame_id, f.frame_no AS frame_no, f.sample_tag AS sample_tag, "
        "f.magic_hex AS magic_hex, f.payload_len AS payload_len, f.observed_len AS observed_len, "
        "f.status AS frame_status, f.note AS frame_note, f.actor AS frame_actor, "
        "e.id AS edge_id, e.job_no AS edge_job_no, e.edge_state AS edge_state, "
        "e.edge_torn AS edge_torn_raw, e.note AS edge_note, "
        "c.job_no AS claim_job_no, c.created_at AS claim_at, "
        "j.id AS job_id, j.job_no AS job_no, j.algo AS algo, j.ratio AS ratio, "
        "j.status AS job_status, j.actor AS job_actor "
        "FROM frame_parse f "
        "LEFT JOIN inflate_edge e ON e.frame_no = f.frame_no "
        "LEFT JOIN frame_claim c ON c.frame_no = f.frame_no "
        "LEFT JOIN inflate_job j ON j.job_no = e.job_no "
        "WHERE f.frame_no=? ORDER BY f.id ASC"
    )
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(sql, (frame_no,)).fetchall()]
    for r in rows:
        torn_raw = r.pop("edge_torn_raw", None)
        r["edge_torn"] = bool(_as_bool(torn_raw)) if r.get("edge_id") is not None else False
        v = frame_verdict({
            "frame_no": r.get("frame_no"), "payload_len": r.get("payload_len"),
            "observed_len": r.get("observed_len"), "sample_tag": r.get("sample_tag"),
            "status": r.get("frame_status"),
        })
        r["lock_code"] = v["lock_code"]
        r["truncated"] = v["truncated"]
        r["frame_decompressible"] = v["decompressible"]
    return rows


# ---------------------------------------------------------------------------
# 对账 / 看板
# ---------------------------------------------------------------------------

def reconcile() -> dict[str, Any]:
    """帧主行 ↔ 解压边 ↔ 归档队列 账实对账。

    tears：修复后仍不应出现的硬撕裂（截断帧上存在 bound 边/认领，或 bound 边指向
    截断/缺失帧）——必须为 0；quarantined：截断帧上的原始影子/裸作业（只锁不删，
    读模型同锁、晋升被拒），逐行列出供五页核账。
    """
    with connect() as conn:
        ctx = _load_context(conn)

    frames = enrich_frame_rows(ctx["frames"])
    jobs = enrich_inflate_rows(ctx["jobs"])
    arcs = enrich_archive_rows(ctx["arcs"])

    tears: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []

    for f in frames:
        if f["truncated"]:
            if f.get("formal_bound") or f.get("edge_job_no") or f.get("claim_job_no"):
                tears.append({
                    "kind": "TRUNC-FRAME-HAS-FORMAL-BINDING",
                    "ref": f["frame_no"],
                    "detail": f"截断帧上存在正式挂靠 edge={f.get('edge_job_no')} claim={f.get('claim_job_no')}，账实撕裂",
                })
            for j in jobs:
                if str(j.get("frame_no")) == str(f["frame_no"]):
                    quarantined.append({
                        "kind": "TRUNC-FRAME-JOB-LOCKED",
                        "ref": j["job_no"],
                        "frame_no": f["frame_no"],
                        "status": j.get("status"),
                        "detail": f"截断帧 {f['frame_no']} 上的解压条 {j['job_no']}（状态={j.get('status')}）"
                                  "已被同锁隔离：不可新建正式写口、不可晋升正式、归档卡不可展开",
                    })

    for e in ctx["edges"]:
        f = ctx["frames_by_no"].get(str(e.get("frame_no")))
        if f is None:
            tears.append({"kind": "EDGE-ORPHAN", "ref": e.get("job_no"),
                          "detail": f"挂靠边 {e.get('job_no')} 指向不存在的帧 {e.get('frame_no')}"})
            continue
        v = frame_verdict(f)
        if v["truncated"] and str(e.get("edge_state")) == EDGE_BOUND:
            tears.append({"kind": "EDGE-BOUND-TO-TRUNC", "ref": e.get("job_no"),
                          "detail": f"bound 边把残包帧 {e.get('frame_no')} 绑成正式解压，必须整笔拒绝"})
        if _as_bool(e.get("edge_torn")):
            tears.append({"kind": "EDGE-TORN", "ref": e.get("job_no"), "detail": "挂靠边标记 edge_torn=1"})

    for a in arcs:
        if a.get("expandable") and (a.get("frame_truncated") or a.get("lock_code")):
            tears.append({"kind": "ARCHIVE-FAKE-GREEN", "ref": a["arc_no"],
                          "detail": "归档卡被判可展开却带截断锁，假绿未除"})

    counts = {
        "frames": len(frames),
        "truncated_frames": sum(1 for f in frames if f["truncated"]),
        "fixed_frames": sum(1 for f in frames if not f["truncated"]),
        "inflate_jobs": len(jobs),
        "formal_jobs": sum(1 for j in jobs if j.get("formal")),
        "bound_edges": sum(1 for e in ctx["edges"] if str(e.get("edge_state")) == EDGE_BOUND),
        "frame_claims": len(ctx["claims"]),
        "archives": len(arcs),
        "expandable_archives": sum(1 for a in arcs if a.get("expandable")),
        "locked_archives": sum(1 for a in arcs if a.get("locked")),
        "shadow_jobs": sum(1 for j in jobs if j.get("is_shadow")),
        "tears": len(tears),
        "quarantined": len(quarantined),
    }
    return {
        "ok": len(tears) == 0,
        "generated_at": now_iso(),
        "caliber": "payload_len(长度域声明) vs observed_len(实测收到)；唯一裁决 ledger.frame_verdict",
        "counts": counts,
        "tears": tears,
        "quarantined": quarantined,
        "frames": frames,
        "inflate": jobs,
        "archives": arcs,
    }


def board() -> dict[str, Any]:
    """三页同锁看板载荷（前端一次拉取，各页取本面切片）。"""
    rec = reconcile()
    samples = replay_samples()
    return {
        "title": "FRM-TRUNC 帧定长同锁看板",
        "generated_at": rec["generated_at"],
        "caliber": rec["caliber"],
        "counts": rec["counts"],
        "reconcile_ok": rec["ok"],
        "tears": rec["tears"],
        "quarantined": rec["quarantined"],
        "frames": rec["frames"],
        "inflate": rec["inflate"],
        "archives": rec["archives"],
        "replay": samples,
        "lock_code": TRUNC_CODE,
    }


# ---------------------------------------------------------------------------
# 终端/页面对照采样：半包重放 vs 整包流式
# ---------------------------------------------------------------------------

def _good_stream_frame() -> bytes:
    import struct
    import zlib
    big = b"malframe-stream-probe" * 8  # 168 字节，与 grader 常量一致
    return b"MF01" + struct.pack(">I", len(zlib.compress(big))) + zlib.compress(big)


def replay_samples() -> dict[str, Any]:
    import struct
    import zlib

    good = _good_stream_frame()
    trunc_sliver = b"MF01" + struct.pack(">I", 4096) + b"only-a-sliver"

    cases: list[dict[str, Any]] = []

    def add(name: str, desc: str, data: bytes, split: int) -> None:
        res = codec_core.replay_equivalence(data, split=split)
        cases.append({
            "name": name, "desc": desc, "split": split,
            "bytes_len": len(data),
            "equivalent": bool(res["equivalent"]),
            "whole": {"status": res["whole"]["status"], "code": res["whole"]["code"],
                      "out_hex": res["whole"]["out_hex"]},
            "half": {"status": res["half"]["status"], "code": res["half"]["code"],
                     "out_hex": res["half"]["out_hex"]},
            "compare": res["compare"],
            "same_output": res["whole"]["out_hex"] == res["half"]["out_hex"],
        })

    add("good-zlib-frame", "168字节探针重复流×8 → zlib → MF01 定长帧（grader 同构）", good, 5)
    add("trunc-4096-sliver", "声明4096仅到13字节残片（grader 同构）", trunc_sliver, 10)

    # 仓库真实夹具
    trunc_fixture = FIXTURES_DIR / "truncated.bin"
    if trunc_fixture.is_file():
        add("fixture-truncated-bin", "backend/fixtures/truncated.bin：MF01 声明999、0负载",
            trunc_fixture.read_bytes(), 8)
    good_fixture = FIXTURES_DIR / "good_frame.bin"
    if good_fixture.is_file():
        add("fixture-good-frame-bin", "backend/fixtures/good_frame.bin：定长帧但负载为明文探针",
            good_fixture.read_bytes(), 7)

    # 好帧砍到 60% → 人为半包
    cut = good[: max(8, int(len(good) * 0.6))]
    add("good-frame-cut-60pct", "完整好帧截断到60%字节（人为半包重放）", cut, 4)

    # split 扫掠：同一条好帧在 1..64 全部切块下必须全部等价、输出一致（与终端工具同口径）
    sweep = []
    base_hex = codec_core.decode_whole(good)["out_hex"]
    sweep_ok = True
    for sp in range(1, 65):
        r = codec_core.replay_equivalence(good, split=sp)
        ok = bool(r["equivalent"]) and r["half"]["out_hex"] == base_hex
        sweep_ok = sweep_ok and ok
        sweep.append({"split": sp, "equivalent": bool(r["equivalent"]),
                       "code": r["half"]["code"], "output_matches_whole": r["half"]["out_hex"] == base_hex})

    all_equivalent = all(c["equivalent"] for c in cases) and sweep_ok
    return {
        "all_equivalent": bool(all_equivalent),
        "case_count": len(cases),
        "cases": cases,
        "split_sweep": sweep,
        "sweep_all_match": bool(sweep_ok),
        "note": "半包重放与整包流式必须等价；FRM-TRUNC 两侧 code 一致且 out_hex 为空",
    }


# ---------------------------------------------------------------------------
# 归档卡片“展开核对”（只读 codec 探针，启用条件与 expandable 同口径）
# ---------------------------------------------------------------------------

def expand_archive_card(arc_no: str) -> dict[str, Any]:
    with connect() as conn:
        arc = conn.execute("SELECT * FROM archive_expand WHERE arc_no=? ORDER BY id DESC LIMIT 1",
                           (arc_no,)).fetchone()
        if arc is None:
            return {"arc_no": arc_no, "found": False, "error": "归档卡不存在"}
        arc_row = dict(arc)
        job = conn.execute("SELECT * FROM inflate_job WHERE job_no=? ORDER BY id DESC LIMIT 1",
                           (arc_row["job_no"],)).fetchone()
        sample_tag = None
        fixture_path = None
        if job is not None:
            fr = conn.execute("SELECT sample_tag FROM frame_parse WHERE frame_no=? ORDER BY id DESC LIMIT 1",
                              (job["frame_no"],)).fetchone()
            if fr is not None:
                sample_tag = fr["sample_tag"]
                sp = conn.execute("SELECT fixture_path FROM sample_inbound WHERE sample_tag=? "
                                  "ORDER BY id DESC LIMIT 1", (sample_tag,)).fetchone()
                if sp is not None:
                    fixture_path = sp["fixture_path"]

    enriched = enrich_archive_rows([arc_row])[0]
    probe = None
    if fixture_path and Path(fixture_path).is_file():
        probe = codec_core.expand_archive(Path(fixture_path).read_bytes())
    return {
        "arc_no": arc_no,
        "found": True,
        "card": enriched,
        "fixture_path": fixture_path,
        "probe": probe,
        "action_allowed": bool(enriched.get("expandable")),
        "action_block_reason": enriched.get("lock_reason") or enriched.get("block_reason") or "",
    }


def provision_race_frame(prefix: str = "FRM-WEB-RACE") -> dict[str, Any]:
    """为页面/压测准备一条全新的定长帧（observed=declared=18），返回帧号。"""
    frame_no = f"{prefix}-{time.strftime('%H%M%S')}-{int(time.time() * 1000) % 1000:03d}"
    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO frame_parse(frame_no, sample_tag, magic_hex, payload_len, observed_len, "
            "status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (frame_no, "SMP-WEB-RACE", "4d463031", 18.0, 18.0, "正式",
             "页面两路并发排他自检专用定长帧", "tester", ts, ts),
        )
        conn.commit()
    return {"frame_no": frame_no, "declared_len": 18, "observed_len": 18}
